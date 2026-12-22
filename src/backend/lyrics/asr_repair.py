"""Repair ASR word timestamps that Gemini Transcribe collapsed into a tiny span."""

from __future__ import annotations

import difflib
import re


def _norm(text):
    return re.sub(r"[\W_]+", "", str(text or ""), flags=re.UNICODE).lower()


def _collapsed_mask(words):
    n = len(words or [])
    bad = [False] * n
    run = 12
    if n < run:
        return bad
    for i in range(n - run + 1):
        try:
            span = float(words[i + run - 1]["end"]) - float(words[i]["start"])
        except Exception:
            continue
        if span < 1.0:
            for j in range(i, i + run):
                bad[j] = True
    return bad


def _match_reference_chunk(block_text, ref_items, words, bad, start_idx, end_idx):
    """Find the consecutive reference line range whose text best matches the
    collapsed block, using nearby timing to disambiguate repeated lyrics."""
    best = None
    next_word = None
    if end_idx + 1 < len(words):
        next_word = words[end_idx + 1]
    next_start = float(next_word["start"]) if next_word else None
    approx_offset = None
    if words and not bad[0]:
        first_norm = _norm(words[0].get("text"))
        ref0_norm = ref_items[0][1]
        if first_norm and ref0_norm and (
            ref0_norm.startswith(first_norm)
            or ref0_norm.startswith(first_norm[:1])
        ):
            try:
                approx_offset = float(words[0]["start"]) - float(ref_items[0][3])
            except Exception:
                approx_offset = None

    for a in range(len(ref_items)):
        combined = ""
        for b in range(a, min(len(ref_items), a + 12)):
            chunk_norm = ref_items[b][1]
            if not chunk_norm:
                continue
            combined += chunk_norm
            if len(combined) > len(block_text) * 2 + 12:
                break
            ratio = difflib.SequenceMatcher(
                None, block_text, combined, autojunk=False
            ).ratio()
            if ratio < 0.55:
                continue
            ref_a, ref_b = ref_items[a][0], ref_items[b][0]
            ref_start = ref_items[a][2]
            ref_end = (
                ref_items[b + 1][3]
                if b + 1 < len(ref_items)
                else ref_items[b][3]
            )
            if ref_end <= ref_start:
                ref_end = ref_items[b][3]
            if next_start is not None:
                target = next_start
                if approx_offset is not None:
                    target_pen = abs((ref_end + approx_offset) - next_start)
                else:
                    target_pen = abs(ref_end - next_start)
            else:
                target_pen = abs(ref_start - float(words[start_idx]["start"]))
            key = (-ratio, target_pen, a, b)
            if best is None or key < best[0]:
                best = (key, ratio, ref_a, ref_b)
    return best


