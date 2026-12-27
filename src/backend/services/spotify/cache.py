"""Spotify capture cache storage, eviction and cleanup."""

from __future__ import annotations

import json
import os
import shutil

from backend.services.cache_base import EntryCacheBase, remove_path
from backend.services.lyrics_render import _render_entry_play_subs
from backend.services.media_ids import spotify_track_id
from backend.services.spotify.compat import legacy_symbol
from backend.services.spotify.constants import (
    LENGTH_TOLERANCE_FRACTION,
    LENGTH_TOLERANCE_SEC,
)


def capture_length_problem(seconds, duration):
    """"too short" / "too long" when a capture of this many seconds cannot be
    a faithful copy of a track of this duration; None when it is acceptable
    or either value is unknown."""
    try:
        seconds, duration = float(seconds), float(duration)
    except (TypeError, ValueError):
        return None
    if not (seconds > 0 and duration > 0):
        return None
    tolerance = max(LENGTH_TOLERANCE_SEC, LENGTH_TOLERANCE_FRACTION * duration)
    if seconds < duration - tolerance:
        return "too short"
    if seconds > duration + tolerance:
        return "too long"
    return None


class CacheMixin(EntryCacheBase):
    """Cache paths, metadata, size limits, eviction and entry lifecycle."""

    _META_INDENT = 2
    _LOG_TAG = "spotify-capture"

    # ---------- hooks ----------
    def _cache_root_dir(self):
        return self.cache_root

    def _cache_log(self, message):
        self.log(message)

    def _queue_track_id(self, track):
        if getattr(track, "platform", None) != "spotify":
            return None
        return spotify_track_id(
            getattr(track, "uri", None) or getattr(track, "url", "") or ""
        )

    def _busy_ids(self):
        ids = set()
        with self._lock:
            if self._active and self._active.get("track_id"):
                ids.add(str(self._active["track_id"]))
            if self._bg_active and self._bg_active.get("track_id"):
                ids.add(str(self._bg_active["track_id"]))
            ids.update(str(x) for x in self._pending_tracks if x)
            ids.update(str(x) for x in self._bg_partials.keys() if x)
        return ids

    def _forget_entry(self, track_id):
        with self._lock:
            self._bg_failed.pop(track_id, None)

    # ---------- startup ----------
    def _scan_cache_at_startup(self):
        """Remove captures cached before incomplete ones were rejected, and
        the raw recordings that older versions kept beside the stems."""
        for track_id in self._cache_entries():
            if self._is_local_cached(track_id):
                raw = self.cache_entry_paths(track_id)["raw"]
                if os.path.isfile(raw):
                    remove_path(raw)
            meta = self._load_meta(track_id)
            if meta.get("source") != "spotify_cable_capture":
                continue
            seconds, duration = meta.get("trimmed_seconds"), meta.get("duration")
            problem = capture_length_problem(seconds, duration)
            if not problem:
                continue
            removed = remove_path(self._entry_path(track_id))
            self.log(
                f"[spotify-capture] cached '{meta.get('title') or track_id}' is "
                f"{problem} ({float(seconds):.1f}s of {float(duration):.1f}s); "
                + ("removed" if removed else "could not remove it")
            )

    # ---------- cache paths ----------
    def cache_dir(self, track_id: str) -> str:
        return self._entry_path(track_id)

    def cache_entry_paths(self, track_id: str) -> dict:
        d = self.cache_dir(track_id)
        return {
            "dir": d,
            "raw": os.path.join(d, "raw.wav"),
            "vocals": os.path.join(d, "vocals.wav"),
            "instrumental": os.path.join(d, "instrumental.wav"),
            "video": os.path.join(d, "video.mp4"),
            "meta": os.path.join(d, "meta.json"),
        }

    def _is_local_cached(self, track_id: str) -> bool:
        if not track_id:
            return False
        p = self.cache_entry_paths(track_id)
        return all(
            os.path.exists(p[k]) and os.path.getsize(p[k]) > 0
            for k in ("vocals", "instrumental", "meta")
        )

    def _is_local_entry(self, track_id):
        return self._is_local_cached(track_id)

    def is_cached(self, track_id: str) -> bool:
        return self._is_local_cached(track_id)

    def ready_ids(self) -> set[str]:
        """Track ids with complete local stems (for the UI legend/rows)."""
        return {name for name in self._cache_entries() if self._is_local_cached(name)}

    @staticmethod
    def _script_family(meta: dict):
        family = meta.get("script_family")
        if not family:
            base = (meta.get("song_language") or "").lower().split("-")[0]
            family = base if base in ("ja", "ko", "zh") else None
        return family

    def is_chinese(self, track_id: str) -> bool:
        return self._script_family(self._cache_meta(track_id)) == "zh"

    def render_play_subs(self, track_id: str, source="auto", display_lines=1,
                         romanize="off", scale=1.0, simplify=False,
                         banner_playing=None, banner_next=None, duration=None):
        """Render subs_play.ass for a cached Spotify entry using the same
        structured-line/ASS renderer as preprocessed YouTube playback.
        Optional banner_playing/banner_next render the top info line."""
        if not track_id:
            return None
        entry = self.cache_dir(track_id)
        if not os.path.isdir(entry):
            return None
        try:
            with open(os.path.join(entry, "meta.json"), encoding="utf-8") as f:
                meta = json.load(f)
        except Exception:
            meta = {}
        script_family = self._script_family(meta)
        render = legacy_symbol("_render_entry_play_subs", _render_entry_play_subs)
        return render(
            entry,
            meta,
            source=source,
            display_lines=display_lines,
            romanize=romanize,
            scale=scale,
            play_w=1280,
            script_family=script_family,
            simplify=simplify,
            banner_playing=banner_playing,
            banner_next=banner_next,
            duration=duration,
        )

    def _cache_meta(self, track_id: str) -> dict:
        return self._load_meta(track_id)

    def mark_played(self, track_id: str) -> None:
        self._mark_played_local(str(track_id or ""))

    def _limit_bytes(self) -> int:
        provider = getattr(self, "_cache_limit_provider", None)
        if provider is None:
            return 0
        try:
            return max(0, int(provider() or 0))
        except Exception:
            return 0

    def _ensure_space_for_upcoming(self, next_sid: str) -> bool:
        return self._make_room_for(next_sid)

    def _within_cache_limit(self) -> bool:
        limit = self._limit_bytes()
        return limit <= 0 or self._cache_total_bytes() < limit

    def _discard_partial(self, sid: str, remove_dir: bool = True) -> None:
        with self._lock:
            p = self._bg_partials.pop(sid, None)
        if remove_dir and p:
            try:
                shutil.rmtree(p.get("tmpdir", ""), ignore_errors=True)
            except Exception:
                pass

    def _cleanup_all_partials(self) -> None:
        with self._lock:
            partials = list(self._bg_partials.values())
            self._bg_partials.clear()
        for p in partials:
            try:
                shutil.rmtree(p.get("tmpdir", ""), ignore_errors=True)
            except Exception:
                pass

    def clear_entry(self, track_id: str) -> tuple[int, int]:
        """Remove one cached Spotify capture entry (Next Up row delete).
        Skips the currently active / background-capturing track."""
        sid = str(track_id or "")
        if not sid:
            return (0, 0)
        with self._lock:
            active_id = self._active.get("track_id") if self._active else None
            bg_id = self._bg_active.get("track_id") if self._bg_active else None
            if sid == str(active_id or "") or sid == str(bg_id or ""):
                return (0, 0)
            partial = self._bg_partials.pop(sid, None)
        removed = failed = 0
        path = self.cache_dir(sid)
        if os.path.isdir(path):
            if remove_path(path):
                removed += 1
            else:
                failed += 1
        if partial and partial.get("tmpdir"):
            try:
                if os.path.isdir(partial["tmpdir"]):
                    shutil.rmtree(partial["tmpdir"], ignore_errors=True)
            except Exception:
                pass
        with self._lock:
            self._bg_failed.pop(sid, None)
            self._bg_length_rejects.pop(sid, None)
        return removed, failed

    def clear_cache(self) -> tuple[int, int]:
        """Remove cached Spotify stem entries and partial captures.
        Returns (removed, failed)."""
        self._cleanup_all_partials()
        removed = 0
        failed = 0
        with self._lock:
            active_id = self._active.get("track_id") if self._active else None
            bg_id = self._bg_active.get("track_id") if self._bg_active else None
        # Also covers pending jobs and whatever is playing right now.
        keep_ids = self._protected_ids()
        tmp_removed, tmp_failed = self._cleanup_stale_tmp(keep_ids)
        removed += tmp_removed
        failed += tmp_failed
        try:
            names = os.listdir(self.cache_root)
        except Exception:
            return (removed, failed)
        for name in names:
            if name.startswith("."):
                continue
            if name in keep_ids or name in (active_id, bg_id):
                continue
            path = os.path.join(self.cache_root, name)
            if not os.path.isdir(path):
                continue
            try:
                shutil.rmtree(path)
                removed += 1
            except Exception:
                failed += 1
        return (removed, failed)
