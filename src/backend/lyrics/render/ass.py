"""ASS subtitle event generation, dialogue formatting and file writing."""
import math

from backend.lyrics.diarization import line_speaker
from backend.lyrics.render.fonts import _font_spec, _line_font_key, _text_width
from backend.lyrics.render.lines import (
    _despace_cjk_text,
    _escape_ass_text,
    _join_cjk_words,
    _karaoke_current_text,
)
from backend.lyrics.render.overlap import overlap_cluster_layout
from backend.lyrics.render.ruby import (
    _RUBY_FS,
    _RUBY_FS_ZH,
    _expand_line_for_ruby,
    _romanized_line,
)
from backend.lyrics.render.zh_timing import _zh_char_timing, _zh_karaoke_text
from backend.lyrics.render.speakers import (
    SIDE_LINE_ALPHA,
    build_speaker_themes,
    preview_style_override,
    retained_style_override,
    speaker_at_time,
    speaker_border_override,
    speaker_karaoke_override,
    speaker_theme,
)

_ASS_BASE_MARGIN_V = 80
_LATIN_SIZE_OFFSET = -4  # pt vs CJK at same scale (Latin-script lines a bit smaller)
_ASS_PLAY_Y = 720

def _ass_time(sec):
    # Round once so 1.996s carries to 2.00 instead of printing "1.100".
    total_cs = int(round(max(0.0, float(sec)) * 100))
    s, cs = divmod(total_cs, 100)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"

