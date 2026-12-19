"""ASR word grouping and phonetic/fuzzy token alignment to timestamps."""

import difflib
import math

from backend.lyrics.asr_text import (
    _asr_align_keys,
    _asr_lang_base,
    _asr_tokenize_line,
)
from backend.lyrics.diarization import (
    canonical_speaker,
    fill_missing_speakers,
    known_speakers_from_words,
    speaker_from_span,
    uniform_speaker,
    word_speaker,
)
from backend.services.lyrics_render import _SENTENCE_END_RE, _join_cjk_words


def _pregroup_asr_words(words):
    """Group raw ASR words into input lines with integer IDs for Gemini.

    Unlike ``_words_to_lines``, avoids splitting on mid-phrase periods when
    the inter-word gap is tiny (< 0.25s), preventing broken words such as
    ``서 있. / 던 날`` before the LLM sees the transcript.
    """
    grouped = []
    cur = []
    n = len(words)
    for idx, w in enumerate(words):
        if cur:
            gap = float(w["start"]) - float(cur[-1]["end"])
            dur = float(w["end"]) - float(cur[0]["start"])
            chars = sum(len(x["text"]) + 1 for x in cur)
            speaker_changed = word_speaker(cur[-1]) != word_speaker(w)
            if gap > 0.7 or dur > 6.5 or chars > 48 or speaker_changed:
                grouped.append(cur)
                cur = []
        cur.append(w)
        nxt_gap = (
            float(words[idx + 1]["start"]) - float(w["end"])
            if idx + 1 < n
            else 999.0
        )
        w_txt = (w["text"] or "").strip()
        if _SENTENCE_END_RE.search(w_txt):
            nxt_txt = (words[idx + 1]["text"] or "").strip() if idx + 1 < n else ""
            chars = sum(len(x["text"]) + 1 for x in cur)
            looks_stray_period = (
                idx + 1 < n
                and nxt_gap < 0.25
                and w_txt.endswith(".")
                and chars < 28
                and not (nxt_txt[:1].isupper())
            )
            if not looks_stray_period:
                grouped.append(cur)
                cur = []
    if cur:
        grouped.append(cur)

    lines = []
    for li, line in enumerate(grouped):
        start = float(line[0]["start"])
        end = float(line[-1]["end"])
        if li + 1 < len(grouped):
            nxt = float(grouped[li + 1][0]["start"])
            if nxt > end:
                end = min(end + 0.5, nxt)
        else:
            end = end + 0.5
        _all = "".join(w["text"] for w in line)
        if any(0x3040 <= ord(c) <= 0x30FF or 0xFF66 <= ord(c) <= 0xFF9D for c in _all):
            _fam = "ja"
        elif any(0xAC00 <= ord(c) <= 0xD7A3 for c in _all):
            _fam = "ko"
        elif any(0x3400 <= ord(c) <= 0x9FFF or 0xF900 <= ord(c) <= 0xFAFF for c in _all):
            _fam = "zh"
        else:
            _fam = None
        words_out = []
        for w in line:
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
            "id": li,
            "start": start,
            "end": max(end, start + 0.5),
            "text": _join_cjk_words(line, _fam)[0],
            "words": words_out,
        }
        line_sp = uniform_speaker(words_out)
        if line_sp:
            entry["speaker"] = line_sp
        lines.append(entry)
    return lines


