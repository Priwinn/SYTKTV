"""Overlap-aware lane layout for simultaneous (diarized) lyric lines."""


def _line_own_end(line):
    """Natural display end of a line, covering all of its timed words."""
    try:
        start = float(line.get("start") or 0.0)
    except Exception:
        start = 0.0
    try:
        end = float(line.get("end") or 0.0)
    except Exception:
        end = 0.0
    last_word_end = None
    for word in line.get("words") or []:
        if not isinstance(word, dict):
            continue
        try:
            word_end = float(word.get("end"))
        except Exception:
            continue
        if last_word_end is None or word_end > last_word_end:
            last_word_end = word_end
    if last_word_end is not None:
        if end > last_word_end + 4.0:
            end = last_word_end + 4.0
        end = max(end, last_word_end)
    return max(end, start + 0.5)


def overlap_cluster_layout(lines, footprints, y_bottom, slot_gap, eps=0.02):
    """Assign non-colliding Y lanes to overlapping lyric lines.

    Returns ``(cluster_y, own_ends)`` where ``cluster_y`` maps line index
    to a Y baseline only for lines belonging to overlap clusters of two or
    more lines. Lines outside clusters are left for the normal stacked
    prev/current/next renderer. ``own_ends`` is each line's natural end.
    """
    n = len(lines)
    own_ends = [_line_own_end(line) for line in lines]
    cluster_y = {}
    i = 0
    while i < n:
        max_end = own_ends[i]
        j = i
        while j + 1 < n:
            try:
                nxt_start = float(lines[j + 1].get("start") or 0.0)
            except Exception:
                nxt_start = 0.0
            if nxt_start < max_end - eps:
                j += 1
                if own_ends[j] > max_end:
                    max_end = own_ends[j]
            else:
                break
        if j > i:
            # Interval-colour the cluster into lanes so simultaneous lines
            # are each visible and highlighted independently.
            lanes = []  # [last_end, max_footprint_height]
            assigned = {}
            for k in range(i, j + 1):
                try:
                    start = float(lines[k].get("start") or 0.0)
                except Exception:
                    start = 0.0
                for lane_idx, lane in enumerate(lanes):
                    if lane[0] <= start + 0.005:
                        lane[0] = max(lane[0], own_ends[k])
                        lane[1] = max(lane[1], footprints[k])
                        assigned[k] = lane_idx
                        break
                else:
                    assigned[k] = len(lanes)
                    lanes.append([own_ends[k], footprints[k]])
            lane_y = []
            y = y_bottom
            for _end, height in lanes:
                lane_y.append(y)
                y -= height + slot_gap
            for k in range(i, j + 1):
                cluster_y[k] = lane_y[assigned[k]]
        i = j + 1
    return cluster_y, own_ends
