"""Lyrics parsing, romanization/ruby layout and ASS subtitle rendering."""

import json
import math
import os
import re

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _lrc_enhanced_lines(text):
    """Enhanced LRC with inline word tags (<mm:ss.xx>word) -> structured
    lines with word timings (extension parseEnhancedLrc port).
    Returns None when no word tags are present."""
    lines = []
    saw_words = False
    for raw in (text or "").splitlines():
        m = re.match(r"\[(\d+):(\d+(?:\.\d+)?)\]\s*(.*)$", raw.strip())
        if not m:
            continue
        t = int(m.group(1)) * 60 + float(m.group(2))
        rest = m.group(3) or ""
        tags = list(re.finditer(r"<(\d+):(\d+(?:\.\d+)?)>", rest))
        if not tags:
            lines.append({"start": t, "end": None, "text": rest.strip(), "words": None})
            continue
        saw_words = True
        words = []
        for idx, tm in enumerate(tags):
            wstart = int(tm.group(1)) * 60 + float(tm.group(2))
            wend = None
            if idx + 1 < len(tags):
                wend = int(tags[idx + 1].group(1)) * 60 + float(tags[idx + 1].group(2))
            seg_end = tags[idx + 1].start() if idx + 1 < len(tags) else len(rest)
            wtext = rest[tm.end():seg_end].strip()
            if wtext:
                words.append({"text": wtext, "start": wstart, "end": wend})
        lines.append({"start": t, "end": None, "text": rest, "words": words or None})
    if not saw_words:
        return None
    for i, line in enumerate(lines):
        nxt = lines[i + 1]["start"] if i + 1 < len(lines) else None
        if line.get("words"):
            if line["words"][-1]["end"] is None:
                line["words"][-1]["end"] = nxt if nxt is not None else line["words"][-1]["start"] + 1.0
            line["end"] = nxt if nxt is not None else line["words"][-1]["end"]
            line["text"] = " ".join(w["text"] for w in line["words"])
        else:
            line["end"] = nxt if nxt is not None else line["start"] + 6.0
    return lines


_LRC_RE = re.compile(r"\[(\d+):(\d{1,2})(?:\.(\d{1,3}))?\](.*)")


def _lrc_to_events(lrc_text, duration):
    events = []
    for line in lrc_text.splitlines():
        m = _LRC_RE.match(line.strip())
        if not m:
            continue
        text = m.group(4).strip()
        if not text:
            continue
        start = int(m.group(1)) * 60 + int(m.group(2))
        frac = (m.group(3) or "0").ljust(3, "0")[:3]
        start += int(frac) / 1000.0
        events.append([start, None, text])
    events.sort(key=lambda e: e[0])
    for i, ev in enumerate(events):
        if i + 1 < len(events):
            ev[1] = events[i + 1][0]
        elif duration and duration > ev[0]:
            ev[1] = min(duration, ev[0] + 6.0)
        else:
            ev[1] = ev[0] + 6.0
    return [(s, e, t) for s, e, t in events if e > s]


def _ass_time(sec):
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    cs = int(round((sec - int(sec)) * 100))
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _escape_ass_text(text):
    return (
        text.replace("\\", "/")
        .replace("{", "(")
        .replace("}", ")")
        .replace("\n", " ")
    )


_SENTENCE_END_RE = re.compile(r"[.!?\u3002\uff01\uff1f\u2026][\"'\u201d\u2019)\]]*$")


def _is_nospace_char(ch):
    """Script chars written without inter-word spaces (Japanese kanji/
    kana, Chinese han). Hangul is NOT here: Korean keeps eojeol spaces,
    so word separators must be preserved for ko."""
    return _char_script(ch) in ("kana", "han")


def _join_cjk_words(words, family):
    """Join word texts for display: no separator between CJK boundary
    chars for ja/zh (ASR fragments rejoin into continuous script);
    spaces elsewhere. Returns (text, [(start,end)] orig ranges)."""
    parts, ranges, pos = [], [], 0
    for i, w in enumerate(words):
        if i > 0:
            prev = words[i - 1]["text"]
            cur = w["text"]
            sep = ""
            if family in ("ja", "zh") and prev and cur and _is_nospace_char(prev[-1]) and _is_nospace_char(cur[0]):
                sep = ""
            else:
                sep = " "
            parts.append(sep)
            pos += len(sep)
        ranges.append((pos, pos + len(w["text"])))
        parts.append(w["text"])
        pos += len(w["text"])
    return "".join(parts), ranges


# No-space scripts only (han + kana). Hangul deliberately excluded:
# Korean text keeps its word spaces and must never be de-spaced.
_CJK_RANGE = "[\u3400-\u9fff\u3040-\u30ff\uf900-\ufaff]"


def _despace_cjk_text(text):
    return re.sub(r"(?<=" + _CJK_RANGE + r") (?=" + _CJK_RANGE + r")", "", text or "")