def _fuzzy_align_replace_block(corr_keys, orig_keys, i1, i2, j1, j2, mapping):
    """Monotonic DP alignment inside an unequal-length replace block.

    Supports 1-to-1 phonetic fuzzy matches (similarity >= 0.45) and 1-to-many /
    many-to-1 merged tokens (e.g. ``遥`` <-> ``は る か`` or ``you've`` <->
    ``you have``), assigning a [orig_start_idx, orig_end_idx] span or single
    index per matched corrected token.
    """
    n_c = i2 - i1
    n_o = j2 - j1
    if n_c <= 0 or n_o <= 0:
        return
    if n_c == n_o:
        for k in range(n_c):
            mapping[i1 + k] = (j1 + k, j1 + k)
        return

    # Guard against huge DP on malformed blocks.
    if n_c * n_o > 2500:
        return

    def _sim(a, b):
        if not a or not b:
            return 0.0
        if a == b:
            return 1.0
        return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()

    # DP table: score[a][b] = best score aligning corr[0:a] and orig[0:b]
    dp = [[0.0] * (n_o + 1) for _ in range(n_c + 1)]
    bp = [[None] * (n_o + 1) for _ in range(n_c + 1)]
    for a in range(1, n_c + 1):
        dp[a][0] = dp[a - 1][0] - 0.05
        bp[a][0] = ("skip_c", a - 1, 0)
    for b in range(1, n_o + 1):
        dp[0][b] = dp[0][b - 1] - 0.05
        bp[0][b] = ("skip_o", 0, b - 1)

    for a in range(1, n_c + 1):
        ck = corr_keys[i1 + a - 1]
        for b in range(1, n_o + 1):
            best = dp[a - 1][b] - 0.05
            act = ("skip_c", a - 1, b)
            cand_o = dp[a][b - 1] - 0.05
            if cand_o > best:
                best = cand_o
                act = ("skip_o", a, b - 1)
            # 1-to-1 match
            s11 = _sim(ck, orig_keys[j1 + b - 1])
            if s11 >= 0.45:
                v = dp[a - 1][b - 1] + s11
                if v > best:
                    best = v
                    act = ("match", a - 1, b - 1, 1, 1)
            # 1-to-k (1 corrected token spans up to 3 orig tokens)
            for ko in (2, 3):
                if b >= ko:
                    ok_join = "".join(orig_keys[j1 + b - ko:j1 + b])
                    s1k = _sim(ck, ok_join)
                    if s1k >= 0.65:
                        v = dp[a - 1][b - ko] + s1k + 0.1
                        if v > best:
                            best = v
                            act = ("match", a - 1, b - ko, 1, ko)
            # k-to-1 (up to 3 corrected tokens span 1 orig token)
            for kc in (2, 3):
                if a >= kc:
                    ck_join = "".join(corr_keys[i1 + a - kc:i1 + a])
                    sk1 = _sim(ck_join, orig_keys[j1 + b - 1])
                    if sk1 >= 0.65:
                        v = dp[a - kc][b - 1] + sk1 + 0.1
                        if v > best:
                            best = v
                            act = ("match", a - kc, b - 1, kc, 1)
            dp[a][b] = best
            bp[a][b] = act

    a, b = n_c, n_o
    while a > 0 or b > 0:
        act = bp[a][b]
        if act is None:
            break
        kind = act[0]
        if kind == "match":
            _, pa, pb, kc, ko = act
            if kc == 1:
                mapping[i1 + pa] = (j1 + pb, j1 + pb + ko - 1)
            else:
                # Multiple corrected tokens share one orig token span: leave to
                # interpolation only if span has multiple tokens, OR record span
                # so caller can split the single orig word's interval across kc.
                for off in range(kc):
                    mapping[i1 + pa + off] = (j1 + pb, j1 + pb + ko - 1, off, kc)
            a, b = pa, pb
        else:
            a, b = act[1], act[2]


