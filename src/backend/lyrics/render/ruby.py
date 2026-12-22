"""Romanization/ruby expansion, layout and reading text helpers."""
import math
import re

from backend.lyrics.diarization import (
    clean_speaker,
    clean_speaker_gender,
    uniform_speaker,
    word_speaker,
)
from backend.lyrics.render.fonts import _line_font_key, _text_width
from backend.lyrics.render.lines import _despace_cjk_text, _join_cjk_words
from backend.lyrics.render.ruby_zh import _expand_text_for_ruby_zh

_RUBY_FS = 30
_RUBY_FS_ZH = _RUBY_FS - 6  # Chinese pinyin ruby renders 6pt smaller than romaji (24 vs 30)


def _word_copy(word, **updates):
    out = {"text": word["text"], "start": word["start"], "end": word["end"]}
    sp = word_speaker(word)
    if sp:
        out["speaker"] = sp
    gender = clean_speaker_gender(word.get("speaker_gender"))
    if gender:
        out["speaker_gender"] = gender
    out.update(updates)
    return out


def _line_dict(line, text, words, **extra):
    out = {
        "start": line["start"],
        "end": line["end"],
        "text": text,
        "words": words,
    }
    sp = (
        clean_speaker(line.get("speaker"))
        or uniform_speaker(words or [])
        or uniform_speaker(line.get("words") or [])
    )
    if sp:
        out["speaker"] = sp
    gender = clean_speaker_gender(line.get("speaker_gender"))
    if gender:
        out["speaker_gender"] = gender
    out.update(extra)
    return out

def _expand_text_for_ruby_korean(text, groups, font_key="malgun", ruby_key=None, ruby_fs=None, word_ranges=None):
    """Korean ruby expansion: never insert spaces inside words. Instead,
    put the spaces needed to accommodate wider romanizations into the
    spaces between words (regular spaces measured in the pinned font).
    Returns (expanded_text, [(start, len, reading)] in expanded text,
    char_pos mapping each original char index to its expanded index)."""
    text = text or ""
    space_w = _text_width(" ", 52, script=font_key) or 15.0
    word_ranges = [(ws, we) for ws, we in (word_ranges or []) if we > ws]
    gaps = []
    for m in re.finditer(r"[ \t]+", text):
        gs, ge = m.start(), m.end()
        if gs <= 0 or ge >= len(text):
            continue
        # When word timings are available, only spaces between words count;
        # never widen whitespace inside a timed word.
        if any(ws < ge and we > gs for ws, we in word_ranges):
            continue
        gaps.append((gs, ge))
    gap_add = [0] * len(gaps)
    if gaps:
        for _base, reading, cs, clen in groups:
            if not reading or clen <= 0:
                continue
            seg = text[cs:cs + clen]
            extra = (
                _text_width(reading, ruby_fs or _RUBY_FS, script=ruby_key or font_key)
                - _text_width(seg, 52, script=font_key)
            ) * 0.92
            if extra <= 0:
                continue
            n = int(round(extra / space_w))
            if n <= 0:
                continue
            prev_i = next_i = None
            for gi, (gs, ge) in enumerate(gaps):
                if ge <= cs:
                    prev_i = gi
                elif gs >= cs + clen:
                    next_i = gi
                    break
            if prev_i is not None and gaps[prev_i][1] > cs:
                prev_i = None
            if next_i is not None and gaps[next_i][0] < cs + clen:
                next_i = None
            if prev_i is not None and next_i is not None:
                before = n // 2
                gap_add[prev_i] += before
                gap_add[next_i] += n - before
            elif prev_i is not None:
                gap_add[prev_i] += n
            elif next_i is not None:
                gap_add[next_i] += n
    add_before = {}
    for gi, (_gs, ge) in enumerate(gaps):
        if gap_add[gi] > 0:
            add_before[ge] = add_before.get(ge, 0) + gap_add[gi]
    out = []
    char_pos = [0] * len(text)
    out_len = 0
    for ci, ch in enumerate(text):
        add = add_before.get(ci, 0)
        if add:
            out.append(" " * add)
            out_len += add
        char_pos[ci] = out_len
        out.append(ch)
        out_len += 1
    exp_text = "".join(out)
    spans = []
    for _base, reading, cs, clen in groups:
        if not reading or clen <= 0:
            continue
        spans.append((char_pos[cs], clen, reading))
    return exp_text, spans, char_pos


