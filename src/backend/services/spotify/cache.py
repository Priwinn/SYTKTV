"""Spotify capture cache storage, eviction and cleanup."""

from __future__ import annotations

import json
import os
import shutil
import time

from backend.services.lyrics_render import _render_entry_play_subs
from backend.services.media_ids import spotify_track_id
from backend.services.spotify.compat import legacy_symbol


class CacheMixin:
    """Cache paths, metadata, size limits, eviction and entry lifecycle."""

    # ---------- cache paths ----------
    def cache_dir(self, track_id: str) -> str:
        return os.path.join(self.cache_root, track_id)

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
            for k in ("raw", "vocals", "instrumental", "meta")
        )

    def is_cached(self, track_id: str) -> bool:
        return self._is_local_cached(track_id)

    def ready_ids(self) -> set[str]:
        """Track ids with complete cached stems (for the UI legend/rows)."""
        ready: set[str] = set()
        try:
            names = os.listdir(self.cache_root)
        except Exception:
            return ready
        for name in names:
            if name.startswith("."):
                continue
            try:
                if os.path.isdir(os.path.join(self.cache_root, name)) and self.is_cached(name):
                    ready.add(name)
            except Exception:
                continue
        return ready

    def render_play_subs(self, track_id: str, source="auto", display_lines=1,
                         romanize="off", scale=1.0,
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
        script_family = meta.get("script_family")
        if not script_family:
            base = (meta.get("song_language") or "").lower().split("-")[0]
            if base in ("ja", "ko", "zh"):
                script_family = base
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
            banner_playing=banner_playing,
            banner_next=banner_next,
            duration=duration,
        )

    def _cleanup_stale_tmp(self, keep_ids=()):
        """Remove leftover staging/swap folders from interrupted runs."""
        keep_ids = {str(x) for x in (keep_ids or ()) if x}
        removed = failed = 0
        try:
            names = os.listdir(self.cache_root)
        except Exception:
            return 0, 0
        for name in names:
            is_tmp = name.startswith(".tmp-")
            is_old = ".old-" in name
            if not (is_tmp or is_old):
                continue
            if is_tmp and any(name.startswith(f".tmp-{k}-") for k in keep_ids):
                continue
            path = os.path.join(self.cache_root, name)
            try:
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
                removed += 1
            except Exception:
                failed += 1
        if removed or failed:
            self.log(
                f"[spotify-capture] cleaned {removed} leftover temp folder(s)"
                + (f" ({failed} failed)" if failed else "")
            )
        return removed, failed

    def _cache_entries(self):
        out = []
        try:
            names = os.listdir(self.cache_root)
        except Exception:
            return out
        for name in names:
            if name.startswith(".") or ".old-" in name:
                continue
            path = os.path.join(self.cache_root, name)
            try:
                if os.path.isdir(path) and not os.path.islink(path):
                    out.append(name)
            except Exception:
                pass
        return out

    def _cache_entry_size(self, track_id: str) -> int:
        d = self.cache_dir(track_id)
        total = 0
        try:
            for fn in os.listdir(d):
                fp = os.path.join(d, fn)
                if os.path.isfile(fp):
                    total += os.path.getsize(fp)
        except Exception:
            pass
        return total

    def _cache_total_bytes(self) -> int:
        return sum(self._cache_entry_size(sid) for sid in self._cache_entries())

    def _cache_meta(self, track_id: str) -> dict:
        try:
            with open(self.cache_entry_paths(track_id)["meta"], encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _upcoming_order(self):
        order = {}
        provider = getattr(self, "_queue_provider", None)
        if provider is None:
            return order
        try:
            items = list(provider() or [])
        except Exception:
            return order
        for idx, track in enumerate(items):
            if getattr(track, "platform", None) != "spotify":
                continue
            sid = spotify_track_id(
                getattr(track, "uri", None) or getattr(track, "url", "") or ""
            )
            if sid and sid not in order:
                order[sid] = idx
        return order

    def _protected_ids(self, protected=()):
        ids = {str(x) for x in (protected or ()) if x}
        with self._lock:
            if self._active and self._active.get("track_id"):
                ids.add(str(self._active["track_id"]))
            if self._bg_active and self._bg_active.get("track_id"):
                ids.add(str(self._bg_active["track_id"]))
            ids.update(str(x) for x in self._pending_tracks if x)
            ids.update(str(x) for x in self._bg_partials.keys() if x)
        provider = getattr(self, "_protected_provider", None)
        if provider is not None:
            try:
                ids.update(str(x) for x in (provider() or ()) if x)
            except Exception:
                pass
        return ids

    def _evict_entry(self, track_id: str, reason: str = "over cache limit"):
        size = self._cache_entry_size(track_id)
        try:
            shutil.rmtree(self.cache_dir(track_id), ignore_errors=True)
        finally:
            with self._lock:
                self._bg_failed.pop(track_id, None)
        self.log(
            f"[spotify-capture] evicted {track_id} ({size/1e6:.0f}MB) {reason}"
        )
        return size

    def mark_played(self, track_id: str) -> None:
        sid = str(track_id or "")
        if not sid or not self.is_cached(sid):
            return
        meta_path = self.cache_entry_paths(sid)["meta"]
        try:
            with open(meta_path, encoding="utf-8") as f:
                meta = json.load(f)
            meta["last_played_at"] = time.time()
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump(meta, f, indent=2, ensure_ascii=False)
        except Exception:
            pass

    def _limit_bytes(self) -> int:
        provider = getattr(self, "_cache_limit_provider", None)
        if provider is None:
            return 0
        try:
            return max(0, int(provider() or 0))
        except Exception:
            return 0

    def enforce_limit(self, protected=()) -> int:
        """Delete already-played/stale entries until under the size cap.

        Upcoming queued songs are kept; if the cache is full of upcoming
        songs, they stay until played or until an earlier upcoming song
        needs room."""
        limit = self._limit_bytes()
        if limit <= 0:
            return 0
        skipped = self._protected_ids(protected)
        upcoming = self._upcoming_order()
        entries = self._cache_entries()
        total = sum(self._cache_entry_size(s) for s in entries)
        if total <= limit:
            return 0

        def sort_key(sid):
            if sid in upcoming:
                return (2, float(upcoming[sid]), 0.0)
            meta = self._cache_meta(sid)
            played_at = meta.get("last_played_at")
            ts = 0.0
            if isinstance(played_at, (int, float)):
                ts = float(played_at)
            else:
                processed = meta.get("processed_at")
                if isinstance(processed, (int, float)):
                    ts = float(processed)
                elif isinstance(processed, str):
                    try:
                        ts = time.mktime(time.strptime(processed[:19], "%Y-%m-%dT%H:%M:%S"))
                    except Exception:
                        ts = 0.0
            return (0, ts, 0.0)

        evicted = 0
        for sid in sorted(entries, key=sort_key):
            if total <= limit:
                break
            if sid in skipped or sid in upcoming:
                continue
            total -= self._evict_entry(sid, "over cache limit")
            evicted += 1
        return evicted

    def _ensure_space_for_upcoming(self, next_sid: str) -> bool:
        limit = self._limit_bytes()
        if limit <= 0:
            return True
        entries = self._cache_entries()
        total = sum(self._cache_entry_size(s) for s in entries)
        if total < limit:
            return True
        self.enforce_limit()
        entries = self._cache_entries()
        total = sum(self._cache_entry_size(s) for s in entries)
        if total < limit:
            return True
        upcoming = self._upcoming_order()
        next_idx = upcoming.get(next_sid)
        if next_idx is None:
            return False
        skipped = self._protected_ids()
        while total >= limit:
            later = [
                s for s in entries
                if s in upcoming and upcoming[s] > next_idx and s not in skipped
            ]
            if not later:
                return False
            victim = max(later, key=lambda s: upcoming[s])
            total -= self._evict_entry(
                victim, "cache full; prioritising upcoming songs"
            )
            entries = self._cache_entries()
        return total < limit

    def _within_cache_limit(self) -> bool:
        if self._cache_limit_provider is None:
            return True
        try:
            limit = int(self._cache_limit_provider() or 0)
        except Exception:
            limit = 0
        if limit <= 0:
            return True
        return self._cache_total_bytes() < limit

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
            try:
                shutil.rmtree(path)
                removed += 1
            except Exception:
                failed += 1
        if partial and partial.get("tmpdir"):
            try:
                if os.path.isdir(partial["tmpdir"]):
                    shutil.rmtree(partial["tmpdir"], ignore_errors=True)
            except Exception:
                pass
        with self._lock:
            self._bg_failed.pop(sid, None)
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
            keep_ids = set(self._pending_tracks)
            keep_ids.update(self._bg_partials.keys())
        if active_id:
            keep_ids.add(str(active_id))
        if bg_id:
            keep_ids.add(str(bg_id))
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
            if active_id and name == active_id:
                continue
            if bg_id and name == bg_id:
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
