"""Chinese per-character karaoke timing helpers for ruby lyrics."""

from backend.lyrics.diarization import line_speaker, word_speaker
from backend.lyrics.render.lines import _escape_ass_text, _karaoke_current_text
from backend.lyrics.render.speakers import speaker_karaoke_override, speaker_theme

def _zh_char_timing(line):
    """Per-character (start, end) schedule for expanded Chinese ruby text.

    Word-timed lines use the same cumulative word-slot rule as karaoke text
    (including inter-word gaps in the following word's slot); plain lines
    distribute the line duration equally across visible characters.
    """
    text = str(line.get("text") or "")
    start = float(line.get("start") or 0.0)
    end = float(line.get("end") or (start + 0.5))
    if end < start:
        end = start
    times = {}
    speakers = {}
    default_speaker = line_speaker(line)
    words = line.get("words") or []
    if words:
        try:
            first_start = float(words[0].get("start"))
        except Exception:
            first_start = start
        prev_end = first_start
        cursor = 0
        for w in words:
            wt = str(w.get("text") or "")
            idx = text.find(wt, cursor)
            if idx < 0:
                idx = text.find(wt.strip(), cursor)
            if idx < 0:
                continue
            cursor = idx + len(wt)
            try:
                w_end = float(w.get("end"))
            except Exception:
                continue
            slot_start = prev_end
            slot_end = max(slot_start + 0.01, w_end)
            prev_end = w_end
            chars = [(idx + k, ch) for k, ch in enumerate(wt) if not ch.isspace()]
            if not chars:
                continue
            sp = word_speaker(w) or default_speaker
            n = len(chars)
            for j, (ci, _ch) in enumerate(chars):
                a = slot_start + (slot_end - slot_start) * j / n
                b = slot_start + (slot_end - slot_start) * (j + 1) / n
                times[ci] = (a, b)
                speakers[ci] = sp
    else:
        idxs = [i for i, ch in enumerate(text) if not ch.isspace()]
        if not idxs:
            return {}, {}
        le = max(end, start + 0.01)
        n = len(idxs)
        for j, ci in enumerate(idxs):
            a = start + (le - start) * j / n
            b = start + (le - start) * (j + 1) / n
            times[ci] = (a, b)
            speakers[ci] = default_speaker
    # Any visible character not covered by word slots gets a proportional
    # fallback over the line so main text and pinyin stay on one timeline.
    missing = [i for i, ch in enumerate(text) if not ch.isspace() and i not in times]
    if missing:
        le = max(end, start + 0.01)
        for ci in missing:
            a = start + (le - start) * ci / max(1, len(text))
            b = start + (le - start) * (ci + 1) / max(1, len(text))
            times[ci] = (a, b)
            speakers[ci] = default_speaker
    return times, speakers


def _zh_karaoke_text(line, times, speakers, speaker_themes, line_start):
    """Build current-line Chinese karaoke text using the same per-character
    timing as the pinyin ruby events, with zero-duration inter-character
    spaces so spaces do not steal fill time from characters."""
    text = str(line.get("text") or "")
    default_speaker = line_speaker(line)

    def _tag(dur_cs, speaker):
        style = ""
        if speaker_themes:
            style = speaker_karaoke_override(
                speaker_theme(speaker_themes, speaker)
            )
        return "{\\kf%d%s}" % (dur_cs, style)

    def _cs(t):
        return int(round((float(t) - line_start) * 100))

    idxs = [i for i, ch in enumerate(text) if not ch.isspace()]
    if not idxs:
        return _karaoke_current_text(line, speaker_themes)
    first_st = times.get(idxs[0], (line_start, line_start))[0]
    lead = max(0, _cs(first_st))
    lead_cs = lead if lead > 1 else 0
    parts = []
    if lead_cs:
        sp = speakers.get(idxs[0], default_speaker)
        parts.append(_tag(lead_cs, sp) + " ")
    cursor_cs = lead_cs
    for i, ch in enumerate(text):
        if ch.isspace():
            parts.append("{\\kf0}" + _escape_ass_text(ch))
            continue
        st, en = times.get(i, (line_start, line_start))
        end_cs = max(cursor_cs + 1, _cs(en))
        dur_cs = max(1, end_cs - cursor_cs)
        sp = speakers.get(i, default_speaker)
        parts.append(_tag(dur_cs, sp) + _escape_ass_text(ch))
        cursor_cs += dur_cs
    return "".join(parts)