def _expand_text_for_ruby(text, groups, font_key="han", ruby_key=None, ruby_fs=None):
    """Widen original-script groups with regular spaces (measured in the
    pinned line font — hair/thin spaces have wildly font-dependent
    advances) so each group is (within a small tolerance) as wide as
    its fixed-size romanization. Per-gap counts are divided across
    gaps so total expansion tracks the deficit. Returns
    (expanded_text, [(start, len, reading)] with spans in expanded text)."""
    space_w = _text_width(" ", 52, script=font_key) or 15.0
    parts, spans = [], []
    ins_before = [0] * (len(text) + 1)
    pos = 0
    out_len = 0
    for _base, reading, cs, clen in groups:
        if not reading:
            continue
        head = text[pos:cs]
        parts.append(head)
        out_len += len(head)
        seg = text[cs:cs + clen]
        extra = (_text_width(reading, ruby_fs or _RUBY_FS, script=ruby_key or font_key) - _text_width(seg, 52, script=font_key)) * 0.92
        if extra <= 0 or clen == 0:
            spans.append((out_len, clen, reading))
            parts.append(seg)
            out_len += clen
        elif clen > 1:
            n = int(round(extra / ((clen - 1) * space_w)))
            if n > 0:
                for k in range(1, clen):
                    ins_before[cs + k] += n
            exp = (" " * n).join(list(seg)) if n > 0 else seg
            spans.append((out_len, len(exp), reading))
            parts.append(exp)
            out_len += len(exp)
        else:
            n = int(round(extra / space_w))
            before = n // 2
            ins_before[cs] += before
            ins_before[cs + 1] += n - before
            exp = " " * before + seg + " " * (n - before)
            spans.append((out_len, len(exp), reading))
            parts.append(exp)
            out_len += len(exp)
        pos = cs + clen
    parts.append(text[pos:])
    return "".join(parts), spans, ins_before

_NUMERAL_KANJI = "零一二三四五六七八九十百千万"


def _fix_split_counter_groups(groups, text, prev_text=None, next_text=None):
    """Fix people-counter readings split across ASR lines (…を二 | 人を…):
    the trailing numeral group takes the whole counter reading
    (futari) and the leading 人 group on the next line drops its
    reading (would otherwise read 'ni' + 'nin')."""
    if not text:
        return groups
    try:
        from backend.services.romanization import romanize_groups as _rg
    except Exception:
        return groups
    prev_is_split = False
    if prev_text and text.startswith("人"):
        for _b, _r, _s, _l in _rg(prev_text, "ja"):
            if (
                _r and _s + _l == len(prev_text) and _r.endswith("ni")
                and _b and all(c in _NUMERAL_KANJI for c in _b)
            ):
                prev_is_split = True
                break
    out = []
    for base, reading, start, length in groups:
        if reading and prev_is_split and start == 0 and base.startswith("人"):
            suffix = base[1:]
            if suffix:
                srom = reading[3:] if reading.startswith("nin") else reading
                if suffix == "を" and srom == "wo":
                    srom = "o"
                elif suffix == "は" and srom == "ha":
                    srom = "wa"
                elif suffix == "へ" and srom == "he":
                    srom = "e"
                out.append((suffix, srom or None, 1, len(suffix)))
            continue
        if (
            reading and next_text and next_text.startswith("人")
            and start + length == len(text) and reading.endswith("ni")
            and base and all(c in _NUMERAL_KANJI for c in base)
        ):
            _r = "".join(_rr or _bb for _bb, _rr, _s2, _l2 in _rg(base + "人", "ja"))
            if _r:
                reading = _r
        out.append((base, reading, start, length))
    return out

