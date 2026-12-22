"""Corrected lyric line mapping onto ASR timestamps with drift guards."""

import difflib
import math

from backend.lyrics.asr_alignment import (
    _align_tokens_to_words,
    _asr_map_corrected_words,
)
from backend.lyrics.asr_text import (
    _asr_align_keys,
    _asr_lang_base,
    _asr_tokenize_line,
    _has_stray_latin_in_cjk,
    _norm_script_text,
    _zh_to_simplified,
)
from backend.lyrics.diarization import (
    canonical_speaker,
    clean_speaker,
    clean_speaker_gender,
    known_speakers_from_words,
    line_speaker,
    uniform_speaker,
    word_speaker,
)
from backend.services.lyrics_render import _join_cjk_words


def _line_drift_rejected(corr_text, pool_words, lang_base, lrc_norm):
    """Guard against wild per-line hallucination when source_ids anchor a line."""
    raw_text = " ".join(str(w.get("text") or "") for w in pool_words)
    if _has_stray_latin_in_cjk(corr_text, raw_text, lrc_norm):
        return True
    corr_norm = _norm_script_text(corr_text)
    if corr_norm and lrc_norm and corr_norm in lrc_norm:
        return False
    corr_toks = _asr_tokenize_line(corr_text, lang_base)
    raw_toks = [str(w.get("text") or "") for w in pool_words]
    if not corr_toks or not raw_toks:
        return False
    ck = "".join(_asr_align_keys(corr_toks, lang_base))
    rk = "".join(_asr_align_keys(raw_toks, lang_base))
    if not ck or not rk:
        return False
    sim = difflib.SequenceMatcher(None, ck, rk, autojunk=False).ratio()
    ratio = len(ck) / float(max(1, len(rk)))
    if sim < 0.15 and (ratio > 2.5 or ratio < 0.35):
        return True
    return False


def _split_overlong_line_words(line_words, lang_base):
    """Break a line on internal vocal pauses (> 0.65s) and recursively split
    lines that exceed karaoke length/duration caps at the best boundary."""
    if not line_words:
        return []
    fam = lang_base if lang_base in ("ja", "zh") else None
    if lang_base == "zh":
        max_chars, max_dur, min_toks = 8, 6.8, 2
    elif lang_base == "ja":
        max_chars, max_dur, min_toks = 16, 6.8, 2
    elif lang_base == "ko":
        max_chars, max_dur, min_toks = 32, 6.8, 2
    else:
        max_chars, max_dur, min_toks = 46, 6.8, 2

    # 1. Split first on clear vocal pauses inside merged lines.
    pause_groups = []
    cur = [line_words[0]]
    for w in line_words[1:]:
        speaker_changed = word_speaker(w) != word_speaker(cur[-1])
        if float(w["start"]) - float(cur[-1]["end"]) > 0.65 or speaker_changed:
            pause_groups.append(cur)
            cur = [w]
        else:
            cur.append(w)
    if cur:
        pause_groups.append(cur)

    def _split_rec(seg):
        joined = _join_cjk_words(seg, fam)[0]
        dur = float(seg[-1]["end"]) - float(seg[0]["start"])
        if (len(joined) <= max_chars and dur <= max_dur) or len(seg) < min_toks * 2:
            return [seg]
        # Cumulative char lengths for balance scoring.
        lengths = [len(w["text"]) for w in seg]
        total_len = max(1, sum(lengths))
        best_k = None
        best_score = -1e9
        prefix = lengths[0]
        for k in range(min_toks, len(seg) - min_toks + 1):
            gap = max(0.0, float(seg[k]["start"]) - float(seg[k - 1]["end"]))
            prev_t = str(seg[k - 1]["text"] or "").strip()
            next_t = str(seg[k]["text"] or "").strip()
            score = gap * 8.0
            if prev_t and prev_t[-1] in ".,!?;:、，。！？…":
                score += 4.0
            if (
                lang_base not in ("zh", "ja")
                and prev_t
                and any("a" <= c <= "z" or "A" <= c <= "Z" for c in prev_t)
                and next_t
                and next_t[0].isupper()
                and k >= 2
            ):
                score += 3.0
            right_len = total_len - prefix
            score -= (abs(prefix - right_len) / float(total_len)) * 2.5
            if score > best_score:
                best_score = score
                best_k = k
            prefix += lengths[k]
        if best_k is None:
            return [seg]
        return _split_rec(seg[:best_k]) + _split_rec(seg[best_k:])

    out = []
    for grp in pause_groups:
        out.extend(_split_rec(grp))
    return out