def _contains_cjk(text):
    for ch in text or "":
        o = ord(ch)
        if (0x3040 <= o <= 0x30FF or 0xAC00 <= o <= 0xD7A3
                or 0x3400 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF
                or 0x20000 <= o <= 0x2A6DF):
            return True
    return False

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
    Speaker-labelled lines/words use per-speaker palette overrides for the
    base font, karaoke highlight and outline/border. Lines that overlap in
    time (simultaneous speakers) are placed in separate lanes and keep their
    own karaoke highlighting active concurrently.
    Events: (start, end, text, karaoke, margin_v).
    """
    events = []
    n = len(lines)
    play_x = int(play_w) // 2
    avail_w = max(200, int(play_w) - 80)
    fs_main = max(10, int(round(52 * scale)))
    ruby_fs = max(10, int(round((_RUBY_FS_ZH if script_family == "zh" else _RUBY_FS) * scale)))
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
    zh_schedules = None
    if (
        romanize == "above"
        and script_family == "zh"
        and ruby_per_line
    ):
        zh_schedules = [_zh_char_timing(line) for line in lines]

    speaker_themes = build_speaker_themes(lines)

    def _theme_for_speaker(label):
        return speaker_theme(speaker_themes, label)

    def _theme_for_line(line_obj):
        return _theme_for_speaker(line_speaker(line_obj))

    def _static_style(line_obj, kind, font_size, font_name):
        theme = _theme_for_line(line_obj)
        border = speaker_border_override(theme, font_size, font_name)
        style = (preview_style_override if kind == "preview"
                 else retained_style_override)
        return style(theme) + border + SIDE_LINE_ALPHA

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
    cluster_y, own_ends = overlap_cluster_layout(lines, footprints, y_bottom, slot_gap)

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
                char_times = (
                    zh_schedules[i][0]
                    if zh_schedules and zh_schedules[i]
                    else None
                )
                for si, j in enumerate(char_positions):
                    cx = int(round(play_x - total_w / 2 + pw + x_starts[j] + widths[j] / 2))
                    abs_i = cs + j
                    if char_times and abs_i in char_times:
                        sts, ste = char_times[abs_i]
                    else:
                        sts = ts + (te - ts) * si / ns
                        ste = ts + (te - ts) * (si + 1) / ns
                    subs.append((cx, syllables[si], sts, ste))
            else:
                gw = _text_width(seg_text, lfs, script=fk)
                cx = int(round(play_x - total_w / 2 + pw + gw / 2))
                subs.append((cx, reading, ts, te))
            for cx, sub_reading, sts, ste in subs:
                lead = 0
                dur = 1
                if kind == "current":
                    lead = max(0, int(round((sts - seg_start) * 100)))
                    end_cs = max(1, int(round((ste - seg_start) * 100)))
                    if lead <= 1:
                        lead = 0
                    dur = max(1, end_cs - lead)
                if moving:
                    tag = "\\move(%d,%d,%d,%d,0,%d)" % (cx, y_from - dy, cx, y_to - dy, shift_ms)
                else:
                    tag = "\\pos(%d,%d)" % (cx, y_from - dy)
                esc = _escape_ass_text(sub_reading)
                span_speaker = speaker_at_time(
                    lines[i], (sts + ste) / 2.0, line_speaker(lines[i])
                )
                theme = _theme_for_speaker(span_speaker)
                if kind == "current":
                    body_txt = ("{\\kf%d} " % lead if lead > 1 else "") + "{\\kf%d}%s" % (dur, esc)
                    style = speaker_karaoke_override(theme)
                    txt = "{%s\\fn%s\\fs%d%s\\alpha&H26&}%s" % (
                        tag, fam, ruby_fs, style, body_txt)
                elif kind == "retained":
                    txt = "{%s\\fn%s\\fs%d%s%s}%s" % (
                        tag, fam, ruby_fs, retained_style_override(theme),
                        SIDE_LINE_ALPHA, esc)
                else:  # preview
                    txt = "{%s\\fn%s\\fs%d%s%s}%s" % (
                        tag, fam, ruby_fs, preview_style_override(theme),
                        SIDE_LINE_ALPHA, esc)
                out.append((seg_start, seg_end, txt, True, 0))
        return out

    for i, line in enumerate(lines):
        start = float(line["start"])
        end = float(line["end"])
        body = _escape_ass_text(line["text"])
        fname = _font_spec(_line_font_key(line["text"], script_family))[0]
        if romanize == "only" and script_family == "zh":
            fname = "Yu Gothic"  # romanized display text in the previous sans
        line_theme = _theme_for_line(line)
        line_style = (speaker_karaoke_override(line_theme)
                      + speaker_border_override(line_theme, line_fs[i], fname))
        # Preview segment: static in the bottom (next) slot during the
        # previous line (mode >= 2). Absolute \pos, no margins — wrapped
        # lines anchor-grow cleanly from the slot baseline.
        if mode >= 2 and i > 0 and (i - 1) not in cluster_y:
            ps = float(lines[i - 1]["start"])
            if ps < start - 0.05:
                text = "{\\pos(%d,%d)\\fn%s\\fs%d%s}%s" % (
                    play_x, y_bottom, fname, line_fs[i],
                    _static_style(line, "preview", line_fs[i], fname), body)
                events.append((ps, start, text, True, 0))
                events.extend(_ruby_events(i, ps, start, y_bottom, y_bottom, False, "preview"))
        # Overlapping lines (simultaneous speakers) get their own lane and
        # keep full karaoke highlighting for their natural duration instead
        # of being cut off at the next line's start.
        if i in cluster_y:
            seg_end = own_ends[i]
            if zh_schedules and zh_schedules[i] and ruby_per_line[i]:
                _zt, _zs = zh_schedules[i]
                cur_text = _zh_karaoke_text(
                    line, _zt, _zs, speaker_themes, start
                )
            else:
                cur_text = _karaoke_current_text(line, speaker_themes)
            tag = "\\pos(%d,%d)\\fn%s\\fs%d%s" % (
                play_x, cluster_y[i], fname, line_fs[i], line_style)
            events.append((start, seg_end, "{%s}%s" % (tag, cur_text), True, 0))
            events.extend(_ruby_events(
                i, start, seg_end, cluster_y[i], cluster_y[i], False, "current"
            ))
            continue
        # Current segment: held through the gap until the next line
        # starts (capped +4s past the line end, mirroring the
        # extension's display-window blanking); scrolls up from the
        # bottom slot over the first 350ms (mode >= 2, not first line).
        seg_end = float(lines[i + 1]["start"]) if i + 1 < n else end
        seg_end = min(seg_end, end + 4.0)
        seg_end = max(seg_end, end, start + 0.5)
        if zh_schedules and zh_schedules[i] and ruby_per_line[i]:
            _zt, _zs = zh_schedules[i]
            cur_text = _zh_karaoke_text(
                line, _zt, _zs, speaker_themes, start
            )
        else:
            cur_text = _karaoke_current_text(line, speaker_themes)
        if mode >= 2 and i > 0:
            move = "\\move(%d,%d,%d,%d,0,%d)" % (
                play_x, y_bottom, play_x, mid_y[i], shift_ms)
            cur_text = "{%s\\fn%s\\fs%d%s}%s" % (
                move, fname, line_fs[i], line_style, cur_text)
        else:
            cur_text = "{\\pos(%d,%d)\\fn%s\\fs%d%s}%s" % (
                play_x, mid_y[i], fname, line_fs[i], line_style, cur_text)
        events.append((start, seg_end, cur_text, True, 0))
        if mode >= 2 and i > 0:
            events.extend(_ruby_events(i, start, seg_end, y_bottom, mid_y[i], True, "current"))
        else:
            events.extend(_ruby_events(i, start, seg_end, mid_y[i], mid_y[i], False, "current"))
        # Retained segment: from the next line's start, scrolls from the
        # current slot to the top slot over 350ms, then sits faded until
        # the following line starts (mode >= 3).
        if mode >= 3 and i + 1 < n and (i + 1) not in cluster_y:
            rs = float(lines[i + 1]["start"])
            re_ = float(lines[i + 2]["start"]) if i + 2 < n else float(lines[i + 1]["end"])
            if re_ > rs + 0.05:
                move = "\\move(%d,%d,%d,%d,0,%d)" % (
                    play_x, mid_y[i], play_x, top_y[i], shift_ms)
                text = "{%s\\fn%s\\fs%d%s}%s" % (
                    move, fname, line_fs[i],
                    _static_style(line, "retained", line_fs[i], fname), body)
                events.append((rs, re_, text, True, 0))
                events.extend(_ruby_events(i, rs, re_, mid_y[i], top_y[i], True, "retained"))
    events.sort(key=lambda e: e[0])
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