def _words_to_lines(words):
    """Group ASR words into structured lines {start,end,text,words}.
    Lines break on pauses, duration/length caps, and sentence-ending
    punctuation (periods/question/exclamation mark ends a line)."""
    grouped = []
    cur = []
    for w in words:
        if cur:
            gap = w["start"] - cur[-1]["end"]
            dur = w["end"] - cur[0]["start"]
            chars = sum(len(x["text"]) + 1 for x in cur)
            if gap > 0.7 or dur > 6.5 or chars > 48:
                grouped.append(cur)
                cur = []
        cur.append(w)
        if _SENTENCE_END_RE.search((w["text"] or "").strip()):
            grouped.append(cur)
            cur = []
    if cur:
        grouped.append(cur)
    out = []
    for li, line in enumerate(grouped):
        start = float(line[0]["start"])
        end = float(line[-1]["end"])
        if li + 1 < len(grouped):
            nxt = float(grouped[li + 1][0]["start"])
            end = min(end + 0.5, nxt) if nxt > end else end + 0.3
        else:
            end = end + 0.5
        _all = "".join(w["text"] for w in line)
        if any(_char_script(c) == "kana" for c in _all):
            _fam = "ja"
        elif any(_char_script(c) == "malgun" for c in _all):
            _fam = "ko"
        elif any(_char_script(c) == "han" for c in _all):
            _fam = "zh"
        else:
            _fam = None
        out.append({
            "start": start,
            "end": max(end, start + 0.5),
            "text": _join_cjk_words(line, _fam)[0],
            "words": [
                {"text": w["text"], "start": float(w["start"]), "end": float(w["end"])}
                for w in line
            ],
        })
    return out


_ASS_BASE_MARGIN_V = 80
_RUBY_FS = 30
_RUBY_FS_ZH = _RUBY_FS - 6  # Chinese pinyin ruby renders 6pt smaller than romaji (24 vs 30)
_LATIN_SIZE_OFFSET = -4  # pt vs CJK at same scale (Latin-script lines a bit smaller)


def _contains_cjk(text):
    for ch in text or "":
        o = ord(ch)
        if (0x3040 <= o <= 0x30FF or 0xAC00 <= o <= 0xD7A3
                or 0x3400 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF
                or 0x20000 <= o <= 0x2A6DF):
            return True
    return False

_ASS_PLAY_Y = 720


def _karaoke_current_text(line):
    """Full-size karaoke text for the current-line segment."""
    words = line.get("words") or []
    start = float(line["start"])
    end = float(line["end"])
    if words:
        first_start = float(words[0]["start"])
        parts = []
        if first_start - start > 0.01:
            parts.append("{\\kf%d} " % max(1, int(round((first_start - start) * 100))))
        prev_end = first_start
        for wi, w in enumerate(words):
            dur_cs = max(1, int(round((float(w["end"]) - prev_end) * 100)))
            if wi > 0:
                sep = w.get("sep")
                if sep is None:
                    prev_t = words[wi - 1]["text"]
                    cur_t = w["text"]
                    sep = "" if (prev_t and cur_t and _is_nospace_char(prev_t[-1]) and _is_nospace_char(cur_t[0])) else " "
                parts.append(sep)
            parts.append("{\\kf%d}%s" % (dur_cs, _escape_ass_text(w["text"])))
            prev_end = float(w["end"])
        return "".join(parts)
    return "{\\kf%d}%s" % (
        max(1, int(round((end - start) * 100))), _escape_ass_text(line["text"]))


_pil_fonts = {}

# Rendered-advance factors measured against mpv/libass: CJK fonts render
# at ~0.75-0.77x their nominal advance (libass line-metric scaling),
# Arial at 1.0x. Per-script measurement fonts match the \fn pinning.
_FONT_FILES = {
    "malgun": (r"C:\Windows\Fonts\malgunbd.ttf", r"C:\Windows\Fonts\malgun.ttf"),
    "han": (r"C:\Windows\Fonts\simkai.ttf", r"C:\Windows\Fonts\msyhbd.ttc"),
    "kana": (r"C:\Windows\Fonts\YuGothB.ttc", r"C:\Windows\Fonts\YuGothR.ttc"),
    "arial": ("arial.ttf", r"C:\Windows\Fonts\arial.ttf"),
}
_FONT_FACTOR = {"malgun": 0.75, "han": 0.98, "kana": 0.77, "arial": 1.0}
_FONT_FAMILY = {"malgun": "Malgun Gothic", "han": "KaiTi", "kana": "Yu Gothic", "arial": "Arial"}

