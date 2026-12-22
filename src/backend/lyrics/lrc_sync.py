"""Estimate a constant offset between synced LRC lines and a vocals stem."""

from __future__ import annotations

import os


def _merged_intervals(lines):
    intervals = []
    for line in lines or []:
        try:
            start = float(line.get("start"))
            end = float(line.get("end"))
        except Exception:
            continue
        if end > start:
            intervals.append((start, end))
    if not intervals:
        return []
    intervals.sort()
    merged = [list(intervals[0])]
    for start, end in intervals[1:]:
        if start <= merged[-1][1]:
            if end > merged[-1][1]:
                merged[-1][1] = end
        else:
            merged.append([start, end])
    return [(start, end) for start, end in merged]


def estimate_lrc_offset(lines, vocals_path, max_shift=20.0, step=0.05,
                        min_gain=0.015):
    """Return the constant seconds offset to add to lyric times so the lyric
    intervals overlap the sung vocal energy as closely as possible.

    Only returns a non-zero offset for a clear, interior peak that covers
    noticeably more vocal energy than the unshifted timeline.
    """
    intervals = _merged_intervals(lines)
    if not intervals or not vocals_path or not os.path.isfile(vocals_path):
        return 0.0
    try:
        import numpy as np
        import soundfile as sf

        audio, sr = sf.read(vocals_path, dtype="float32", always_2d=True)
        if not len(audio) or sr <= 0:
            return 0.0
        mono = audio.mean(axis=1)
        hop = max(1, int(round(sr * step)))
        n = len(mono) // hop
        if n < 20:
            return 0.0
        frames = mono[:n * hop].reshape(n, hop)
        rms = np.sqrt(np.mean(frames * frames, axis=1))
        total = float(rms.sum())
        if total <= 1e-8:
            return 0.0
        prefix = np.concatenate(([0.0], np.cumsum(rms, dtype=np.float64)))
        duration = n * step

        def _score(offset):
            energy = 0.0
            for start, end in intervals:
                s = max(0.0, start + offset)
                e = min(duration, end + offset)
                if e <= s:
                    continue
                i0 = min(n, max(0, int(round(s / step))))
                i1 = min(n, max(0, int(round(e / step))))
                if i1 > i0:
                    energy += prefix[i1] - prefix[i0]
            return energy / total

        base_score = _score(0.0)
        steps = int(round(max_shift / step))
        best_shift = 0.0
        best_score = base_score
        for k in range(-steps, steps + 1):
            offset = round(k * step, 4)
            if abs(offset) < 1e-9:
                continue
            score = _score(offset)
            if (
                score > best_score + 1e-9
                or (abs(score - best_score) <= 1e-9 and abs(offset) < abs(best_shift))
            ):
                best_score = score
                best_shift = offset
        if abs(best_shift) >= max_shift - step * 1.5:
            return 0.0
        if abs(best_shift) < 0.4:
            return 0.0
        if best_score - base_score < min_gain:
            return 0.0
        return float(round(best_shift, 2))
    except Exception:
        return 0.0


def shift_lrc_lines(lines, offset):
    """Return copies of synced lines with start/end times shifted by offset."""
    out = []
    for line in lines or []:
        item = dict(line)
        try:
            start = max(0.0, float(line.get("start")) + float(offset))
            end = float(line.get("end")) + float(offset)
            item["start"] = start
            item["end"] = max(start, end)
        except Exception:
            pass
        out.append(item)
    return out
