"""Pure queue/latest/progress snapshot formatting helpers for the Qt UI."""

from __future__ import annotations

from typing import Optional

from backend.services.media_ids import spotify_track_id, youtube_video_id
from ui.qt.theme import CYAN, GREEN, _s
from ui.window_utils import _latest_queue_tracks


def _queue_col_layout(row_w: float, show_adder: bool):
    delete_reserve = float(_s(30))
    avail = max(float(_s(80)), row_w - delete_reserve)
    if show_adder:
        idx_w = max(float(_s(34)), avail * 0.04)
        title_w = max(float(_s(100)), avail * 0.46)
        artist_w = max(float(_s(80)), avail * 0.30)
        adder_w = max(float(_s(50)), avail - idx_w - title_w - artist_w)
        return [
            ("idx", 0.0, idx_w),
            ("title", idx_w, title_w),
            ("artist", idx_w + title_w, artist_w),
            ("adder", idx_w + title_w + artist_w, adder_w),
        ]
    idx_w = max(float(_s(34)), avail * 0.04)
    title_w = max(float(_s(120)), avail * 0.54)
    artist_w = max(float(_s(90)), avail - idx_w - title_w)
    return [
        ("idx", 0.0, idx_w),
        ("title", idx_w, title_w),
        ("artist", idx_w + title_w, artist_w),
    ]


def _row_cat(track, ready_ids, spotify_ready_ids):
    if getattr(track, "platform", None) == "spotify":
        sid = spotify_track_id(
            getattr(track, "uri", None) or getattr(track, "url", "") or ""
        )
        return "sp_pre" if sid and sid in spotify_ready_ids else "sp_raw"
    vid = youtube_video_id(getattr(track, "url", "") or "")
    return "yt_pre" if vid and vid in ready_ids else "yt_raw"


def _display(player, track):
    try:
        fn = getattr(player, "display_title_artist", None)
        if callable(fn):
            dt, da = fn(track)
            return (
                dt or getattr(track, "title", "") or "",
                da or getattr(track, "artist", "") or "",
            )
    except Exception:
        pass
    return (
        getattr(track, "title", "") or "",
        getattr(track, "artist", "") or "",
    )


def build_update_payload(player, queue_snapshot: list):
    """Compute dedupe signature and display payload for a queue snapshot."""
    try:
        _ready = player.preprocess_ready_ids()
    except Exception:
        _ready = set()
    try:
        _sp_ready = player.spotify_capture_ready_ids()
    except Exception:
        _sp_ready = set()

    displays = [_display(player, t) for t in queue_snapshot]
    cats = [_row_cat(t, _ready, _sp_ready) for t in queue_snapshot]
    latest_tracks = _latest_queue_tracks(queue_snapshot, 3)
    latest_displays = [_display(player, t) for t in latest_tracks]
    latest_cats = [_row_cat(t, _ready, _sp_ready) for t in latest_tracks]
    show_adder = bool(getattr(player, "_show_adder_nextup", False))
    sig = (
        tuple((getattr(t, "url", "") or getattr(t, "title", "")) for t in queue_snapshot),
        tuple(displays),
        tuple(cats),
        tuple(
            (
                getattr(t, "url", "") or getattr(t, "title", ""),
                latest_displays[i] if i < len(latest_displays) else ("", ""),
                latest_cats[i] if i < len(latest_cats) else "",
            )
            for i, t in enumerate(latest_tracks)
        ),
        show_adder,
    )
    payload = (
        list(queue_snapshot), displays, cats, show_adder,
        latest_tracks, latest_displays, latest_cats,
    )
    return sig, payload


def build_queue_rows(snapshot, displays, cats, show_adder: bool):
    rows = []
    for i, t in enumerate(snapshot):
        title, artist = displays[i] if i < len(displays) else ("", "")
        ab = getattr(t, "added_by_name", None) or getattr(t, "added_by_id", None)
        ab_txt = ""
        if show_adder and ab:
            ab_txt = str(ab)[:18]
        cat = cats[i] if i < len(cats) else "yt_raw"
        rows.append({
            "idx": i + 1,
            "track": t,
            "title": title,
            "artist": artist,
            "adder": ab_txt,
            "cat": cat,
            "cached": cat in ("yt_pre", "sp_pre"),
        })
    return rows


def build_latest_rows(snapshot, latest_tracks, latest_displays, latest_cats,
                      show_adder: bool):
    queue_pos_by_id = {
        id(t): pos for pos, t in enumerate(snapshot, start=1)
    }
    latest_rows = []
    for i, t in enumerate(latest_tracks):
        title, artist = (
            latest_displays[i] if i < len(latest_displays) else ("", "")
        )
        ab = getattr(t, "added_by_name", None) or getattr(t, "added_by_id", None)
        ab_txt = ""
        if show_adder and ab:
            ab_txt = str(ab)[:18]
        cat = latest_cats[i] if i < len(latest_cats) else "yt_raw"
        latest_rows.append({
            "idx": queue_pos_by_id.get(id(t), i + 1),
            "track": t,
            "title": title,
            "artist": artist,
            "adder": ab_txt,
            "cat": cat,
            "cached": cat in ("yt_pre", "sp_pre"),
        })
    return latest_rows


def top_ticker_text(snapshot, displays) -> str:
    if snapshot:
        first_title, first_artist = displays[0] if displays else ("", "")
        parts = [p for p in (first_title, first_artist) if p]
        return " — ".join(parts) if parts else "(none)"
    return "(none)"


def now_playing_text(info) -> str:
    if info:
        parts = [
            p for p in (
                info.get("title") or "",
                info.get("artist") or "",
            ) if p
        ]
        return " — ".join(parts) if parts else "(nothing)"
    return "(nothing)"


def progress_mapping(snapshot, prog, sp_prog):
    mapping = {}
    if prog:
        vid, stage, frac = prog
        for i, t in enumerate(snapshot):
            if youtube_video_id(getattr(t, "url", "") or "") == vid:
                mapping[i] = (str(stage), frac, CYAN)
                break
    if sp_prog:
        sid, stage, frac = sp_prog
        for i, t in enumerate(snapshot):
            if getattr(t, "platform", None) != "spotify":
                continue
            tsid = spotify_track_id(
                getattr(t, "uri", None) or getattr(t, "url", "") or ""
            )
            if tsid and tsid == sid:
                mapping[i] = (str(stage), frac, GREEN)
                break
    return mapping