def repair_collapsed_asr_timing(words, reference_lines):
    """Return words with collapsed dense blocks re-timed from reference
    lyric lines, or None when a collapsed block cannot be matched."""
    if not words or not reference_lines:
        return None
    bad = _collapsed_mask(words)
    if not any(bad):
        return [dict(w) for w in words]

    ref_items = []
    for line in reference_lines:
        if not isinstance(line, dict):
            continue
        norm = _norm(line.get("text"))
        if not norm:
            continue
        try:
            start = float(line.get("start"))
            end = float(line.get("end"))
        except Exception:
            continue
        if end <= start:
            continue
        ref_items.append((len(ref_items), norm, start, end, line))
    if not ref_items:
        return None

    out = [dict(w) for w in words]
    n = len(words)
    i = 0
    while i < n:
        if not bad[i]:
            i += 1
            continue
        start_idx = i
        while i + 1 < n and bad[i + 1]:
            i += 1
        end_idx = i
        i += 1

        block_norm = "".join(
            _norm(w.get("text")) for w in words[start_idx:end_idx + 1]
        )
        if not block_norm:
            return None
        match = _match_reference_chunk(
            block_norm, ref_items, words, bad, start_idx, end_idx
        )
        if match is None:
            return None
        _key, _ratio, ref_a, ref_b = match
        chunk = [item for item in ref_items if ref_a <= item[0] <= ref_b]
        if not chunk:
            return None

        prev_end = 0.0
        if start_idx > 0:
            try:
                prev_end = float(words[start_idx - 1]["end"])
            except Exception:
                prev_end = 0.0
        next_start = None
        if end_idx + 1 < n:
            try:
                next_start = float(words[end_idx + 1]["start"])
            except Exception:
                next_start = None

        offset = None
        # Prefer the following good word as an anchor to the next reference line.
        if end_idx + 1 < n and ref_b + 1 < len(ref_items):
            nw = _norm(words[end_idx + 1].get("text"))
            ref_next = ref_items[ref_b + 1]
            if nw and ref_next[1] and (
                ref_next[1].startswith(nw)
                or ref_next[1].startswith(nw[:max(1, min(2, len(nw)))])
            ):
                offset = float(words[end_idx + 1]["start"]) - ref_next[2]
        # Fallback: anchor the previous good word to the previous reference line end.
        if offset is None and start_idx > 0 and ref_a > 0:
            pw = _norm(words[start_idx - 1].get("text"))
            ref_prev = ref_items[ref_a - 1]
            if pw and ref_prev[1] and ref_prev[1].endswith(pw):
                prev_ref_end = (
                    ref_items[ref_a][2]
                    if ref_a < len(ref_items)
                    else ref_prev[3]
                )
                offset = float(words[start_idx - 1]["end"]) - prev_ref_end
        # Last resort: global offset from the first word/first reference line.
        if offset is None and start_idx > 0:
            first_norm = _norm(words[0].get("text"))
            ref0 = ref_items[0]
            if first_norm and ref0[1] and ref0[1].startswith(first_norm[:1]):
                offset = float(words[0]["start"]) - ref0[2]

        line_intervals = []
        for item in chunk:
            ls = item[2] + (offset or 0.0)
            le = item[3] + (offset or 0.0)
            line_intervals.append([ls, max(ls + 0.05, le)])
        if offset is None:
            # Proportional mapping into the available vocal gap.
            left = prev_end if start_idx > 0 else float(words[start_idx]["start"])
            span_ref = chunk[-1][3] - chunk[0][2]
            right = next_start if next_start is not None else left + max(1.0, span_ref)
            if right <= left:
                right = left + max(1.0, span_ref)
            scale = (right - left) / max(1e-6, span_ref)
            for k, item in enumerate(chunk):
                line_intervals[k] = [
                    left + (item[2] - chunk[0][2]) * scale,
                    left + (item[3] - chunk[0][2]) * scale,
                ]
        if start_idx > 0:
            line_intervals[0][0] = max(line_intervals[0][0], prev_end)
        if next_start is not None:
            line_intervals[-1][1] = min(line_intervals[-1][1], next_start)
        for k in range(1, len(line_intervals)):
            line_intervals[k][0] = max(
                line_intervals[k][0], line_intervals[k - 1][0]
            )
            line_intervals[k][1] = max(
                line_intervals[k][1], line_intervals[k][0] + 0.05
            )

        block_words = words[start_idx:end_idx + 1]
        word_lens = [max(1, len(_norm(w.get("text")))) for w in block_words]
        total_w = float(sum(word_lens)) or 1.0
        ref_lens = [max(1, len(item[1])) for item in chunk]
        total_r = float(sum(ref_lens)) or 1.0
        boundaries = []
        acc = 0.0
        for length in ref_lens:
            acc += length
            boundaries.append(acc / total_r)

        groups = [[] for _ in chunk]
        acc_w = 0.0
        for wi, wl in enumerate(word_lens):
            center = (acc_w + wl / 2.0) / total_w
            acc_w += wl
            li = 0
            while li < len(boundaries) - 1 and center > boundaries[li]:
                li += 1
            groups[li].append(wi)

        for li, indices in enumerate(groups):
            if not indices:
                continue
            ls, le = line_intervals[li]
            if le <= ls:
                le = ls + 0.05
            sub_total = float(sum(word_lens[k] for k in indices)) or 1.0
            cur = ls
            for k in indices:
                dur = (le - ls) * word_lens[k] / sub_total
                w = out[start_idx + k]
                w["start"] = round(cur, 3)
                w["end"] = round(cur + max(0.01, dur), 3)
                cur += dur

    # Ensure strict monotonic starts after repair.
    prev = 0.0
    for w in out:
        try:
            st = max(prev, float(w["start"]))
            en = max(st + 0.01, float(w["end"]))
        except Exception:
            st, en = prev, prev + 0.05
        w["start"], w["end"] = round(st, 3), round(en, 3)
        prev = st
    return out
