"""Preprocess cache bookkeeping, eviction, peaks, and protected IDs."""

import json
import os
import shutil
import time

from . import common


class CacheMixin:
    """Cache management methods mixed into PreprocessManager."""

    # ---------- cache bookkeeping ----------
    def _entry_dir(self, vid):
        return os.path.join(self.root, vid)

    def _cache_entries(self):
        """Real cache entry directories (excludes staging and dot files)."""
        out = []
        try:
            names = os.listdir(self.root)
        except Exception:
            return out
        for name in names:
            if name.startswith("."):
                continue
            path = os.path.join(self.root, name)
            try:
                if os.path.isdir(path) and not os.path.islink(path):
                    out.append(name)
            except Exception:
                pass
        return out

    def _cleanup_stale_tmp(self, keep=()):
        """Remove leftover staging directories from interrupted runs."""
        keep = {str(k) for k in (keep or ()) if k}
        removed = 0
        try:
            names = os.listdir(self.root)
        except Exception:
            return 0
        for name in names:
            if not name.startswith(".tmp-"):
                continue
            if any(name.startswith(f".tmp-{k}-") for k in keep):
                continue
            path = os.path.join(self.root, name)
            try:
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
                removed += 1
            except Exception:
                pass
        if removed:
            print(f"[preprocess] cleaned {removed} leftover temp folder(s)", flush=True)
        return removed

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
        removed = failed = 0
        try:
            if os.path.isdir(dest):
                shutil.rmtree(dest)
            else:
                os.remove(dest)
            removed = 1
        except Exception:
            failed = 1
        if removed:
            with self._mu:
                self._ready.discard(vid)
                self._failed.pop(vid, None)
                self._llm_cache.pop(vid, None)
                self._llm_meta_cache.pop(vid, None)
            self._wake.set()
        return removed, failed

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
        removed = self._cleanup_stale_tmp(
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
            path = os.path.join(self.root, name)
            try:
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
                removed += 1
            except Exception:
                failed += 1
        self._wake.set()
        return removed, failed

    def _entry_size(self, vid):
        d = self._entry_dir(vid)
        total = 0
        try:
            for fn in os.listdir(d):
                fp = os.path.join(d, fn)
                if os.path.isfile(fp):
                    total += os.path.getsize(fp)
        except Exception:
            pass
        return total

    def total_size(self):
        try:
            return sum(self._entry_size(n) for n in self._cache_entries())
        except Exception:
            return 0

    def _read_meta(self, vid):
        try:
            with open(self.entry_paths(vid)["meta"], encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def mark_played(self, vid):
        if not vid or not self.is_ready(vid):
            return
        meta = self._read_meta(vid)
        meta["last_played_at"] = time.time()
        try:
            with open(self.entry_paths(vid)["meta"], "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=1)
        except Exception:
            pass

    def track_peak(self, vid):
        """Cached peak amplitude for an entry (computed + stored if missing)."""
        if not vid:
            return None
        meta = self._read_meta(vid)
        peak = meta.get("peak_amplitude")
        if peak is None:
            p = self.entry_paths(vid)
            peak = common.facade()._peak_of_mix(p["vocals"], p["instrumental"])
            if peak is not None:
                meta["peak_amplitude"] = peak
                try:
                    with open(p["meta"], "w", encoding="utf-8") as f:
                        json.dump(meta, f, ensure_ascii=False, indent=1)
                except Exception:
                    pass
        return float(peak) if peak is not None else None

    def mean_peak(self):
        """Mean peak amplitude across all ready cache entries (or None)."""
        peaks = []
        for vid in self.ready_ids():
            p = self.track_peak(vid)
            if p:
                peaks.append(p)
        return (sum(peaks) / len(peaks)) if peaks else None

    def _upcoming_order(self):
        """video_id -> queue position for songs still coming up."""
        order = {}
        try:
            queue = self._queue_provider() or []
        except Exception:
            queue = []
        youtube_video_id = common.facade().youtube_video_id
        for idx, track in enumerate(queue):
            if getattr(track, "platform", None) != "youtube":
                continue
            vid = youtube_video_id(getattr(track, "url", "") or "")
            if vid and vid not in order:
                order[vid] = idx
        return order

    def _protected_ids(self, protected=()):
        ids = {str(x) for x in (protected or ()) if x}
        if self._processing:
            ids.add(str(self._processing))
        provider = getattr(self, "_protected_provider", None)
        if provider is not None:
            try:
                ids.update(str(x) for x in (provider() or ()) if x)
            except Exception:
                pass
        return ids

    def _evict_entry(self, vid, reason="over cache limit"):
        size = self._entry_size(vid)
        try:
            shutil.rmtree(self._entry_dir(vid), ignore_errors=True)
        finally:
            with self._mu:
                self._ready.discard(vid)
                self._failed.pop(vid, None)
                self._llm_cache.pop(vid, None)
                self._llm_meta_cache.pop(vid, None)
        print(f"[preprocess] evicted {vid} ({size/1e6:.0f}MB) {reason}", flush=True)
        return size

    def enforce_limit(self, protected=()):
        """Delete already-played/stale entries until under the size cap.

        Upcoming queued songs are kept. If the cache is already full of
        upcoming songs, they stay until played or until a more urgent
        (earlier-queued) song needs room."""
        limit = int(self.cache_mb or 0) * 1024 * 1024
        if limit <= 0:
            return 0
        skipped = self._protected_ids(protected)
        upcoming = self._upcoming_order()
        entries = self._cache_entries()
        total = sum(self._entry_size(v) for v in entries)
        if total <= limit:
            return 0

        def sort_key(vid):
            if vid in upcoming:
                return (2, float(upcoming[vid]), 0.0)
            meta = self._read_meta(vid)
            played_at = meta.get("last_played_at")
            try:
                ts = (
                    float(played_at)
                    if played_at is not None
                    else float(meta.get("processed_at") or 0)
                )
            except Exception:
                ts = 0.0
            return (0, ts, 0.0)

        evicted = 0
        for vid in sorted(entries, key=sort_key):
            if total <= limit:
                break
            if vid in skipped or vid in upcoming:
                continue
            total -= self._evict_entry(vid, "over cache limit")
            evicted += 1
        return evicted

    def _ensure_cache_room(self, next_vid):
        """True if next_vid can be cached without dropping earlier upcoming songs."""
        limit = int(self.cache_mb or 0) * 1024 * 1024
        if limit <= 0:
            return True
        entries = self._cache_entries()
        total = sum(self._entry_size(v) for v in entries)
        if total < limit:
            return True
        self.enforce_limit()
        entries = self._cache_entries()
        total = sum(self._entry_size(v) for v in entries)
        if total < limit:
            return True
        upcoming = self._upcoming_order()
        next_idx = upcoming.get(next_vid)
        if next_idx is None:
            return False
        skipped = self._protected_ids()
        while total >= limit:
            later = [
                v for v in entries
                if v in upcoming and upcoming[v] > next_idx and v not in skipped
            ]
            if not later:
                return False
            victim = max(later, key=lambda v: upcoming[v])
            total -= self._evict_entry(
                victim, "cache full; prioritising upcoming songs"
            )
            entries = self._cache_entries()
        return total < limit