# Downloaded brush-calligraphy fonts (data/preprocess_models/fonts/) only
# resolvable by mpv once copied into C:\Windows\Fonts (mpv's embedded
# fontconfig ignores per-user dirs and FONTCONFIG_FILE). When present
# there they take precedence per script class.
_BRUSH_FONTS = {
    "han": ("MaShanZheng-Regular.ttf", "Ma Shan Zheng", 0.76),
    "kana": ("YujiSyuku-Regular.ttf", "Yuji Syuku", 0.76),
    "malgun": ("NanumBrushScript-Regular.ttf", "Nanum Brush Script", 0.75),
}
_font_spec_cache = {}


def _font_spec(cls):
    """(family, measurement files, render factor) for a script class,
    preferring installed brush-calligraphy fonts when available."""
    if cls in _font_spec_cache:
        return _font_spec_cache[cls]
    spec = (_FONT_FAMILY[cls], _FONT_FILES[cls], _FONT_FACTOR[cls])
    brush = _BRUSH_FONTS.get(cls)
    if brush:
        fname, family, factor = brush
        if os.path.exists(os.path.join(r"C:\Windows\Fonts", fname)):
            local = os.path.join(
                _REPO_ROOT, "data", "preprocess_models", "fonts", fname
            )
            files = (local, os.path.join(r"C:\Windows\Fonts", fname))
            spec = (family, files, factor)
    _font_spec_cache[cls] = spec
    return spec


def _char_script(ch):
    o = ord(ch)
    if 0xAC00 <= o <= 0xD7A3:
        return "malgun"
    if 0x3040 <= o <= 0x30FF or 0xFF66 <= o <= 0xFF9D:
        return "kana"
    if 0x3400 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF or 0x20000 <= o <= 0x2A6DF:
        return "han"
    return "arial"


def _line_font_key(text, family=None):
    """Font key for a line (event \\fn pinning). With a known song script
    family the whole track uses one CJK font (ja -> Yu Gothic for han and
    kana alike, ko -> Malgun, zh -> KaiTi for han); without one, fall
    back to the line's dominant script."""
    if family == "ja":
        return "kana"
    if family == "ko":
        return "malgun"
    if family == "zh":
        for ch in text or "":
            if _char_script(ch) == "han":
                return "han"
        for ch in text or "":
            if _char_script(ch) == "kana":
                return "kana"
        return "arial"
    counts = {}
    for ch in text or "":
        k = _char_script(ch)
        if k != "arial":
            counts[k] = counts.get(k, 0) + 1
    if not counts:
        return "arial"
    return max(counts.items(), key=lambda kv: kv[1])[0]


def _pil_font(script, size):
    key = (script, size)
    if key not in _pil_fonts:
        font = None
        try:
            from PIL import ImageFont

            for cand in _font_spec(script)[1]:
                try:
                    font = ImageFont.truetype(cand, size)
                    break
                except Exception:
                    continue
        except Exception:
            font = None
        _pil_fonts[key] = font
    return _pil_fonts[key]