def _align_tokens_to_words(
    tokens,
    orig_words,
    lang_base,
    duration=None,
    line_spans=None,
    return_orig_end=False,
    line_speakers=None,
):
    """Map ``tokens`` onto ``orig_words`` timestamps using phonetic keys + DP."""
    if not tokens:
        return ([], 0) if return_orig_end else []
    orig_texts = [str(w.get("text") or "") for w in (orig_words or [])]
    corr_keys = _asr_align_keys(tokens, lang_base)
    orig_keys = _asr_align_keys(orig_texts, lang_base)

    mapping = [None] * len(tokens)
    sm = difflib.SequenceMatcher(None, corr_keys, orig_keys, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                mapping[i1 + k] = (j1 + k, j1 + k)
        elif tag == "replace":
            _fuzzy_align_replace_block(
                corr_keys, orig_keys, i1, i2, j1, j2, mapping
            )

    last_orig_idx = max(
        (m[1] for m in mapping if m is not None and m[1] < len(orig_words)),
        default=-1,
    )

    times = [None] * len(tokens)
    for i, m_item in enumerate(mapping):
        if m_item is None:
            continue
        oi0 = m_item[0]
        oi1 = m_item[1]
        if oi0 >= len(orig_words) or oi1 >= len(orig_words):
            continue
        try:
            st = float(orig_words[oi0].get("start", 0.0))
            en = float(orig_words[oi1].get("end", st))
        except Exception:
            continue
        if not (math.isfinite(st) and math.isfinite(en)):
            continue
        if en < st:
            st, en = en, st
        if len(m_item) == 4:
            # k corrected tokens sharing one orig span: subdivide proportionally
            _, _, off, kc = m_item
            span = max(0.02, en - st)
            step = span / float(kc)
            times[i] = [st + off * step, st + (off + 1) * step]
        else:
            times[i] = [st, en]

    if line_spans is None:
        ls = float(orig_words[0]["start"]) if orig_words else 0.0
        le = float(orig_words[-1]["end"]) if orig_words else 0.0
        line_spans = [(0, len(tokens), ls, le)]

    def _prev_time(idx, which="end"):
        for k in range(idx - 1, -1, -1):
            if times[k] is not None:
                return times[k][1 if which == "end" else 0]
        return None

    def _next_time(idx, which="start"):
        for k in range(idx, len(times)):
            if times[k] is not None:
                return times[k][0 if which == "start" else 1]
        return None

    matched_durs = []
    matched_lens = []
    for idx, tp in enumerate(times):
        if tp is not None and tp[1] > tp[0]:
            matched_durs.append(tp[1] - tp[0])
            matched_lens.append(max(1, len(tokens[idx])))
    if matched_durs:
        _sd = sorted(matched_durs)
        med_dur = _sd[len(_sd) // 2]
        avg_len = sum(matched_lens) / float(len(matched_lens))
    else:
        med_dur, avg_len = 0.3, 1.0
    avg_len = max(1.0, avg_len)

    def _est_dur(k):
        return max(0.06, med_dur * max(1, len(tokens[k])) / avg_len)

    def _seg_ideal(seg_start, seg_end):
        return sum(_est_dur(k) for k in range(seg_start, seg_end))

    def _distribute(seg_start, seg_end, left, right):
        weights = [max(1, len(tokens[k])) for k in range(seg_start, seg_end)]
        total = float(sum(weights)) or 1.0
        span = max(0.01, right - left)
        cur = left
        for off, k in enumerate(range(seg_start, seg_end)):
            d = span * weights[off] / total
            times[k] = [cur, cur + d]
            cur += d

    for a, b, ls, le in line_spans:
        valid_window = le > ls
        if not any(times[k] is not None for k in range(a, b)):
            ideal = _seg_ideal(a, b)
            if valid_window:
                left, right = ls, le
            else:
                left, right = _prev_time(a), _next_time(b)
                if left is None and right is None:
                    left, right = 0.0, max(0.1, ideal)
                elif left is None:
                    left = max(0.0, right - max(0.1, ideal))
                elif right is None:
                    right = left + max(0.1, ideal)
            _distribute(a, b, left, right)
            continue
        i = a
        while i < b:
            if times[i] is not None:
                i += 1
                continue
            seg_start = i
            while i < b and times[i] is None:
                i += 1
            seg_end = i
            k_count = seg_end - seg_start
            ideal = _seg_ideal(seg_start, seg_end)
            prev_i = (
                seg_start - 1
                if seg_start > a and times[seg_start - 1] is not None
                else None
            )
            next_i = (
                seg_end
                if seg_end < b and times[seg_end] is not None
                else None
            )
            prev_end = (
                times[prev_i][1] if prev_i is not None
                else _prev_time(seg_start)
            )
            next_start = (
                times[next_i][0] if next_i is not None
                else _next_time(seg_end)
            )
            if prev_end is not None:
                gap_l = prev_end
            elif valid_window:
                gap_l = ls
            elif next_start is not None:
                gap_l = max(0.0, next_start - ideal)
            else:
                gap_l = 0.0
            if next_start is not None:
                gap_r = next_start
            elif valid_window and le > gap_l:
                gap_r = le
            else:
                gap_r = gap_l + ideal
            gap = max(0.0, gap_r - gap_l)
            min_gap = max(0.06 * k_count, 0.05)
            if gap >= min_gap:
                span = min(ideal, gap)
                if prev_i is None and next_start is not None:
                    left, right = gap_r - span, gap_r
                else:
                    left, right = gap_l, gap_l + span
                _distribute(seg_start, seg_end, left, right)
                continue
            borrowed = False
            if next_i is not None and times[next_i] is not None:
                ns, ne = times[next_i]
                dur = ne - ns
                if dur > 0.1:
                    take = min(
                        ideal,
                        max(0.05 * k_count, dur * 0.5),
                        max(0.05, dur - 0.05),
                    )
                    if take > 0.02:
                        times[next_i] = [ns + take, ne]
                        _distribute(seg_start, seg_end, ns, ns + take)
                        borrowed = True
            if not borrowed and prev_i is not None and times[prev_i] is not None:
                ps, pe = times[prev_i]
                dur = pe - ps
                if dur > 0.1:
                    take = min(
                        ideal,
                        max(0.05 * k_count, dur * 0.5),
                        max(0.05, dur - 0.05),
                    )
                    if take > 0.02:
                        times[prev_i] = [ps, pe - take]
                        _distribute(seg_start, seg_end, pe - take, pe)
                        borrowed = True
            if not borrowed:
                if valid_window and prev_i is None and next_i is None:
                    left, right = ls, le
                elif next_start is not None:
                    span = max(min_gap, ideal)
                    if next_start > span:
                        left, right = next_start - span, next_start
                    else:
                        left, right = 0.0, max(span, 0.05 * k_count)
                elif prev_end is not None:
                    left, right = prev_end, prev_end + max(min_gap, ideal)
                elif valid_window:
                    left, right = ls, le
                else:
                    left, right = 0.0, max(0.1, ideal)
                _distribute(seg_start, seg_end, left, right)

    speakers = [None] * len(tokens)
    for i, m_item in enumerate(mapping):
        if m_item is None:
            continue
        sp = speaker_from_span(orig_words, m_item[0], m_item[1])
        if sp:
            speakers[i] = sp
    fill_missing_speakers(speakers, line_spans, line_speakers)

    words = []
    prev_start = 0.0
    dur = float(duration) if duration and float(duration) > 0 else None
    for tok, tpair, sp in zip(tokens, times, speakers):
        if tpair is None:
            continue
        st, en = float(tpair[0]), float(tpair[1])
        st = max(0.0, st, prev_start)
        if dur is not None:
            st = min(st, dur)
        if not math.isfinite(en) or en <= st:
            en = st + 0.05
        if dur is not None:
            st = min(st, max(0.0, dur - 0.01))
            en = min(max(en, st + 0.01), dur)
        prev_start = st
        word = {
            "text": tok,
            "start": round(st, 3),
            "end": round(en, 3),
        }
        if sp:
            word["speaker"] = sp
        words.append(word)
    if return_orig_end:
        return words, last_orig_idx + 1
    return words


def _asr_map_corrected_words(corrected_lines, orig_words, duration, language):
    """Map LLM-corrected lyric lines globally onto ASR word timestamps.

    Kept for backward compatibility and as fallback when ``source_ids`` are
    not present or non-monotonic.
    """
    lang_base = _asr_lang_base(language)
    known = known_speakers_from_words(orig_words)
    tokens = []
    line_spans = []
    line_speakers = []
    for line in corrected_lines or []:
        text = str(line.get("text") or "").strip()
        toks = _asr_tokenize_line(text, lang_base)
        if not toks:
            continue
        ls = float(line.get("start") or 0.0)
        le = float(line.get("end") or 0.0)
        if not math.isfinite(ls):
            ls = 0.0
        if not math.isfinite(le):
            le = 0.0
        if duration and float(duration) > 0:
            dur = float(duration)
            ls = max(0.0, min(dur, ls))
            le = max(0.0, min(dur, le))
        a = len(tokens)
        tokens.extend(toks)
        line_spans.append((a, len(tokens), ls, le))
        line_speakers.append(canonical_speaker(line.get("speaker"), known))
    return _align_tokens_to_words(
        tokens,
        orig_words,
        lang_base,
        duration=duration,
        line_spans=line_spans,
        line_speakers=line_speakers,
    )
