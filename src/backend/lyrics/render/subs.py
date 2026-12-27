"""Per-entry subtitle selection and playback ASS file generation."""
import json
import os

from backend.lyrics.asr_text import _zh_to_simplified
from backend.lyrics.render.ass import _ass_dialogue_line, _lines_to_ass_events, _write_ass
from backend.lyrics.render.lines import _banner_events, split_cjk_lrc_lines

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


def _maybe_calibrate_entry_lrc(entry_dir, meta, source="auto"):
    """One-time playback fallback for older cache entries: if synced LRC
    lines have not been calibrated against the vocals stem yet, detect and
    persist a constant timing offset."""
    try:
        if source not in ("auto", "lrc") or not isinstance(meta, dict):
            return
        if meta.get("lrclib_word_sync") or meta.get("lrc_auto_offset") is not None:
            return
        if source == "auto":
            if os.path.isfile(os.path.join(entry_dir, "lines_asr.json")):
                return
            cc = _load_entry_lines(entry_dir, "lines_cc.json")
            if isinstance(cc, dict) and cc.get("manual"):
                return
        lrc_path = os.path.join(entry_dir, "lines_lrc.json")
        vocals_path = os.path.join(entry_dir, "vocals.wav")
        if not (os.path.isfile(lrc_path) and os.path.isfile(vocals_path)):
            return
        data = _load_entry_lines(entry_dir, "lines_lrc.json")
        if not isinstance(data, list) or not data:
            return
        if any(isinstance(item, dict) and item.get("words") for item in data):
            return
        from backend.lyrics.lrc_sync import estimate_lrc_offset, shift_lrc_lines

        offset = estimate_lrc_offset(data, vocals_path)
        meta["lrc_auto_offset"] = round(float(offset), 2)
        if offset:
            data = shift_lrc_lines(data, offset)
            with open(lrc_path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False)
            _write_ass(
                _lines_to_ass_events(data, 1),
                os.path.join(entry_dir, "subs_lrc.ass"),
            )
        try:
            meta_path = os.path.join(entry_dir, "meta.json")
            tmp = meta_path + ".tmp-lrc"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(meta, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, meta_path)
        except Exception:
            pass
    except Exception:
        pass


def _simplified_lines(lines):
    """Lines with Traditional Chinese converted. Words are converted together:
    some characters (著) depend on their neighbours."""
    out = []
    for line in lines:
        line = dict(line, text=_zh_to_simplified(line.get("text")))
        words = line.get("words")
        if words:
            joined = "".join(str(w.get("text") or "") for w in words)
            converted = _zh_to_simplified(joined)
            if len(converted) == len(joined):
                pos, new = 0, []
                for w in words:
                    end = pos + len(str(w.get("text") or ""))
                    new.append(dict(w, text=converted[pos:end]))
                    pos = end
                line["words"] = new
            else:
                line["words"] = [
                    dict(w, text=_zh_to_simplified(w.get("text"))) for w in words
                ]
        out.append(line)
    return out


def _render_entry_play_subs(
    entry_dir, meta, source="auto", display_lines=1, romanize="off",
    scale=1.0, play_w=1280, script_family=None,
    banner_playing=None, banner_next=None, duration=None, simplify=False,
):
    """Generate subs_play.ass for an entry directory from structured lines;
    falls back to static subtitle files via _pick_entry_subs. When banner
    text is supplied, a top-edge single-line banner is included."""
    _maybe_calibrate_entry_lrc(entry_dir, meta, source)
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
            if simplify and script_family == "zh":
                lines = _simplified_lines(lines)
            if filename == "lines_lrc.json" and script_family == "zh":
                lines = split_cjk_lrc_lines(lines, "zh", max_chars=8)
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