def _text_width(s, size=52, cjk=None, script=None):
    """Rendered width (PlayRes px) of a string at font size, measured with
    the same per-script fonts mpv/libass renders (with empirical CJK
    scale factors). script forces one font ("yu"/"malgun"/"arial");
    cjk=True/False is the legacy forced-Yu/Arial shorthand."""
    if script is None and cjk is not None:
        script = "han" if cjk else "arial"
    if script is not None:
        font = _pil_font(script, size)
        if font is not None:
            try:
                return float(font.getlength(s)) * _font_spec(script)[2]
            except Exception:
                pass
    else:
        total = 0.0
        run, run_script = "", None
        ok = True
        for ch in s:
            k = _char_script(ch)
            if run and k != run_script:
                font = _pil_font(run_script, size)
                if font is None:
                    ok = False
                    break
                total += float(font.getlength(run)) * _font_spec(run_script)[2]
                run = ""
            run += ch
            run_script = k
        if ok and run:
            font = _pil_font(run_script, size)
            if font is not None:
                total += float(font.getlength(run)) * _font_spec(run_script)[2]
                return total
    import unicodedata

    scale = size / 52.0
    w = 0.0
    for ch in s:
        if ch == " ":
            w += 14.0
        elif unicodedata.east_asian_width(ch) in ("W", "F"):
            w += 52.0
        else:
            w += 27.0
    return w * scale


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
                nw = {"text": wtext, "start": w["start"], "end": w["end"]}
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
            return {
                "start": line["start"], "end": line["end"], "text": exp_text,
                "words": new_words,
            }, spans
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
        return {
            "start": line["start"], "end": line["end"], "text": exp_text, "words": None,
        }, spans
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
        exp_text, espans, ins = _expand_text_for_ruby(
            display_text, groups, fk, ruby_key=("kana" if fk == "han" else None),
            ruby_fs=(_RUBY_FS_ZH if family == "zh" else _RUBY_FS))
        pref = [0]
        for _v in ins:
            pref.append(pref[-1] + _v)

        def _exp_idx(orig_pos):
            return orig_pos + pref[orig_pos]

        new_words = [
            {"text": exp_text[_exp_idx(ws):_exp_idx(we)], "start": w["start"], "end": w["end"]}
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
        return {
            "start": line["start"], "end": line["end"], "text": exp_text,
            "words": new_words or None,
        }, spans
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
            new_words.append({"text": exp_text, "start": w["start"], "end": w["end"]})
            offset += len(exp_text) + 1
        return {
            "start": line["start"], "end": line["end"],
            "text": " ".join(w["text"] for w in new_words), "words": new_words,
        }, spans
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
    return {
        "start": line["start"], "end": line["end"], "text": exp_text, "words": None,
    }, spans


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
            return {
                "start": line["start"], "end": line["end"],
                "text": _full_rom_ctx, "words": None,
            }
    if words:
        new_words = [
            {"text": _romanize_text(w["text"], mode), "start": w["start"], "end": w["end"]}
            for w in words
        ]
        return {
            "start": line["start"], "end": line["end"],
            "text": " ".join(w["text"] for w in new_words), "words": new_words,
        }
    return {
        "start": line["start"], "end": line["end"],
        "text": _romanize_text(line["text"], mode, prev_text, next_text), "words": None,
    }


def _lines_to_ass_events(lines, mode=1, romanize="off", scale=1.0, play_w=1280, script_family=None):
    """Structured lines -> ASS events honoring extension display modes.

    Lines are ordered by time (prev top, current middle, next bottom).
    Slot Y positions are dynamic per line: each slot clears the visual
    footprint (wrapped rows + ruby headroom) of the line below it, so
    wrapping Latin lines and CJK+ruby lines don't collide. When the
    current line leaves (at the next line's start) the whole stack
    animates up one slot over 350ms: next -> current (growing to full
    size), current -> prev (mode 3, shrinking/fading). Non-main
    segments are smaller and semi-transparent.
    Events: (start, end, text, karaoke, margin_v).
    """
    events = []
    n = len(lines)
    play_x = int(play_w) // 2
    avail_w = max(200, int(play_w) - 80)
    fs_main = max(10, int(round(52 * scale)))
    ruby_fs = max(10, int(round((_RUBY_FS_ZH if script_family == "zh" else _RUBY_FS) * scale)))
    ruby_dy = int(round(56 * scale))
    y_bottom = _ASS_PLAY_Y - _ASS_BASE_MARGIN_V
    slot_gap = max(6, int(round(10 * scale)))
    # Slot Y positions are dynamic (below, after line_fs): fixed pitch
    # assumed every line is one row, so wrapped Latin lines grew up
    # into the slot above and CJK ruby collided with the line above.
    shift_ms = 350
    if script_family in ("ja", "zh"):
        # De-space CJK fragments (legacy ASR entries) so display and
        # romanization grouping see continuous script.
        _norm = []
        for _l in lines:
            if _l.get("words"):
                _txt, _rg = _join_cjk_words(_l["words"], script_family)
                _norm.append({**_l, "text": _txt})
            else:
                _norm.append({**_l, "text": _despace_cjk_text(_l["text"])})
        lines = _norm
    if romanize == "only":
        _ctx_texts = [(_l.get("words") and _join_cjk_words(_l["words"], script_family)[0]) or _l.get("text", "") for _l in lines]
        lines = [
            _romanized_line(
                l, script_family,
                prev_text=_ctx_texts[_i - 1] if _i > 0 else None,
                next_text=_ctx_texts[_i + 1] if _i + 1 < len(lines) else None,
            )
            for _i, l in enumerate(lines)
        ]
    ruby_per_line = None
    if romanize == "above":
        # Fixed-size ruby (26pt); the original script widens (thin spaces)
        # to fit the reading instead of shrinking the reading to fit.
        ruby_per_line = []
        expanded = []
        for _i, l in enumerate(lines):
            nl, spans = _expand_line_for_ruby(
                l, script_family,
                prev_text=lines[_i - 1]["text"] if _i > 0 else None,
                next_text=lines[_i + 1]["text"] if _i + 1 < len(lines) else None,
            )
            expanded.append(nl)
            ruby_per_line.append(spans)
        lines = expanded

    # Per-line font size: CJK lines shrink-to-fit so they render on one
    # visual line (ruby positions are computed from unwrapped widths).
    # Latin lines are NOT adaptive (no shrink; they wrap naturally) and
    # carry a fixed size offset vs CJK at the same scale.
    line_fs = []
    for _l in lines:
        if _contains_cjk(_l["text"]):
            _tw = _text_width(_l["text"], fs_main, script=_line_font_key(_l["text"], script_family))
            if _tw > avail_w:
                line_fs.append(max(14, int(fs_main * avail_w / _tw)))
            else:
                line_fs.append(fs_main)
        else:
            line_fs.append(max(10, fs_main + int(round(_LATIN_SIZE_OFFSET * scale))))

    def _estimate_rows(text, lfs, fk):
        tw = _text_width(text, lfs, script=fk)
        if tw <= avail_w:
            return 1
        if _contains_cjk(text):
            return max(1, int(math.ceil(tw / avail_w)))
        space_w = _text_width(" ", lfs, script=fk) or lfs * 0.3
        rows, cur = 1, 0.0
        for word in text.split(" "):
            if not word:
                continue
            ww = _text_width(word, lfs, script=fk)
            if ww > avail_w:
                if cur > 0:
                    rows += 1
                    cur = 0.0
                extra = int(ww // avail_w)
                rows += extra
                cur = ww - extra * avail_w
            elif cur == 0.0:
                cur = ww
            elif cur + space_w + ww <= avail_w:
                cur += space_w + ww
            else:
                rows += 1
                cur = ww
        return rows

    # Per-line footprint: visual height from its bottom baseline up
    # through wrapped rows, plus ruby headroom when romanization is
    # above (ruby bottom sits lfs+10 above the baseline). The current
    # slot must clear the preview line's footprint below it; the
    # retained slot must clear the current line's footprint.
    _ruby_h = int(round(ruby_fs * 1.2))
    footprints = []
    for _i, _l in enumerate(lines):
        _fk = _line_font_key(_l["text"], script_family)
        _rows = _estimate_rows(_l["text"], line_fs[_i], _fk)
        _main_h = _rows * int(round(line_fs[_i] * 1.25))
        _extra = 0
        if ruby_per_line and ruby_per_line[_i]:
            _extra = max(0, (line_fs[_i] + 10) + _ruby_h - _main_h)
        footprints.append(_main_h + _extra)
    mid_y = [y_bottom] * n
    top_y = [y_bottom] * n
    if mode >= 2:
        for _i in range(n - 1):
            mid_y[_i] = y_bottom - footprints[_i + 1] - slot_gap
        if mode >= 3:
            for _i in range(n - 1):
                top_y[_i] = mid_y[_i + 1] - footprints[_i + 1] - slot_gap

    def _ruby_events(i, seg_start, seg_end, y_from, y_to, moving, kind):
        if not ruby_per_line or not ruby_per_line[i]:
            return []
        text = lines[i]["text"]
        lfs = line_fs[i]
        dy = lfs + 10
        fk = _line_font_key(text, script_family)
        fam = _font_spec(fk)[0]
        if script_family == "zh":
            fam = "Yu Gothic"  # pinyin in the previous sans, Han stays KaiTi
        total_w = _text_width(text, lfs, script=fk)
        out = []
        for cs, clen, reading, ts, te in ruby_per_line[i]:
            pw = _text_width(text[:cs], lfs, script=fk)
            seg_text = text[cs:cs + clen]
            # Per-character events when the reading splits into as many
            # syllables as original-script characters (Chinese pinyin):
            # each syllable centers over its own character.
            syllables = reading.split(" ")
            char_positions = [j for j, ch in enumerate(seg_text) if ch != " "]
            subs = []  # (cx, reading, ts, te)
            if len(syllables) == len(char_positions) and len(syllables) > 1:
                widths = [_text_width(ch, lfs, script=fk) for ch in seg_text]
                run_x = 0.0
                x_starts = []
                for wch in widths:
                    x_starts.append(run_x)
                    run_x += wch
                ns = len(syllables)
                for si, j in enumerate(char_positions):
                    cx = int(round(play_x - total_w / 2 + pw + x_starts[j] + widths[j] / 2))
                    sts = ts + (te - ts) * si / ns
                    ste = ts + (te - ts) * (si + 1) / ns
                    subs.append((cx, syllables[si], sts, ste))
            else:
                gw = _text_width(seg_text, lfs, script=fk)
                cx = int(round(play_x - total_w / 2 + pw + gw / 2))
                subs.append((cx, reading, ts, te))
            for cx, sub_reading, sts, ste in subs:
                if moving:
                    tag = "\\move(%d,%d,%d,%d,0,%d)" % (cx, y_from - dy, cx, y_to - dy, shift_ms)
                else:
                    tag = "\\pos(%d,%d)" % (cx, y_from - dy)
                esc = _escape_ass_text(sub_reading)
                if kind == "current":
                    lead = max(0, int(round((sts - seg_start) * 100)))
                    dur = max(1, int(round((ste - sts) * 100)))
                    body_txt = ("{\\kf%d} " % lead if lead > 1 else "") + "{\\kf%d}%s" % (dur, esc)
                    txt = "{%s\\fn%s\\fs%d\\alpha&H26&}%s" % (tag, fam, ruby_fs, body_txt)
                elif kind == "retained":
                    txt = "{%s\\fn%s\\fs%d\\1c&H00FFA95A\\alpha&H99&}%s" % (tag, fam, ruby_fs, esc)
                else:  # preview
                    txt = "{%s\\fn%s\\fs%d\\1c&H00FFFFFF\\alpha&H99&}%s" % (tag, fam, ruby_fs, esc)
                out.append((seg_start, seg_end, txt, True, 0))
        return out

    for i, line in enumerate(lines):
        start = float(line["start"])
        end = float(line["end"])
        body = _escape_ass_text(line["text"])
        fname = _font_spec(_line_font_key(line["text"], script_family))[0]
        if romanize == "only" and script_family == "zh":
            fname = "Yu Gothic"  # romanized display text in the previous sans
        # Preview segment: static in the bottom (next) slot during the
        # previous line (mode >= 2). Absolute \pos, no margins — wrapped
        # lines anchor-grow cleanly from the slot baseline.
        if mode >= 2 and i > 0:
            ps = float(lines[i - 1]["start"])
            if ps < start - 0.05:
                text = "{\\pos(%d,%d)\\fn%s\\fs%d\\1c&H00FFFFFF\\alpha&H99&}%s" % (
                    play_x, y_bottom, fname, line_fs[i], body)
                events.append((ps, start, text, True, 0))
                events.extend(_ruby_events(i, ps, start, y_bottom, y_bottom, False, "preview"))
        # Current segment: held through the gap until the next line
        # starts (capped +4s for word-timed lines, mirroring the
        # extension's display-window blanking); scrolls up from the
        # bottom slot over the first 350ms (mode >= 2, not first line).
        seg_end = float(lines[i + 1]["start"]) if i + 1 < n else end
        if line.get("words"):
            seg_end = min(seg_end, end + 4.0)
        seg_end = max(seg_end, end, start + 0.5)
        cur_text = _karaoke_current_text(line)
        if mode >= 2 and i > 0:
            move = "\\move(%d,%d,%d,%d,0,%d)" % (
                play_x, y_bottom, play_x, mid_y[i], shift_ms)
            cur_text = "{%s\\fn%s\\fs%d}%s" % (move, fname, line_fs[i], cur_text)
        else:
            cur_text = "{\\pos(%d,%d)\\fn%s\\fs%d}%s" % (play_x, mid_y[i], fname, line_fs[i], cur_text)
        events.append((start, seg_end, cur_text, True, 0))
        if mode >= 2 and i > 0:
            events.extend(_ruby_events(i, start, seg_end, y_bottom, mid_y[i], True, "current"))
        else:
            events.extend(_ruby_events(i, start, seg_end, mid_y[i], mid_y[i], False, "current"))
        # Retained segment: from the next line's start, scrolls from the
        # current slot to the top slot over 350ms, then sits faded until
        # the following line starts (mode >= 3).
        if mode >= 3 and i + 1 < n:
            rs = float(lines[i + 1]["start"])
            re_ = float(lines[i + 2]["start"]) if i + 2 < n else float(lines[i + 1]["end"])
            if re_ > rs + 0.05:
                move = "\\move(%d,%d,%d,%d,0,%d)" % (
                    play_x, mid_y[i], play_x, top_y[i], shift_ms)
                text = "{%s\\fn%s\\fs%d\\1c&H00FFA95A\\alpha&H99&}%s" % (move, fname, line_fs[i], body)
                events.append((rs, re_, text, True, 0))
                events.extend(_ruby_events(i, rs, re_, mid_y[i], top_y[i], True, "retained"))
    events.sort(key=lambda e: e[0])
    return events


def _cc_to_lines(data):
    """YouTube json3 captions -> structured lines (one per caption event,
    per-segment word timings with absolute times)."""
    lines = []
    for ev in data.get("events", []) or []:
        segs = ev.get("segs") or []
        words = []
        ev_start = float(ev.get("tStartMs", 0)) / 1000.0
        for seg in segs:
            text = (seg.get("utf8") or "").strip()
            if not text:
                continue
            ws = ev_start + float(seg.get("tStartMs", 0) or 0) / 1000.0
            dur_ms = float(seg.get("dDurationMs", 0) or 0)
            words.append({
                "text": text, "start": ws,
                "end": ws + dur_ms / 1000.0 if dur_ms else ws + 0.3,
            })
        if not words:
            continue
        ev_dur = ev.get("dDurationMs")
        if ev_dur:
            end = ev_start + float(ev_dur) / 1000.0
        else:
            end = max(w["end"] for w in words)
        lines.append({
            "start": words[0]["start"],
            "end": max(end, words[-1]["end"]),
            "text": " ".join(w["text"] for w in words),
            "words": words,
        })
    return lines


_VTT_TIMING_RE = re.compile(
    r"(\d+):(\d{2}):(\d{2})\.(\d{3})\s+-->\s+(\d+):(\d{2}):(\d{2})\.(\d{3})"
)


def _vtt_to_lines(text):
    return [
        {"start": s, "end": e, "text": t, "words": None}
        for s, e, t in _vtt_to_events(text)
    ]


def _vtt_to_events(text):
    """WebVTT cues -> plain ASS events (cue-level timing, no karaoke)."""
    events = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = _VTT_TIMING_RE.match(lines[i].strip())
        if not m:
            i += 1
            continue

        def _t(g):
            return int(g[0]) * 3600 + int(g[1]) * 60 + int(g[2]) + int(g[3]) / 1000.0

        start = _t(m.groups()[:4])
        end = _t(m.groups()[4:])
        i += 1
        buf = []
        while i < len(lines) and lines[i].strip():
            buf.append(lines[i].strip())
            i += 1
        clean = re.sub(r"<[^>]+>", "", " ".join(buf)).strip()
        if clean:
            events.append((start, max(end, start + 0.5), clean))
    return events


def _banner_events(playing, next_text, duration, play_w=1280, scale=1.0):
    """ASS events for a single top-edge \"Playing ... Next ...\" line.

    The combined line stays centered when it fits the video width and
    scrolls horizontally across the top (with repeating copies) for the
    full duration when it is wider than the frame."""
    if playing is None and next_text is None:
        return []
    playing = str(playing or "").strip() or "(nothing)"
    next_text = str(next_text or "").strip() or "(none)"
    plain = f"Playing: {playing}   \u2022   Next: {next_text}"
    try:
        dur = float(duration or 0.0)
    except Exception:
        dur = 0.0
    if dur <= 0.0:
        dur = 600.0
    try:
        sc = float(scale or 1.0)
    except Exception:
        sc = 1.0
    fs = max(18, int(round(30 * min(1.35, max(0.85, sc)))))
    top_y = max(8, int(round(16 * fs / 30.0)))
    hm = max(20, int(round(32 * play_w / 1280.0)))
    fk = _line_font_key(plain)
    fname = _font_spec(fk)[0]
    # Bold text renders slightly wider than the regular measurement font;
    # overestimating keeps the scroll copy fully off-screen at cycle ends.
    tw = _text_width(plain, fs) * 1.10 + 10.0
    avail = float(play_w) - 2.0 * hm
    esc_play = _escape_ass_text(playing)
    esc_next = _escape_ass_text(next_text)
    colored = (
        "{\\1c&H00F9E867&}Playing:{\\1c&H00FFF2EE&} " + esc_play
        + "{\\1c&H00D0A79A&}   \u2022   "
        + "{\\1c&H00B672F4&}Next:{\\1c&H00FFF2EE&} " + esc_next
    )

    def _event_text(tag):
        return "{%s\\fn%s\\fs%d\\b1\\bord2\\shad1\\q2}%s" % (
            tag, fname, fs, colored
        )

    if tw <= avail:
        tag = "\\an8\\pos(%d,%d)" % (int(play_w) // 2, top_y)
        return [(0.0, dur, _event_text(tag), True, 0)]

    speed = max(48.0, 80.0 * play_w / 1280.0)
    gap = max(80.0, 150.0 * play_w / 1280.0)
    x1 = float(play_w) + hm
    x2 = -tw - hm
    span_sec = (x1 - x2) / speed
    period = (tw + gap) / speed
    move_ms = max(100, int(round(span_sec * 1000.0)))
    events = []
    k = 0
    while k * period < dur and k < 6000:
        t = k * period
        tag = "\\an7\\move(%d,%d,%d,%d,0,%d)" % (
            int(round(x1)), top_y, int(round(x2)), top_y, move_ms
        )
        events.append((t, t + span_sec + 0.05, _event_text(tag), True, 0))
        k += 1
    return events


def _ass_dialogue_line(ev):
    start, end, text = ev[0], ev[1], ev[2]
    karaoke = len(ev) > 3 and ev[3]
    margin_v = int(ev[4]) if len(ev) > 4 else 0
    clean = text if karaoke else _escape_ass_text(text)
    return (
        f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Default,,0,0,"
        f"{margin_v},,{clean}\n"
    )


def _write_ass(events, path, fontsize=52, play_res_x=1280):
    header = (
        "[Script Info]\nTitle: SYTKTV\nScriptType: v4.00+\n"
        f"PlayResX: {int(play_res_x)}\nPlayResY: 720\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, "
        "SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, "
        "MarginV, Encoding\n"
        f"Style: Default,Arial,{int(fontsize)},&H00FFA95A,&H00FFFFFF,&H00000000,&H64000000,"
        "-1,0,0,0,100,100,0,0,1,3,1,2,20,20,80,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, "
        "MarginR, MarginV, Effect, Text\n"
    )
    lines = [header]
    for ev in events:
        lines.append(_ass_dialogue_line(ev))
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(lines)


def _load_entry_lines(entry_dir, filename):
    try:
        with open(os.path.join(entry_dir, filename), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _pick_entry_subs(entry_dir, meta, source="auto"):
    """Subtitle file for playback per lyrics-source selection (shared by
    YouTube preprocess cache and Spotify capture cache). Auto order:
    word-synced LRCLIB (<=1s), Cohere ASR, manual CC, LRCLIB, auto CC,
    no-lyrics notice. Explicit lrc/cc/asr restrict to that family."""
    base = os.path.join(entry_dir, "subs.ass").replace("subs.ass", "")
    lrc = base + "subs_lrc.ass"
    legacy = os.path.join(entry_dir, "subs.ass")
    cc_man = base + "subs_cc.ass"
    cc_auto = base + "subs_asrcc.ass"
    asr = base + "subs_asr.ass"
    notice = base + "subs_none.ass"

    def _has(f):
        return bool(f) and os.path.exists(f) and os.path.getsize(f) > 0

    if source == "lrc":
        return lrc if _has(lrc) else (legacy if _has(legacy) else None)
    if source == "cc":
        return cc_man if _has(cc_man) else (cc_auto if _has(cc_auto) else None)
    if source == "asr":
        return asr if _has(asr) else None
    meta = meta or {}
    if (
        meta.get("lrclib_word_sync")
        and meta.get("lrclib_duration_diff") is not None
        and meta["lrclib_duration_diff"] <= 1.0
        and _has(lrc)
    ):
        return lrc
    for cand in (asr, cc_man, lrc, legacy, cc_auto, notice):
        if _has(cand):
            return cand
    return None


def _render_entry_play_subs(
    entry_dir, meta, source="auto", display_lines=1, romanize="off",
    scale=1.0, play_w=1280, script_family=None,
    banner_playing=None, banner_next=None, duration=None,
):
    """Generate subs_play.ass for an entry directory from structured lines;
    falls back to static subtitle files via _pick_entry_subs. When banner
    text is supplied, a top-edge single-line banner is included."""
    def _banner_for(lines):
        if banner_playing is None and banner_next is None:
            return []
        try:
            dur = duration
            if not dur:
                meta_ = meta if isinstance(meta, dict) else {}
                for key in ("duration", "trimmed_seconds", "recorded_seconds"):
                    val = meta_.get(key)
                    if val:
                        try:
                            dur = float(val)
                            break
                        except Exception:
                            pass
            if not dur:
                try:
                    dur = max(float(l.get("end") or 0.0) for l in (lines or [])) + 30.0
                except Exception:
                    dur = 600.0
            return _banner_events(
                banner_playing, banner_next, dur,
                play_w=play_w, scale=scale,
            )
        except Exception:
            return []

    families = []
    if source == "lrc":
        families = [("lines_lrc.json", None)]
    elif source == "cc":
        families = [("lines_cc.json", "manual"), ("lines_cc.json", "auto")]
    elif source == "asr":
        families = [("lines_asr.json", None)]
    else:
        meta = meta or {}
        if (
            meta.get("lrclib_word_sync")
            and meta.get("lrclib_duration_diff") is not None
            and meta["lrclib_duration_diff"] <= 1.0
        ):
            families.append(("lines_lrc.json", None))
        for fam in (("lines_asr.json", None), ("lines_cc.json", "manual"),
                    ("lines_lrc.json", None), ("lines_cc.json", "auto")):
            if fam not in families:
                families.append(fam)
    for filename, subkey in families:
        data = _load_entry_lines(entry_dir, filename)
        if data is None:
            continue
        lines = data.get(subkey) if subkey else data
        if lines:
            events = _lines_to_ass_events(
                lines, display_lines, romanize, scale,
                play_w=play_w, script_family=script_family,
            )
            banner = _banner_for(lines)
            if banner:
                events = sorted(banner + events, key=lambda e: e[0])
            out = os.path.join(entry_dir, "subs_play.ass")
            _write_ass(
                events,
                out,
                fontsize=max(10, int(round(52 * scale))),
                play_res_x=play_w,
            )
            return out
    fallback = _pick_entry_subs(entry_dir, meta, source)
    if not fallback or (banner_playing is None and banner_next is None):
        return fallback
    try:
        banner = _banner_for([])
        if not banner:
            return fallback
        out = os.path.join(entry_dir, "subs_play.ass")
        if os.path.abspath(fallback) == os.path.abspath(out):
            return fallback
        with open(fallback, encoding="utf-8") as f:
            static_ass = f.read()
        if static_ass and not static_ass.endswith("\n"):
            static_ass += "\n"
        static_ass += "".join(_ass_dialogue_line(ev) for ev in banner)
        with open(out, "w", encoding="utf-8") as f:
            f.write(static_ass)
        return out
    except Exception:
        return fallback