def _expand_line_for_ruby(line, family=None, prev_text=None, next_text=None):
    """Apply ruby-driven spacing expansion to a structured line.
    Returns (display_line, [(start, len, reading, t_start, t_end)]) with
    spans in display text and each span's sung-time window (word times
    for word-timed lines; char-proportional for plain lines)."""
    from backend.services.romanization import romanize_groups

    mode = family if family in ("ja", "zh") else None
    words = line.get("words") or []
    if family == "ko":
        if words:
            display_text, ranges = _join_cjk_words(words, "ko")
            groups = romanize_groups(display_text, None)
            fk = _line_font_key(display_text, family)
            exp_text, espans, char_pos = _expand_text_for_ruby_korean(
                display_text, groups, fk,
                ruby_key=("kana" if fk == "han" else None),
                ruby_fs=_RUBY_FS, word_ranges=ranges)
            new_words = []
            for wi, ((ws, we), w) in enumerate(zip(ranges, words)):
                if we > ws and ws < len(char_pos):
                    wtext = exp_text[char_pos[ws]:char_pos[we - 1] + 1]
                else:
                    wtext = ""
                nw = _word_copy(w, text=wtext)
                if wi > 0:
                    pws, pwe = ranges[wi - 1]
                    prev_end = (
                        char_pos[pwe - 1] + 1
                        if pwe > pws and pwe - 1 < len(char_pos) else 0
                    )
                    cur_start = char_pos[ws] if ws < len(char_pos) else len(exp_text)
                    if cur_start >= prev_end:
                        nw["sep"] = exp_text[prev_end:cur_start]
                new_words.append(nw)
            spans = []
            orig_groups = [(cs, clen) for _b, r, cs, clen in groups if r and clen > 0]
            total_chars = max(1, len(display_text))
            ls, le = float(line["start"]), float(line["end"])
            for (s, l, r), (ocs, oclen) in zip(espans, orig_groups):
                overlaps = [
                    words[k] for k, (ws, we) in enumerate(ranges)
                    if ws < ocs + oclen and we > ocs
                ]
                if overlaps:
                    ts, te = float(overlaps[0]["start"]), float(overlaps[-1]["end"])
                else:
                    ts = ls + (ocs / total_chars) * (le - ls)
                    te = ls + ((ocs + oclen) / total_chars) * (le - ls)
                spans.append((s, l, r, ts, te))
            return _line_dict(line, exp_text, new_words), spans
        display_text = line["text"]
        groups = romanize_groups(display_text, None)
        fk = _line_font_key(display_text, family)
        exp_text, espans, _char_pos = _expand_text_for_ruby_korean(
            display_text, groups, fk,
            ruby_key=("kana" if fk == "han" else None),
            ruby_fs=_RUBY_FS)
        spans = []
        orig_groups = [(cs, clen) for _b, r, cs, clen in groups if r and clen > 0]
        total_chars = max(1, len(display_text))
        ls, le = float(line["start"]), float(line["end"])
        for (s, l, r), (ocs, oclen) in zip(espans, orig_groups):
            ts = ls + (ocs / total_chars) * (le - ls)
            te = ls + ((ocs + oclen) / total_chars) * (le - ls)
            spans.append((s, l, r, ts, te))
        return _line_dict(line, exp_text, None), spans
    if family in ("ja", "zh"):
        # Unified full-text grouping: ASR fragments rejoin into continuous
        # script so compounds (e.g. 美しく) romanize as whole words.
        if words:
            display_text, ranges = _join_cjk_words(words, family)
        else:
            display_text = _despace_cjk_text(line["text"])
            ranges = []
        groups = romanize_groups(display_text, mode)
        if family == "ja":
            groups = _fix_split_counter_groups(groups, display_text, prev_text, next_text)
        fk = _line_font_key(display_text, family)
        if family == "zh":
            exp_text, espans, ins = _expand_text_for_ruby_zh(
                display_text, groups, fk, ruby_key=("kana" if fk == "han" else None),
                ruby_fs=_RUBY_FS_ZH)
        else:
            exp_text, espans, ins = _expand_text_for_ruby(
                display_text, groups, fk, ruby_key=("kana" if fk == "han" else None),
                ruby_fs=_RUBY_FS)
        pref = [0]
        for _v in ins:
            pref.append(pref[-1] + _v)

        def _exp_idx(orig_pos):
            return orig_pos + pref[orig_pos]

        new_words = [
            _word_copy(w, text=exp_text[_exp_idx(ws):_exp_idx(we)])
            for (ws, we), w in zip(ranges, words)
        ]
        spans = []
        orig_groups = [(cs, clen) for _b, r, cs, clen in groups if r]
        total_chars = max(1, len(display_text))
        ls, le = float(line["start"]), float(line["end"])
        for (s, l, r), (ocs, oclen) in zip(espans, orig_groups):
            overlaps = [words[k] for k, (ws, we) in enumerate(ranges) if ws < ocs + oclen and we > ocs]
            if overlaps:
                ts, te = float(overlaps[0]["start"]), float(overlaps[-1]["end"])
            else:
                ts = ls + (ocs / total_chars) * (le - ls)
                te = ls + ((ocs + oclen) / total_chars) * (le - ls)
            spans.append((s, l, r, ts, te))
        return _line_dict(line, exp_text, new_words or None), spans
    if words:
        new_words, spans, offset = [], [], 0
        for w in words:
            _fk = _line_font_key(w["text"], family)
            exp_text, wspans, _ins = _expand_text_for_ruby(
                w["text"], romanize_groups(w["text"], mode), _fk,
                ruby_key=("kana" if _fk == "han" else None),
                ruby_fs=(_RUBY_FS_ZH if family == "zh" else _RUBY_FS))
            for s, l, r in wspans:
                spans.append((offset + s, l, r, float(w["start"]), float(w["end"])))
            new_words.append(_word_copy(w, text=exp_text))
            offset += len(exp_text) + 1
        return _line_dict(line, " ".join(w["text"] for w in new_words), new_words), spans
    groups = romanize_groups(line["text"], mode)
    _fk = _line_font_key(line["text"], family)
    exp_text, espans, _ins = _expand_text_for_ruby(
        line["text"], groups, _fk, ruby_key=("kana" if _fk == "han" else None),
        ruby_fs=(_RUBY_FS_ZH if family == "zh" else _RUBY_FS))
    spans = []
    orig_groups = [(cs, clen) for _b, r, cs, clen in groups if r]
    total_chars = max(1, len(line["text"]))
    ls, le = float(line["start"]), float(line["end"])
    for (s, l, r), (ocs, oclen) in zip(espans, orig_groups):
        ts = ls + (ocs / total_chars) * (le - ls)
        te = ls + ((ocs + oclen) / total_chars) * (le - ls)
        spans.append((s, l, r, ts, te))
    return _line_dict(line, exp_text, None), spans

