"""Client-side mirror of a remote track cache: listing, prefetch, download
and played-event sync, shared by the YouTube and Spotify caches.

The remote machine hosts the canonical cache and centralizes eviction via
the played endpoint. This machine keeps a local mirror used for playback
and reports played events back to the remote.
"""

from __future__ import annotations

import os
import shutil
import threading
import time


class RemoteMirrorMixin:
    """Remote cache client behaviour, mixed in before an EntryCacheBase."""

    _KIND = "preprocess"  # API kind
    _LABEL = ""  # inserted into log messages
    _REQUIRED_FILES: tuple = ()
    _SKIPPED_FILES: tuple = ()  # listed by the remote but not downloaded
    _THREAD_NAME = "remote-cache-sync"
    # Consecutive listings an entry must be absent from before the local
    # copy is deleted.
    _MISSING_CONFIRMATIONS = 3

    # ---------- hooks ----------
    def _remote_log(self, message: str) -> None:
        try:
            self._cache_log(message)
        except Exception:
            pass

    def _remote_entry_usable(self, entry) -> bool:
        """False for a listed entry this client must not download or play."""
        return True

    def _notify_entry(self, entry_id) -> None:
        """Tell the UI that an entry changed."""

    def _set_download_progress(self, entry_id, frac) -> None:
        """Report download progress (0..1)."""

    def _clear_download_progress(self, entry_id) -> None:
        self._clear_progress(entry_id)

    def _seed_remote_display_meta(self, entry_id, meta) -> None:
        """Use remote metadata before the large files have arrived."""

    def _after_download(self, entry_id) -> None:
        """Update in-memory state after an entry was mirrored."""

    # ---------- configuration ----------
    def _init_mirror(self):
        self.remote_url = os.getenv("SYTKTV_REMOTE_CACHE_URL", "").strip()
        self.remote_token = os.getenv("SYTKTV_REMOTE_CACHE_TOKEN", "").strip()
        self._remote = None
        self._remote_entries = {}
        self._remote_missing = {}  # id -> listings it has been absent from
        self._remote_lock = threading.RLock()
        self._remote_full_logged = set()  # ids already reported as not fitting
        self._remote_inflight = {}
        self._remote_sync_stop = threading.Event()
        self._remote_sync_thread = None
        if not self.remote_url:
            return
        self.configure_remote_cache(
            self.remote_url, self.remote_token, timeout=self._env_timeout()
        )

    @staticmethod
    def _env_timeout():
        try:
            return float(os.getenv("SYTKTV_REMOTE_CACHE_TIMEOUT", "30") or 30)
        except Exception:
            return 30.0

    def configure_remote_cache(self, url, token="", timeout=None):
        """Reconfigure the remote cache client at runtime (None/empty URL
        disables it). Keeps existing local cache files intact."""
        self._stop_remote_sync()
        with self._remote_lock:
            self._remote_entries = {}
            self._remote_missing = {}
            self._remote = None
        self.remote_url = str(url or "").strip()
        self.remote_token = str(token or "").strip()
        if not self.remote_url:
            return
        try:
            from backend.services.remote_cache import RemoteCacheClient

            if timeout is None:
                timeout = self._env_timeout()
            self._remote = RemoteCacheClient(
                self.remote_url, token=self.remote_token, timeout=timeout
            )
            self.refresh_remote_entries(
                timeout=min(3.0, timeout), announce=False, notify=False
            )
            self._remote_log(
                f"[remote-cache] configured {self._LABEL}cache {self.remote_url} "
                f"({len(self._remote_entries)} remote entries)"
            )
            self._start_remote_sync()
        except Exception as exc:
            self._remote_log(
                f"[remote-cache] {self._LABEL}unavailable at {self.remote_url}: {exc}"
            )

    # ---------- listing ----------
    def _remote_has(self, entry_id):
        if getattr(self, "_remote", None) is None or not entry_id:
            return False
        with self._remote_lock:
            return str(entry_id) in self._remote_entries

    def _remove_mirrored(self, entry_id) -> None:
        """Delete the local copy of an entry the remote no longer has."""
        path = self._entry_path(entry_id)
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        self._forget_entry(entry_id)

    def refresh_remote_entries(self, timeout=5.0, announce=True, notify=True):
        client = self._remote
        if client is None:
            return False
        try:
            entries = client.list_entries(timeout=timeout, kind=self._KIND)
        except Exception as exc:
            if announce:
                self._remote_log(
                    f"[remote-cache] {self._LABEL}manifest refresh failed: {exc}"
                )
            return False
        with self._remote_lock:
            if client is not self._remote:
                return False  # reconfigured while the request was in flight
            old = set(self._remote_entries.keys())
            usable = {
                entry_id: entry for entry_id, entry in entries.items()
                if self._remote_entry_usable(entry)
            }
            new = set(usable)
            self._remote_entries = usable
            # Ignored entries are still listed, so they do not count as
            # missing and a local copy of them is left alone.
            for entry_id in old - set(entries):
                self._remote_missing.setdefault(entry_id, 0)
            for entry_id in entries:
                self._remote_missing.pop(entry_id, None)
            removed = set()
            # An empty listing is never grounds for deleting local copies.
            if entries:
                for entry_id in self._remote_missing:
                    self._remote_missing[entry_id] += 1
                    if self._remote_missing[entry_id] >= self._MISSING_CONFIRMATIONS:
                        removed.add(entry_id)
        added = new - old
        if removed:
            try:
                protected = set(self._protected_ids(()))
            except Exception:
                protected = set()
            removed -= protected  # retried on a later listing
        if removed:
            for entry_id in sorted(removed):
                self._remove_mirrored(entry_id)
                with self._remote_lock:
                    self._remote_missing.pop(entry_id, None)
                if notify:
                    self._notify_entry(entry_id)
            if announce:
                self._remote_log(
                    f"[remote-cache] {self._LABEL}evicted remotely: "
                    f"{', '.join(sorted(removed))}"
                )
        if added and announce and notify:
            for entry_id in sorted(added):
                self._notify_entry(entry_id)
        return True

    # ---------- sync thread ----------
    def _start_remote_sync(self):
        if self._remote is None:
            return
        if self._remote_sync_thread and self._remote_sync_thread.is_alive():
            return
        # Each thread owns its stop event: a loop that outlives the join
        # below (mid-download) must not be revived by the next start.
        stop = threading.Event()
        self._remote_sync_stop = stop
        self._remote_sync_thread = threading.Thread(
            target=self._remote_sync_loop,
            args=(stop,),
            daemon=True,
            name=self._THREAD_NAME,
        )
        self._remote_sync_thread.start()

    def _stop_remote_sync(self):
        self._remote_sync_stop.set()
        t = self._remote_sync_thread
        if t is not None and t.is_alive():
            t.join(timeout=2.0)
        self._remote_sync_thread = None

    def _remote_sync_loop(self, stop):
        while not stop.is_set():
            try:
                self.refresh_remote_entries(timeout=5.0)
            except Exception as exc:
                self._remote_log(f"[remote-cache] {self._LABEL}sync error: {exc}")
            try:
                provider = getattr(self, "_queue_provider", None)
                queue = list(provider() or []) if provider else []
            except Exception:
                queue = []
            for track in queue:
                if stop.is_set():
                    return
                entry_id = self._queue_track_id(track)
                if not entry_id or not self._remote_has(entry_id):
                    continue
                if self._is_local_entry(entry_id):
                    self._remote_full_logged.discard(entry_id)
                    continue
                if not self._remote_has_room(entry_id):
                    if entry_id not in self._remote_full_logged:
                        self._remote_full_logged.add(entry_id)
                        self._remote_log(
                            f"[remote-cache] not prefetching {self._LABEL}{entry_id}: "
                            "local mirror cache full"
                        )
                    break
                self._remote_full_logged.discard(entry_id)
                try:
                    self.ensure_local(entry_id)
                except Exception as exc:
                    self._remote_log(
                        f"[remote-cache] {self._LABEL}prefetch failed for "
                        f"{entry_id}: {exc}"
                    )
                    break
            stop.wait(5.0)

    # ---------- download ----------
    def _remote_file_size(self, entry):
        try:
            return sum(
                int(f.get("size") or 0)
                for f in (entry.get("files") or [])
                if f.get("name") not in self._SKIPPED_FILES
            )
        except Exception:
            return 0

    def _remote_has_room(self, entry_id):
        limit = self._limit_bytes()
        if limit <= 0:
            return True
        with self._remote_lock:
            entry = self._remote_entries.get(str(entry_id)) or {}
        need = self._remote_file_size(entry)
        if self._cache_total_bytes() + need <= limit:
            return True
        try:
            self.enforce_limit()
        except Exception:
            pass
        return self._cache_total_bytes() + need <= limit

    def ensure_local(self, entry_id, timeout=600.0):
        """Ensure the cache entry exists locally (downloading from the remote
        if needed). Returns True when local playback files are ready."""
        if not entry_id:
            return False
        entry_id = str(entry_id)
        if self._is_local_entry(entry_id):
            return True
        if self._remote is None:
            return False
        if not self._remote_has(entry_id):
            self.refresh_remote_entries(timeout=3.0, announce=False, notify=False)
            if not self._remote_has(entry_id):
                return False
        with self._remote_lock:
            event = self._remote_inflight.get(entry_id)
            if event is None:
                event = threading.Event()
                self._remote_inflight[entry_id] = event
                owner = True
            else:
                owner = False
        if not owner:
            event.wait(timeout=timeout)
            return self._is_local_entry(entry_id)
        try:
            self._remote_fetch_entry(entry_id)
            return self._is_local_entry(entry_id)
        finally:
            with self._remote_lock:
                self._remote_inflight.pop(entry_id, None)
            event.set()
            try:
                self._clear_download_progress(entry_id)
            except Exception:
                pass
            self._notify_entry(entry_id)

    def _remote_fetch_entry(self, entry_id):
        t0 = time.monotonic()
        client = self._remote
        if client is None:
            return
        label = self._LABEL
        manifest = client.get_entry(entry_id, timeout=60.0, kind=self._KIND)
        files = manifest.get("files") if isinstance(manifest, dict) else None
        if not isinstance(files, list):
            raise RuntimeError(f"remote {label}entry {entry_id} has no file list")
        files = [
            item for item in files
            if not (isinstance(item, dict) and item.get("name") in self._SKIPPED_FILES)
        ]
        tmp = os.path.join(
            self._cache_root_dir(),
            f".tmp-remote-{entry_id}-{os.getpid()}-{threading.get_ident()}",
        )
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp, exist_ok=True)
        total_plan = sum(
            int(item.get("size") or 0)
            for item in files
            if isinstance(item, dict)
        )
        downloaded = 0
        try:
            self._set_download_progress(entry_id, 0.0)
            self._seed_remote_display_meta(entry_id, manifest.get("meta"))
            self._remote_log(
                f"[remote-cache] downloading {label}{entry_id} ({len(files)} files)"
            )
            for item in files:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "")
                if not name or os.path.basename(name) != name or name in (".", ".."):
                    continue
                if "/" in name or "\\" in name or name.startswith("."):
                    continue
                dest_path = os.path.join(tmp, name)
                base_bytes = downloaded

                def _progress(read_bytes, _total=None, _base=base_bytes):
                    if total_plan <= 0:
                        return
                    frac = (_base + int(read_bytes or 0)) / float(total_plan)
                    self._set_download_progress(entry_id, frac)

                result = client.download_file(
                    entry_id,
                    name,
                    dest_path,
                    expected_size=item.get("size"),
                    expected_sha256=item.get("sha256"),
                    kind=self._KIND,
                    progress_cb=_progress,
                )
                downloaded += int(result.get("size") or 0)
                if total_plan > 0:
                    self._set_download_progress(entry_id, downloaded / float(total_plan))
            for req in self._REQUIRED_FILES:
                p = os.path.join(tmp, req)
                if not (os.path.isfile(p) and os.path.getsize(p) > 0):
                    raise RuntimeError(f"remote {label}entry {entry_id} missing {req}")
            if not self._remote_has(entry_id):
                # Entry was deleted (from this client or the remote) while
                # the download was in flight; do not resurrect it locally.
                return
            dest = self._entry_path(entry_id)
            if os.path.isdir(dest):
                shutil.rmtree(dest, ignore_errors=True)
            elif os.path.exists(dest):
                os.remove(dest)
            os.replace(tmp, dest)
            self._after_download(entry_id)
            self._remote_log(
                f"[remote-cache] cached {label}{entry_id} locally "
                f"({downloaded / 1e6:.1f} MB in {time.monotonic() - t0:.1f}s)"
            )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # ---------- played events ----------
    def mark_played(self, entry_id):
        """Record play locally, report it to the remote so the remote can
        centrally evict, and remove any locally mirrored evicted entries."""
        entry_id = str(entry_id or "")
        if not entry_id:
            return
        try:
            self._mark_played_local(entry_id)
        except Exception:
            pass
        if self._remote is None:
            return
        try:
            resp = self._remote.mark_played(entry_id, timeout=15.0, kind=self._KIND)
        except Exception as exc:
            self._remote_log(
                f"[remote-cache] {self._LABEL}played report failed for {entry_id}: {exc}"
            )
            return
        evicted = resp.get("evicted") if isinstance(resp, dict) else None
        if not isinstance(evicted, list):
            evicted = []
        protected = self._protected_ids() if evicted else ()
        for ev in evicted:
            ev = str(ev)
            if ev in protected:
                continue  # about to play; later listings remove it
            with self._remote_lock:
                self._remote_entries.pop(ev, None)
                self._remote_missing.pop(ev, None)
            self._remove_mirrored(ev)
            self._notify_entry(ev)
            self._remote_log(f"[remote-cache] {self._LABEL}evicted remotely: {ev}")
        if evicted:
            self._after_evictions()

    def _after_evictions(self) -> None:
        """Called once after the remote reported evictions."""
