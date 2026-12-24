"""LRC, enhanced LRC and LRCLIB lyricsfile parsing.

Mirrors extension/lyrics_parse.js; the shared cases in
tests/fixtures/lyrics_parity keep the two in step.
"""
import json
import re

_LRC_RE = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
_LRC_LEAD_RE = re.compile(r"(?:\[\d+:\d+(?:\.\d+)?\]\s*)+")
_WORD_TAG_RE = re.compile(r"<(\d+):(\d+(?:\.\d+)?)>")

# No-space scripts only (han + kana). Hangul deliberately excluded:
# Korean text keeps its word spaces and must never be de-spaced.
_CJK_RANGE = "[\u3400-\u9fff\u3040-\u30ff\uf900-\ufaff]"


def _despace_cjk_text(text):
    return re.sub(r"(?<=" + _CJK_RANGE + r") (?=" + _CJK_RANGE + r")", "", text or "")


def _seconds(minutes, seconds):
    return int(minutes) * 60 + float(seconds)


def _lrc_rows(text):
    """[(time, first_time_of_source_line, rest)] sorted by time.

    A compressed line ("[00:10.00][00:40.00]chorus") yields one row per
    timestamp. Non-timestamp tags ([ti:], [ar:], [offset:]) are skipped;
    [offset:] is not applied (the extension does not apply it either).
    """
    rows = []
    for raw in (text or "").splitlines():
        line = raw.strip().lstrip("\ufeff")
        lead = _LRC_LEAD_RE.match(line)
        if not lead:
            continue
        times = [_seconds(*g) for g in _LRC_RE.findall(lead.group(0))]
        rest = line[lead.end():].strip()
        rows.extend((t, times[0], rest) for t in times)
    rows.sort(key=lambda r: r[0])
    return rows


def _is_blank(rest):
    return not _WORD_TAG_RE.sub("", rest).strip()


def _lrc_to_events(lrc_text, duration):
    """Plain synced LRC -> [(start, end, text)]. A blank timed line ends
    the line before it (instrumental breaks)."""
    events, blanks = [], []
    for start, _first, rest in _lrc_rows(lrc_text):
        if _is_blank(rest):
            blanks.append(start)
        else:
            events.append((start, rest))
    out = []
    for i, (start, text) in enumerate(events):
        nxt = events[i + 1][0] if i + 1 < len(events) else None
        marker = next(
            (b for b in blanks if b > start and (nxt is None or b < nxt)), None
        )
        if marker is not None:
            end = marker
        elif nxt is not None:
            end = nxt
        elif duration and duration > start:
            end = min(duration, start + 6.0)
        else:
            end = start + 6.0
        if end > start:
            out.append((start, end, text))
    return out


def _lrc_enhanced_lines(text):
    """Enhanced LRC with inline word tags (<mm:ss.xx>word) -> structured
    lines with word timings (extension parseEnhancedLrc port).
    Returns None when no word tags are present."""
    lines = []
    saw_words = False
    for t, first, rest in _lrc_rows(text):
        shift = t - first  # repeated (compressed) lines move their words too
        tags = list(_WORD_TAG_RE.finditer(rest))
        words = []
        for idx, tm in enumerate(tags):
            saw_words = True
            nxt_tag = tags[idx + 1] if idx + 1 < len(tags) else None
            wtext = rest[tm.end():nxt_tag.start() if nxt_tag else len(rest)].strip()
            if wtext:
                words.append({
                    "text": wtext,
                    "start": _seconds(*tm.groups()) + shift,
                    "end": _seconds(*nxt_tag.groups()) + shift if nxt_tag else None,
                })
        if _is_blank(rest):
            if lines and lines[-1]["end"] is None and t > lines[-1]["start"]:
                lines[-1]["end"] = t
            continue
        lines.append({"start": t, "end": None, "text": rest, "words": words or None})
    if not saw_words:
        return None
    for i, line in enumerate(lines):
        nxt = line["end"]
        if nxt is None and i + 1 < len(lines):
            nxt = lines[i + 1]["start"]
        words = line["words"]
        if words:
            if words[-1]["end"] is None:
                words[-1]["end"] = nxt if nxt is not None else words[-1]["start"] + 1.0
            line["end"] = nxt if nxt is not None else words[-1]["end"]
            line["text"] = _despace_cjk_text(" ".join(w["text"] for w in words))
        else:
            line["end"] = nxt if nxt is not None else line["start"] + 6.0
    return lines


def _unquote(value):
    v = value.strip()
    if len(v) >= 2 and v.startswith("'") and v.endswith("'"):
        return v[1:-1].replace("''", "'")
    if len(v) >= 2 and v.startswith('"') and v.endswith('"'):
        try:
            return json.loads(v)
        except ValueError:
            return v[1:-1]
    return v


def _parse_lyricsfile(text):
    """LRCLIB lyricsfile (YAML, fixed schema) -> structured lines, or None
    when unusable (extension parseLyricsFile port)."""
    if not text or "lines:" not in text:
        return None
    parsed = []
    cur = None
    in_words = False
    for raw in text.splitlines():
        m = re.match(r"- text:\s?(.*)$", raw)
        if m:
            cur = {"start": 0.0, "end": None, "text": _unquote(m.group(1)), "words": []}
            parsed.append(cur)
            in_words = False
            continue
        if cur is None:
            continue
        m = re.match(r"  - text:\s?(.*)$", raw)
        if m:
            in_words = True
            cur["words"].append({"text": _unquote(m.group(1)), "start": 0.0, "end": None})
        elif re.match(r"  words:\s*$", raw):
            in_words = True
        elif not in_words and (m := re.match(r"  (start|end)_ms:\s*(\d+)", raw)):
            cur[m.group(1)] = int(m.group(2)) / 1000.0
        elif in_words and (m := re.match(r"    start_ms:\s*(\d+)", raw)):
            if cur["words"]:
                cur["words"][-1]["start"] = int(m.group(1)) / 1000.0

    lines = []
    for line in parsed:
        line["words"] = [
            {**w, "text": str(w["text"]).strip()}
            for w in line["words"] if str(w["text"]).strip()
        ]
        line["text"] = str(line["text"]).strip()
        if line["text"] or line["words"]:
            lines.append(line)
        elif lines and lines[-1]["end"] is None and line["start"] > lines[-1]["start"]:
            lines[-1]["end"] = line["start"]
    for i, line in enumerate(lines):
        nxt = line["end"]
        if nxt is None and i + 1 < len(lines):
            nxt = lines[i + 1]["start"]
        words = line["words"]
        for j, word in enumerate(words):
            if word["end"] is None:
                if j + 1 < len(words):
                    word["end"] = words[j + 1]["start"]
                else:
                    word["end"] = nxt if nxt is not None else word["start"] + 1.0
        if line["end"] is None:
            if nxt is not None:
                line["end"] = nxt
            else:
                line["end"] = words[-1]["end"] if words else line["start"] + 6.0
        line["words"] = words or None
    return lines or None