def _romanize_text(text, mode=None, prev_text=None, next_text=None):
    """Replace each romanization group span with its reading (original
    kept where no reading) — the romanization-only display text."""
    from backend.services.romanization import romanize_groups

    groups = romanize_groups(text, mode)
    if mode == "ja":
        groups = _fix_split_counter_groups(groups, text, prev_text, next_text)
    if not groups:
        return text
    out, pos = [], 0
    for base, reading, start, length in groups:
        out.append(text[pos:start])
        out.append(reading if reading else base)
        pos = start + length
    out.append(text[pos:])
    return "".join(out)


def _romanized_line(line, family=None, prev_text=None, next_text=None):
    mode = family if family in ("ja", "zh") else None
    words = line.get("words") or []
    if words and family == "ja":
        # ASR fragments (美|しく) romanize wrongly per-fragment; when
        # full-text grouping disagrees with per-word readings, use the
        # full-text reading for the whole line (correct text over
        # per-word karaoke highlight for fragmented ASR lines).
        _full_text, _ = _join_cjk_words(words, "ja")
        _full_rom = _romanize_text(_full_text, "ja")
        _full_rom_ctx = _romanize_text(_full_text, "ja", prev_text, next_text)
        _per_word = "".join(_romanize_text(w["text"], "ja") for w in words)
        if (
            _full_rom_ctx != _full_rom
            or re.sub(r"\s+", "", _per_word) != re.sub(r"\s+", "", _full_rom)
        ):
            return _line_dict(line, _full_rom_ctx, None)
    if words:
        new_words = [
            _word_copy(w, text=_romanize_text(w["text"], mode))
            for w in words
        ]
        return _line_dict(
            line, " ".join(w["text"] for w in new_words), new_words
        )
    return _line_dict(
        line, _romanize_text(line["text"], mode, prev_text, next_text), None
    )
