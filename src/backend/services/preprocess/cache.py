"""Preprocess cache bookkeeping, eviction, peaks, and protected IDs."""

import os
import shutil

from backend.services.cache_base import EntryCacheBase, remove_path

from . import common


class CacheMixin(EntryCacheBase):
    """Cache management methods mixed into PreprocessManager."""

    _LOG_TAG = "preprocess"

    # ---------- cache bookkeeping ----------
    def _cache_root_dir(self):
        return self.root

    def _cache_log(self, message):
        print(message, flush=True)

    def _limit_bytes(self):
        return max(0, int(self.cache_mb or 0) * 1024 * 1024)

    def _entry_dir(self, vid):
        return self._entry_path(vid)

    def _queue_track_id(self, track):
        if getattr(track, "platform", None) != "youtube":
            return None
        return common.facade().youtube_video_id(getattr(track, "url", "") or "")

    def _busy_ids(self):
        return {str(self._processing)} if self._processing else set()

    def _forget_entry(self, vid):
        with self._mu:
            self._ready.discard(vid)
            self._failed.pop(vid, None)
            self._llm_cache.pop(vid, None)
            self._llm_meta_cache.pop(vid, None)

    def _scan_ready(self):
        try:
            for name in os.listdir(self.root):
                if self.is_ready(name):
                    self._ready.add(name)
        except Exception:
            pass

    def entry_paths(self, vid):
        d = self._entry_dir(vid)
        return {
            "dir": d,
            "video": os.path.join(d, "video.mp4"),
            "vocals": os.path.join(d, "vocals.wav"),
            "instrumental": os.path.join(d, "instrumental.wav"),
            "subs": os.path.join(d, "subs.ass"),
            "meta": os.path.join(d, "meta.json"),
        }

    def _is_local_ready(self, vid):
        """True when this machine has a complete local entry for vid."""
        if not vid:
            return False
        p = self.entry_paths(vid)
        return all(
            os.path.exists(p[k]) and os.path.getsize(p[k]) > 0
            for k in ("video", "vocals", "instrumental")
        )

    def _is_local_entry(self, vid):
        return self._is_local_ready(vid)

    def is_ready(self, vid):
        return self._is_local_ready(vid)

    def ready_ids(self):
        with self._mu:
            # cheap external-change reconciliation
            fresh = {v for v in list(self._ready) if self.is_ready(v)}
            self._ready = fresh
            return set(fresh)

    def is_processing(self, vid):
        return self._processing == vid

    def clear_entry(self, vid, protected=frozenset()):
        """Delete one cached entry (for the Next Up per-row delete).
        Returns (removed, failed)."""
        vid = str(vid or "")
        if not vid:
            return (0, 0)
        if vid in set(protected or ()) or vid == self._processing:
            return (0, 0)
        dest = self._entry_dir(vid)
        if not os.path.exists(dest):
            return (0, 0)
        if not remove_path(dest):
            return (0, 1)
        self._forget_entry(vid)
        self._wake.set()
        return (1, 0)

    def clear_cache(self, protected=frozenset()):
        """Delete all cache entries (tracks reprocess on demand).
        Skips protected vids (e.g. currently playing), the in-flight
        staging dir, and the POT server log. Returns (removed, failed)."""
        protected = set(protected or ())
        if self._processing:
            protected.add(self._processing)
        with self._mu:
            self._ready.clear()
            self._failed.clear()
            self._llm_cache.clear()
            self._llm_meta_cache.clear()
        removed, _ = self._cleanup_stale_tmp(
            keep=({self._processing} if self._processing else ())
        )
        failed = 0
        try:
            names = os.listdir(self.root)
        except Exception:
            return removed, failed
        for name in names:
            if name in protected or name == "pot_server.log" or name.startswith(".tmp-"):
                continue
            if remove_path(os.path.join(self.root, name)):
                removed += 1
            else:
                failed += 1
        self._wake.set()
        return removed, failed

    def total_size(self):
        try:
            return self._cache_total_bytes()
        except Exception:
            return 0

    def _read_meta(self, vid):
        return self._load_meta(vid)

    def mark_played(self, vid):
        if not vid or not self.is_ready(vid):
            return
        self._mark_played_local(vid)

    def track_peak(self, vid):
        """Cached peak amplitude for an entry (computed + stored if missing)."""
        if not vid:
            return None
        peak = self._read_meta(vid).get("peak_amplitude")
        if peak is None:
            p = self.entry_paths(vid)
            peak = common.facade()._peak_of_mix(p["vocals"], p["instrumental"])
            if peak is not None:
                self._update_meta(vid, peak_amplitude=peak)
        return float(peak) if peak is not None else None

    def mean_peak(self):
        """Mean peak amplitude across all ready cache entries (or None)."""
        peaks = []
        for vid in self.ready_ids():
            p = self.track_peak(vid)
            if p:
                peaks.append(p)
        return (sum(peaks) / len(peaks)) if peaks else None

    def _ensure_cache_room(self, next_vid):
        """True if next_vid can be cached without dropping earlier upcoming songs."""
        return self._make_room_for(next_vid)
