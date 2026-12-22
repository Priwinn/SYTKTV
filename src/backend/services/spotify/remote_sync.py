"""Client-side remote Spotify cache mirror, prefetch and played-event sync."""

from __future__ import annotations

import os
import shutil
import threading
import time

from backend.services.media_ids import spotify_track_id


class SpotifyRemoteCacheMixin:
    """Optional remote cache integration mixed into SpotifyCaptureManager.

    The remote machine hosts the canonical Spotify cache and centralizes
    eviction via the played endpoint. This machine keeps a local mirror used
    for cached playback and reports played events back to the remote.
    """

    def _init_spotify_remote_cache(self):
        self.remote_url = os.getenv("SYTKTV_REMOTE_CACHE_URL", "").strip()
        self.remote_token = os.getenv("SYTKTV_REMOTE_CACHE_TOKEN", "").strip()
        self._remote = None
        self._remote_entries = {}
        self._remote_lock = threading.RLock()
        self._remote_inflight = {}
        self._remote_sync_stop = threading.Event()
        self._remote_sync_thread = None
        self._remote_manifest_ts = 0.0
        if not self.remote_url:
            return
        try:
            timeout = float(os.getenv("SYTKTV_REMOTE_CACHE_TIMEOUT", "30") or 30)
        except Exception:
            timeout = 30.0
        self.configure_remote_cache(self.remote_url, self.remote_token, timeout=timeout)

    def configure_remote_cache(self, url, token="", timeout=None):
        """Reconfigure the Spotify remote cache client (None/empty URL
        disables it). Local cached files are left intact."""
        self._stop_remote_sync()
        with self._remote_lock:
            self._remote_entries = {}
            self._remote = None
        self.remote_url = str(url or "").strip()
        self.remote_token = str(token or "").strip()
        self._remote_manifest_ts = 0.0
        if not self.remote_url:
            return
        try:
            from backend.services.remote_cache import RemoteCacheClient

            if timeout is None:
                try:
                    timeout = float(os.getenv("SYTKTV_REMOTE_CACHE_TIMEOUT", "30") or 30)
                except Exception:
                    timeout = 30.0
            self._remote = RemoteCacheClient(
                self.remote_url, token=self.remote_token, timeout=timeout
            )
            self.refresh_remote_entries(
                timeout=min(3.0, timeout), announce=False
            )
            try:
                self.log(
                    f"[remote-cache] configured spotify cache {self.remote_url} "
                    f"({len(self._remote_entries)} remote entries)"
                )
            except Exception:
                pass
            self._start_remote_sync()
        except Exception as exc:
            try:
                self.log(f"[remote-cache] spotify unavailable at {self.remote_url}: {exc}")
            except Exception:
                pass

    def _remote_has(self, sid):
        if getattr(self, "_remote", None) is None or not sid:
            return False
        with self._remote_lock:
            return str(sid) in self._remote_entries

    def is_cached(self, track_id: str) -> bool:
        if self._is_local_cached(track_id):
            return True
        return self._remote_has(track_id)

    def ready_ids(self) -> set[str]:
        """Locally cached entries only. Remote-only entries remain playable
        via is_cached() but rows only show cached once downloaded locally."""
        return super().ready_ids()

    def _remote_file_size(self, entry):
        try:
            return sum(int(f.get("size") or 0) for f in (entry.get("files") or []))
        except Exception:
            return 0

    def _remote_has_room(self, sid):
        limit = self._limit_bytes()
        if limit <= 0:
            return True
        with self._remote_lock:
            entry = self._remote_entries.get(str(sid)) or {}
        need = self._remote_file_size(entry)
        local = self._cache_total_bytes()
        if local + need <= limit:
            return True
        try:
            self.enforce_limit()
        except Exception:
            pass
        return self._cache_total_bytes() + need <= limit

    def refresh_remote_entries(self, timeout=5.0, announce=True):
        if self._remote is None:
            return False
        try:
            entries = self._remote.list_entries(timeout=timeout, kind="spotify")
        except Exception as exc:
            if announce:
                try:
                    self.log(f"[remote-cache] spotify manifest refresh failed: {exc}")
                except Exception:
                    pass
            return False
        with self._remote_lock:
            old = set(self._remote_entries.keys())
            new = set(entries.keys())
            self._remote_entries = dict(entries)
            self._remote_manifest_ts = time.time()
        removed = old - new
        if removed:
            protected = set()
            try:
                protected = set(self._protected_ids(()))
            except Exception:
                protected = set()
            for sid in sorted(removed):
                if sid in protected:
                    continue
                if os.path.isdir(self.cache_dir(sid)):
                    shutil.rmtree(self.cache_dir(sid), ignore_errors=True)
                if announce:
                    try:
                        self.log(f"[remote-cache] spotify evicted remotely: {sid}")
                    except Exception:
                        pass
        return True

    def _start_remote_sync(self):
        if self._remote is None:
            return
        if self._remote_sync_thread and self._remote_sync_thread.is_alive():
            return
        self._remote_sync_stop.clear()
        self._remote_sync_thread = threading.Thread(
            target=self._remote_sync_loop,
            daemon=True,
            name="spotify-remote-cache-sync",
        )
        self._remote_sync_thread.start()

    def _stop_remote_sync(self):
        self._remote_sync_stop.set()
        t = self._remote_sync_thread
        if t is not None and t.is_alive():
            t.join(timeout=2.0)
        self._remote_sync_thread = None

    def _remote_sync_loop(self):
        while not self._remote_sync_stop.is_set():
            try:
                self.refresh_remote_entries(timeout=5.0)
            except Exception as exc:
                try:
                    self.log(f"[remote-cache] spotify sync error: {exc}")
                except Exception:
                    pass
            try:
                queue = list(self._queue_provider() or []) if self._queue_provider else []
            except Exception:
                queue = []
            for track in queue:
                if self._remote_sync_stop.is_set():
                    return
                if getattr(track, "platform", None) != "spotify":
                    continue
                sid = spotify_track_id(
                    getattr(track, "uri", None) or getattr(track, "url", "") or ""
                )
                if not sid or not self._remote_has(sid):
                    continue
                if self._is_local_cached(sid):
                    continue
                if not self._remote_has_room(sid):
                    try:
                        self.log(
                            f"[remote-cache] not prefetching spotify {sid}: "
                            f"local mirror cache full"
                        )
                    except Exception:
                        pass
                    break
                try:
                    self.ensure_local(sid)
                except Exception as exc:
                    try:
                        self.log(
                            f"[remote-cache] spotify prefetch failed for {sid}: {exc}"
                        )
                    except Exception:
                        pass
                    break
            self._remote_sync_stop.wait(5.0)

    def ensure_local(self, track_id, timeout=600.0):
        """Ensure a Spotify cache entry exists locally (downloading from
        remote if needed). Returns True when cached playback files are ready."""
        if not track_id:
            return False
        sid = str(track_id)
        if self._is_local_cached(sid):
            return True
        if self._remote is None:
            return False
        if not self._remote_has(sid):
            self.refresh_remote_entries(timeout=3.0, announce=False)
            if not self._remote_has(sid):
                return False
        with self._remote_lock:
            event = self._remote_inflight.get(sid)
            if event is None:
                event = threading.Event()
                self._remote_inflight[sid] = event
                owner = True
            else:
                owner = False
        if not owner:
            event.wait(timeout=timeout)
            return self._is_local_cached(sid)
        try:
            self._remote_fetch_entry(sid)
            return self._is_local_cached(sid)
        finally:
            with self._remote_lock:
                self._remote_inflight.pop(sid, None)
            event.set()
            try:
                self._clear_progress(sid)
            except Exception:
                pass

    def _remote_fetch_entry(self, sid):
        t0 = time.monotonic()
        manifest = self._remote.get_entry(sid, timeout=60.0, kind="spotify")
        files = manifest.get("files") if isinstance(manifest, dict) else None
        if not isinstance(files, list):
            raise RuntimeError(f"remote spotify entry {sid} has no file list")
        tmp = os.path.join(
            self.cache_root,
            f".tmp-remote-{sid}-{os.getpid()}-{threading.get_ident()}",
        )
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp, exist_ok=True)
        total_plan = sum(
            int(item.get("size") or 0)
            for item in files
            if isinstance(item, dict)
        )
        downloaded = 0
        total_bytes = 0
        try:
            self._set_progress(sid, "Downloading", 0.0)
            try:
                self.log(f"[remote-cache] downloading spotify {sid} ({len(files)} files)")
            except Exception:
                pass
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
                    self._set_progress(sid, "Downloading", frac)

                result = self._remote.download_file(
                    sid,
                    name,
                    dest_path,
                    expected_size=item.get("size"),
                    expected_sha256=item.get("sha256"),
                    kind="spotify",
                    progress_cb=_progress,
                )
                got = int(result.get("size") or 0)
                downloaded += got
                total_bytes += got
                if total_plan > 0:
                    self._set_progress(sid, "Downloading", downloaded / float(total_plan))
            for req in ("raw.wav", "vocals.wav", "instrumental.wav", "meta.json"):
                p = os.path.join(tmp, req)
                if not (os.path.isfile(p) and os.path.getsize(p) > 0):
                    raise RuntimeError(f"remote spotify entry {sid} missing {req}")
            if not self._remote_has(sid):
                # Entry was deleted (from this client or the remote) while
                # the download was in flight; do not resurrect it locally.
                return
            dest = self.cache_dir(sid)
            if os.path.isdir(dest):
                shutil.rmtree(dest, ignore_errors=True)
            elif os.path.exists(dest):
                os.remove(dest)
            os.replace(tmp, dest)
            with self._lock:
                self._bg_failed.pop(sid, None)
            try:
                self.log(
                    f"[remote-cache] cached spotify {sid} locally "
                    f"({total_bytes / 1e6:.1f} MB in {time.monotonic() - t0:.1f}s)"
                )
            except Exception:
                pass
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def mark_played(self, track_id: str) -> None:
        sid = str(track_id or "")
        if not sid:
            return
        if self._is_local_cached(sid):
            try:
                super().mark_played(sid)
            except Exception:
                pass
        if self._remote is None:
            return
        try:
            resp = self._remote.mark_played(sid, timeout=15.0, kind="spotify")
        except Exception as exc:
            try:
                self.log(f"[remote-cache] spotify played report failed for {sid}: {exc}")
            except Exception:
                pass
            return
        evicted = resp.get("evicted") if isinstance(resp, dict) else None
        if not isinstance(evicted, list):
            evicted = []
        for ev in evicted:
            ev = str(ev)
            with self._remote_lock:
                self._remote_entries.pop(ev, None)
            if os.path.isdir(self.cache_dir(ev)):
                shutil.rmtree(self.cache_dir(ev), ignore_errors=True)
            try:
                self.log(f"[remote-cache] spotify evicted remotely: {ev}")
            except Exception:
                pass