def _build_structured_line(line_words, lang_base, next_start=None):
    fam = lang_base if lang_base in ("ja", "zh") else None
    start = float(line_words[0]["start"])
    end = float(line_words[-1]["end"])
    if next_start is not None:
        if next_start > end:
            end = min(end + 0.5, next_start)
    else:
        end = end + 0.5
    words_out = []
    for w in line_words:
        wd = {
            "text": w["text"],
            "start": float(w["start"]),
            "end": float(w["end"]),
        }
        sp = word_speaker(w)
        if sp:
            wd["speaker"] = sp
        words_out.append(wd)
    entry = {
        "start": round(start, 3),
        "end": round(max(end, start + 0.5), 3),
        "text": _join_cjk_words(line_words, fam)[0],
        "words": words_out,
    }
    line_sp = uniform_speaker(words_out)
    if line_sp:
        entry["speaker"] = line_sp
    return entry


def _asr_map_corrected_lines(
    corrected_lines,
    input_lines,
    orig_words,
    duration,
    language,
    lrc_text=None,
    speaker_genders=None,
):
    """Map LLM-corrected lines onto ASR word timestamps while preserving
    line boundaries via ``source_ids``.

    Returns ``(words, lines)`` where ``words`` is the flat monotonic list for
    ``transcript.json`` and ``lines`` is the structured list for
    ``lines_asr.json``. Optional diarization ``speaker`` labels are inherited
    from aligned ASR words and fall back to validated line/neighbour labels;
    validated ``speaker_genders`` guesses are attached to each structured line.
    """
    lang_base = _asr_lang_base(language)
    n_in = len(input_lines or [])
    known = known_speakers_from_words(orig_words)
    for il in input_lines or []:
        sp = line_speaker(il)
        if sp and sp not in known:
            known.append(sp)
    genders = {}
    for label, gender in (speaker_genders or {}).items():
        canonical = canonical_speaker(label, known)
        normalized = clean_speaker_gender(gender)
        if canonical and normalized:
            genders[canonical] = normalized

    def _attach_genders(lines):
        for line in lines or []:
            if not isinstance(line, dict):
                continue
            sp = clean_speaker(line.get("speaker"))
            gender = genders.get(sp) if sp else ""
            if gender:
                line["speaker_gender"] = gender
        return lines

    def _corr_item(cl, text):
        item = {
            "text": text,
            "start": cl.get("start"),
            "end": cl.get("end"),
        }
        sp = clean_speaker(cl.get("speaker"))
        if sp:
            item["speaker"] = sp
        return item

    has_ids = bool(corrected_lines) and all(
        isinstance(line.get("source_ids"), list) for line in corrected_lines
    )
    if not has_ids or n_in == 0:
        words = _asr_map_corrected_words(
            corrected_lines, orig_words, duration, language
        )
        from backend.services.lyrics_render import _words_to_lines

        lines = _words_to_lines(words) if words else None
        return words, _attach_genders(lines)

    lrc_norm = _norm_script_text(lrc_text or "")

    # Partition corrected lines into contiguous groups sharing anchored input ids
    # or unanchored inserted lines (source_ids == []).
    groups = []
    for cl in corrected_lines:
        sids = sorted({
            int(i) for i in (cl.get("source_ids") or [])
            if isinstance(i, int) and 0 <= int(i) < n_in
        })
        text = str(cl.get("text") or "").strip()
        if not text:
            continue
        if not sids:
            groups.append({"sids": [], "items": [_corr_item(cl, text)]})
            continue
        if groups:
            last_anchored = next(
                (g for g in reversed(groups) if g["sids"]), None
            )
            if last_anchored is not None:
                prev_max = max(last_anchored["sids"])
                cur_min = min(sids)
                if (set(sids) & set(last_anchored["sids"])) or (
                    cur_min < prev_max and prev_max - cur_min <= 2
                ):
                    if groups[-1] is last_anchored:
                        last_anchored["sids"] = sorted(
                            set(last_anchored["sids"]) | set(sids)
                        )
                        last_anchored["items"].append(_corr_item(cl, text))
                        continue
                if cur_min < prev_max:
                    # Significantly non-monotonic ids: fall back to global alignment.
                    words = _asr_map_corrected_words(
                        corrected_lines, orig_words, duration, language
                    )
                    from backend.services.lyrics_render import _words_to_lines

                    lines = _words_to_lines(words) if words else None
                    return words, _attach_genders(lines)
        groups.append({"sids": sids, "items": [_corr_item(cl, text)]})

    if not groups:
        return [], None

    flat_orig = []
    line_ranges = []
    for il in input_lines:
        lw = il.get("words") or []
        a = len(flat_orig)
        flat_orig.extend(lw)
        line_ranges.append((a, len(flat_orig)))
    orig_cursor = 0

    per_line_words = []
    for gi, grp in enumerate(groups):
        if grp["sids"]:
            s_lo = grp["sids"][0]
            s_hi = grp["sids"][-1]
            raw_lo = line_ranges[s_lo][0]
            raw_hi = line_ranges[s_hi][1]
            prev_lo = line_ranges[max(0, s_lo - 1)][0]
            pool_start = max(orig_cursor, prev_lo) if s_lo > 0 else orig_cursor
            if pool_start >= raw_hi:
                pool_start = raw_lo
            lookahead_hi = (
                min(len(flat_orig), raw_hi + 3, line_ranges[s_hi + 1][1])
                if s_hi + 1 < n_in
                else raw_hi
            )
            pool_words = flat_orig[pool_start:lookahead_hi]
            if not pool_words:
                continue
            combined_text = " ".join(it["text"] for it in grp["items"])
            if _line_drift_rejected(combined_text, pool_words, lang_base, lrc_norm):
                # Revert only this hallucinated/drifted group to raw ASR lines.
                for sid in grp["sids"]:
                    a_sid, b_sid = line_ranges[sid]
                    rw = list(flat_orig[max(orig_cursor, a_sid):b_sid])
                    if rw:
                        per_line_words.append(rw)
                orig_cursor = max(orig_cursor, raw_hi)
                continue
            grp_tokens = []
            grp_spans = []
            grp_line_speakers = []
            ls_pool = float(pool_words[0]["start"])
            end_anchor_idx = max(pool_start, min(lookahead_hi - 1, raw_hi - 1))
            le_pool = float(flat_orig[end_anchor_idx]["end"])
            src_speakers = []
            for sid in grp["sids"]:
                sp = line_speaker(input_lines[sid])
                if sp and sp not in src_speakers:
                    src_speakers.append(sp)
            src_fallback = src_speakers[0] if len(src_speakers) == 1 else ""
            for it in grp["items"]:
                toks = _asr_tokenize_line(it["text"], lang_base)
                if not toks:
                    continue
                a = len(grp_tokens)
                grp_tokens.extend(toks)
                grp_spans.append((a, len(grp_tokens), ls_pool, le_pool))
                item_sp = canonical_speaker(it.get("speaker"), known)
                grp_line_speakers.append(item_sp or src_fallback or None)
            if not grp_tokens:
                continue
            mapped, matched_rel_end = _align_tokens_to_words(
                grp_tokens,
                pool_words,
                lang_base,
                duration=duration,
                line_spans=grp_spans,
                return_orig_end=True,
                line_speakers=grp_line_speakers,
            )
            if matched_rel_end > 0:
                orig_cursor = max(orig_cursor, pool_start + matched_rel_end)
            for a, b, _ls, _le in grp_spans:
                lw = mapped[a:b]
                if lw:
                    per_line_words.extend(_split_overlong_line_words(lw, lang_base))
        else:
            # Restored line with source_ids == []: distribute across [start, end]
            # clamped between surrounding anchored timestamps.
            prev_end = (
                per_line_words[-1][-1]["end"]
                if per_line_words
                else 0.0
            )
            prev_speaker = (
                word_speaker(per_line_words[-1][-1])
                if per_line_words and per_line_words[-1]
                else ""
            )
            next_start = None
            next_speaker = ""
            for ng in groups[gi + 1:]:
                if ng["sids"]:
                    nw = input_lines[ng["sids"][0]].get("words") or []
                    if nw:
                        next_start = float(nw[0]["start"])
                        if not next_speaker:
                            for sid in ng["sids"]:
                                next_speaker = line_speaker(input_lines[sid])
                                if next_speaker:
                                    break
                        break
            if duration and float(duration) > 0:
                dur_f = float(duration)
                next_start = dur_f if next_start is None else min(dur_f, next_start)
            for it in grp["items"]:
                toks = _asr_tokenize_line(it["text"], lang_base)
                if not toks:
                    continue
                restored_sp = canonical_speaker(it.get("speaker"), known)
                if not restored_sp:
                    restored_sp = prev_speaker or next_speaker
                try:
                    ls = float(it.get("start") or prev_end)
                    le = float(it.get("end") or (ls + max(0.5, 0.25 * len(toks))))
                except Exception:
                    ls = prev_end
                    le = prev_end + max(0.5, 0.25 * len(toks))
                if not math.isfinite(ls):
                    ls = prev_end
                if not math.isfinite(le) or le <= ls:
                    le = ls + max(0.4, 0.2 * len(toks))
                ls = max(prev_end, ls)
                if next_start is not None:
                    le = min(le, next_start)
                if le <= ls + 0.05:
                    continue
                weights = [max(1, len(t)) for t in toks]
                tot = float(sum(weights)) or 1.0
                span = le - ls
                cur = ls
                lw = []
                for off, t in enumerate(toks):
                    d = span * weights[off] / tot
                    word = {
                        "text": t,
                        "start": round(cur, 3),
                        "end": round(cur + d, 3),
                    }
                    if restored_sp:
                        word["speaker"] = restored_sp
                    lw.append(word)
                    cur += d
                prev_end = le
                if restored_sp:
                    prev_speaker = restored_sp
                per_line_words.extend(_split_overlong_line_words(lw, lang_base))

    # Enforce strict monotonic starts across lines (+ Simplified Chinese for zh).
    flat_words = []
    final_line_words = []
    prev_st = 0.0
    dur = float(duration) if duration and float(duration) > 0 else None
    for lw in per_line_words:
        cleaned = []
        for w in lw:
            st = max(0.0, float(w["start"]), prev_st)
            en = float(w["end"])
            if dur is not None:
                st = min(st, max(0.0, dur - 0.01))
            if not math.isfinite(en) or en <= st:
                en = st + 0.05
            if dur is not None:
                en = min(max(en, st + 0.01), dur)
            prev_st = st
            wtxt = _zh_to_simplified(w["text"]) if lang_base == "zh" else w["text"]
            nw = {"text": wtxt, "start": round(st, 3), "end": round(en, 3)}
            sp = word_speaker(w)
            if sp:
                nw["speaker"] = sp
            cleaned.append(nw)
            flat_words.append(nw)
        if cleaned:
            final_line_words.append(cleaned)

    out_lines = []
    for i, lw in enumerate(final_line_words):
        nxt_s = (
            float(final_line_words[i + 1][0]["start"])
            if i + 1 < len(final_line_words)
            else None
        )
        out_lines.append(_build_structured_line(lw, lang_base, next_start=nxt_s))
    return flat_words, _attach_genders(out_lines)
