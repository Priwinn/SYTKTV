"""Shared bookkeeping for the per-track cache directories.

The YouTube preprocess cache and the Spotify capture cache both keep one
directory per track. Listing, sizes, metadata, eviction and leftover
cleanup live here; subclasses supply the differences through the hooks.
"""

from __future__ import annotations

import os
import shutil
import time

from backend.services.json_io import read_json_meta, write_json_atomic


def remove_path(path) -> bool:
    """Delete a file or directory tree. False when it could not be removed."""
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        else:
            os.remove(path)
        return True
    except Exception:
        return False


def _timestamp(value):
    """Epoch seconds from a number or an ISO 'YYYY-MM-DDTHH:MM:SS' string."""
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return time.mktime(time.strptime(str(value)[:19], "%Y-%m-%dT%H:%M:%S"))
    except Exception:
        return 0.0


class EntryCacheBase:
    """Cache-directory operations common to both track caches."""

    _META_INDENT = 1
    _LOG_TAG = "cache"

    # ---------- hooks ----------
    def _cache_root_dir(self) -> str:
        raise NotImplementedError

    def _cache_log(self, message: str) -> None:
        raise NotImplementedError

    def _limit_bytes(self) -> int:
        """Configured size cap in bytes; 0 means unlimited."""
        raise NotImplementedError

    def _is_local_entry(self, entry_id) -> bool:
        """True when this machine holds a complete entry."""
        raise NotImplementedError

    def _queue_track_id(self, track):
        """Cache id of a queued track, or None if it belongs to another cache."""
        raise NotImplementedError

    def _busy_ids(self) -> set:
        """Ids currently being worked on; never evicted."""
        return set()

    def _forget_entry(self, entry_id) -> None:
        """Drop in-memory state after an entry was removed."""

    # ---------- listing and sizes ----------
    def _entry_path(self, entry_id):
        return os.path.join(self._cache_root_dir(), entry_id)

    def _cache_entries(self):
        """Real cache entry directories (excludes staging and dot files)."""
        out = []
        try:
            names = os.listdir(self._cache_root_dir())
        except Exception:
            return out
        for name in names:
            if name.startswith(".") or ".old-" in name:
                continue
            path = self._entry_path(name)
            try:
                if os.path.isdir(path) and not os.path.islink(path):
                    out.append(name)
            except Exception:
                pass
        return out

    def _entry_size(self, entry_id) -> int:
        d = self._entry_path(entry_id)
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
        return sum(self._entry_size(e) for e in self._cache_entries())

    # ---------- metadata ----------
    def _meta_path(self, entry_id) -> str:
        return os.path.join(self._entry_path(entry_id), "meta.json")

    def _load_meta(self, entry_id) -> dict:
        return read_json_meta(self._meta_path(entry_id)) or {}

    def _update_meta(self, entry_id, **changes) -> None:
        """Merge changes into meta.json; leaves an unreadable meta untouched."""
        path = self._meta_path(entry_id)
        meta = read_json_meta(path)
        if meta is None:
            return
        meta.update(changes)
        try:
            write_json_atomic(path, meta, indent=self._META_INDENT)
        except Exception:
            pass

    def _mark_played_local(self, entry_id) -> None:
        if entry_id and self._is_local_entry(entry_id):
            self._update_meta(entry_id, last_played_at=time.time())

    # ---------- leftovers ----------
    def _cleanup_stale_tmp(self, keep=()):
        """Remove leftover staging/swap folders from interrupted runs.
        Returns (removed, failed)."""
        keep = {str(k) for k in (keep or ()) if k}
        removed = failed = 0
        try:
            names = os.listdir(self._cache_root_dir())
        except Exception:
            return 0, 0
        for name in names:
            is_tmp = name.startswith(".tmp-")
            if not (is_tmp or ".old-" in name):
                continue
            if is_tmp and any(name.startswith(f".tmp-{k}-") for k in keep):
                continue
            if remove_path(self._entry_path(name)):
                removed += 1
            else:
                failed += 1
        if removed or failed:
            self._cache_log(
                f"[{self._LOG_TAG}] cleaned {removed} leftover temp folder(s)"
                + (f" ({failed} failed)" if failed else "")
            )
        return removed, failed

    # ---------- eviction ----------
    def _upcoming_order(self):
        """entry id -> queue position for songs still coming up."""
        order = {}
        provider = getattr(self, "_queue_provider", None)
        if provider is None:
            return order
        try:
            items = list(provider() or [])
        except Exception:
            return order
        for idx, track in enumerate(items):
            entry_id = self._queue_track_id(track)
            if entry_id and entry_id not in order:
                order[entry_id] = idx
        return order

    def _protected_ids(self, protected=()):
        ids = {str(x) for x in (protected or ()) if x}
        ids.update(self._busy_ids())
        provider = getattr(self, "_protected_provider", None)
        if provider is not None:
            try:
                ids.update(str(x) for x in (provider() or ()) if x)
            except Exception:
                pass
        return ids

    def _evict_entry(self, entry_id, reason="over cache limit"):
        size = self._entry_size(entry_id)
        try:
            shutil.rmtree(self._entry_path(entry_id), ignore_errors=True)
        finally:
            self._forget_entry(entry_id)
        self._cache_log(
            f"[{self._LOG_TAG}] evicted {entry_id} ({size/1e6:.0f}MB) {reason}"
        )
        return size

    def _eviction_timestamp(self, entry_id) -> float:
        meta = self._load_meta(entry_id)
        played_at = meta.get("last_played_at")
        if played_at is None:
            return _timestamp(meta.get("processed_at") or 0)
        return _timestamp(played_at)

    def enforce_limit(self, protected=()) -> int:
        """Delete already-played/stale entries until under the size cap.

        Upcoming queued songs are kept. If the cache is already full of
        upcoming songs, they stay until played or until a more urgent
        (earlier-queued) song needs room."""
        limit = self._limit_bytes()
        if limit <= 0:
            return 0
        skipped = self._protected_ids(protected)
        upcoming = self._upcoming_order()
        entries = self._cache_entries()
        total = sum(self._entry_size(e) for e in entries)
        if total <= limit:
            return 0

        def sort_key(entry_id):
            if entry_id in upcoming:
                return (2, float(upcoming[entry_id]))
            return (0, self._eviction_timestamp(entry_id))

        evicted = 0
        for entry_id in sorted(entries, key=sort_key):
            if total <= limit:
                break
            if entry_id in skipped or entry_id in upcoming:
                continue
            total -= self._evict_entry(entry_id, "over cache limit")
            evicted += 1
        return evicted

    def _make_room_for(self, next_id) -> bool:
        """True if next_id can be cached without dropping earlier upcoming songs."""
        limit = self._limit_bytes()
        if limit <= 0:
            return True
        if self._cache_total_bytes() < limit:
            return True
        self.enforce_limit()
        entries = self._cache_entries()
        total = sum(self._entry_size(e) for e in entries)
        if total < limit:
            return True
        upcoming = self._upcoming_order()
        next_idx = upcoming.get(next_id)
        if next_idx is None:
            return False
        skipped = self._protected_ids()
        while total >= limit:
            later = [
                e for e in entries
                if e in upcoming and upcoming[e] > next_idx and e not in skipped
            ]
            if not later:
                return False
            victim = max(later, key=lambda e: upcoming[e])
            total -= self._evict_entry(
                victim, "cache full; prioritising upcoming songs"
            )
            entries = self._cache_entries()
        return total < limit
