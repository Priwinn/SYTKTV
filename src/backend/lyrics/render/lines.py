"""Lyrics line parsing (LRC/VTT/CC), word grouping, karaoke text and banner events."""
import math
import re

from backend.lyrics.diarization import (
    line_speaker,
    uniform_speaker,
    word_speaker,
)
from backend.lyrics.render.fonts import (
    _char_script,
    _font_spec,
    _line_font_key,
    _text_width,
)
from backend.lyrics.render.speakers import (
    speaker_karaoke_override,
    speaker_theme,
)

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
            cur_text = "".join(str(x.get("text") or "") for x in cur)
            has_han = any("\u3400" <= c <= "\u9fff" or "\uf900" <= c <= "\ufaff" for c in cur_text)
            has_kana = any("\u3040" <= c <= "\u30ff" or "\uff66" <= c <= "\uff9d" for c in cur_text)
            has_hangul = any("\uac00" <= c <= "\ud7a3" for c in cur_text)
            over_limit = (len(cur_text) > 8) if (has_han and not has_kana and not has_hangul) else (chars > 48)
            speaker_changed = word_speaker(w) != word_speaker(cur[-1])
            if gap > 0.7 or dur > 6.5 or over_limit or speaker_changed:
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
            if nxt > end:
                end = min(end + 0.5, nxt)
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
            "start": start,
            "end": max(end, start + 0.5),
            "text": _join_cjk_words(line, _fam)[0],
            "words": words_out,
        }
        line_sp = uniform_speaker(words_out)
        if line_sp:
            entry["speaker"] = line_sp
        out.append(entry)
    return out

def split_cjk_lrc_lines(lines, family="zh", max_chars=8):
    """Split overlong synced LRC lines for no-space CJK scripts (currently
    Chinese) into <= max_chars chunks, distributing each line's duration by
    chunk length. Lines with no overlong text are returned unchanged."""
    if family != "zh":
        return lines
    out = []
    for line in lines or []:
        if not isinstance(line, dict):
            continue
        text = str(line.get("text") or "").strip()
        if not text or line.get("words"):
            out.append(line)
            continue
        tokens = text.split()
        chunks = []
        for token in tokens:
            if len(token) <= max_chars:
                chunks.append(token)
                continue
            n = int(math.ceil(len(token) / float(max_chars)))
            base = len(token) // n
            rem = len(token) % n
            pos = 0
            for i in range(n):
                size = base + (1 if i < rem else 0)
                part = token[pos:pos + size]
                if part:
                    chunks.append(part)
                pos += size
        if not chunks or all(len(c) <= max_chars for c in chunks) and len(chunks) == 1:
            out.append(line)
            continue
        try:
            start = float(line.get("start") or 0.0)
            end = float(line.get("end") or (start + 1.0))
        except Exception:
            out.append(line)
            continue
        if end <= start:
            end = start + 0.5
        total = float(sum(max(1, len(c)) for c in chunks)) or 1.0
        cur = start
        for ci, chunk in enumerate(chunks):
            if ci == len(chunks) - 1:
                cend = end
            else:
                cend = cur + (end - start) * max(1, len(chunk)) / total
            item = dict(line)
            item["text"] = chunk
            item["start"] = round(cur, 3)
            item["end"] = round(max(cend, cur + 0.05), 3)
            item["words"] = None
            out.append(item)
            cur = cend
    return out


def _karaoke_current_text(line, speaker_themes=None):
    """Full-size karaoke text for the current-line segment.

    When ``speaker_themes`` is supplied, each word receives its speaker's
    ASS primary/secondary/border colour overrides (so mixed-speaker lines
    are colored word by word).
    """
    words = line.get("words") or []
    start = float(line["start"])
    end = float(line["end"])
    default_speaker = line_speaker(line)

    def _tag(dur_cs, speaker):
        style = ""
        if speaker_themes:
            style = speaker_karaoke_override(
                speaker_theme(speaker_themes, speaker)
            )
        return "{\\kf%d%s}" % (dur_cs, style)

    if words:
        first_start = float(words[0]["start"])
        parts = []
        if first_start - start > 0.01:
            first_speaker = word_speaker(words[0]) or default_speaker
            parts.append(
                _tag(max(1, int(round((first_start - start) * 100))), first_speaker)
                + " "
            )
        prev_end = first_start
        for wi, w in enumerate(words):
            dur_cs = max(1, int(round((float(w["end"]) - prev_end) * 100)))
            if wi > 0:
                sep = w.get("sep")
                if sep is None:
                    prev_t = words[wi - 1]["text"]
                    cur_t = w["text"]
                    # Ruby-expanded CJK words carry the inserted inter-character
                    # spacing at the start of the following word. Do not add a
                    # second separator on top of it, or karaoke/current lines
                    # render wider than preview/retained lines and ruby text.
                    if (
                        (prev_t and prev_t[-1].isspace())
                        or (cur_t and cur_t[0].isspace())
                    ):
                        sep = ""
                    else:
                        sep = "" if (prev_t and cur_t and _is_nospace_char(prev_t[-1]) and _is_nospace_char(cur_t[0])) else " "
                parts.append(sep)
            speaker = word_speaker(w) or default_speaker
            parts.append(_tag(dur_cs, speaker) + _escape_ass_text(w["text"]))
            prev_end = float(w["end"])
        return "".join(parts)
    return _tag(
        max(1, int(round((end - start) * 100))), default_speaker
    ) + _escape_ass_text(line["text"])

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
