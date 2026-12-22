"""Client-side remote preprocess cache mirror, prefetch and played-event sync."""

from __future__ import annotations

import os
import shutil
import threading
import time

from . import common
from .cache import CacheMixin


class RemoteCacheMixin:
    """Optional remote cache integration mixed into PreprocessManager.

    The remote machine hosts the canonical cache and centralizes eviction via
    the played endpoint. This machine keeps a local mirror used by mpv and
    reports played events back to the remote.
    """

    def _init_remote_cache(self):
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
        timeout = None
        try:
            timeout = float(os.getenv("SYTKTV_REMOTE_CACHE_TIMEOUT", "30") or 30)
        except Exception:
            timeout = 30.0
        self.configure_remote_cache(self.remote_url, self.remote_token, timeout=timeout)

    def configure_remote_cache(self, url, token="", timeout=None):
        """Reconfigure the remote cache client at runtime (None/empty URL
        disables it). Keeps existing local cache files intact."""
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
            client = RemoteCacheClient(
                self.remote_url, token=self.remote_token, timeout=timeout
            )
            self._remote = client
            self.refresh_remote_entries(
                timeout=min(3.0, timeout), announce=False, notify=False
            )
            print(
                f"[remote-cache] configured {self.remote_url} "
                f"({len(self._remote_entries)} remote entries)",
                flush=True,
            )
            self._start_remote_sync()
        except Exception as exc:
            print(f"[remote-cache] unavailable at {self.remote_url}: {exc}", flush=True)

    def _remote_has(self, vid):
        if getattr(self, "_remote", None) is None or not vid:
            return False
        with self._remote_lock:
            return str(vid) in self._remote_entries

    def is_ready(self, vid):
        if self._is_local_ready(vid):
            return True
        return self._remote_has(vid)

    def ready_ids(self):
        """Locally ready entries only. Remote-only entries stay available
        for playback/prefetch via is_ready(), but rows should only show the
        cached colour once the local mirror has been downloaded."""
        return super().ready_ids()

    def clear_entry(self, vid, protected=frozenset()):
        """Delete the local mirror copy only; the remote cache entry is
        kept so the sync loop can download it again later."""
        vid = str(vid or "")
        if not vid:
            return (0, 0)
        removed, failed = super().clear_entry(vid, protected)
        with self._mu:
            self._llm_cache.pop(vid, None)
            self._llm_meta_cache.pop(vid, None)
        return removed, failed

    def _remote_file_size(self, entry):
        try:
            return sum(int(f.get("size") or 0) for f in (entry.get("files") or []))
        except Exception:
            return 0

    def _remote_has_room(self, vid):
        limit = int(getattr(self, "cache_mb", 0) or 0) * 1024 * 1024
        if limit <= 0:
            return True
        with self._remote_lock:
            entry = self._remote_entries.get(str(vid)) or {}
        need = self._remote_file_size(entry)
        local = sum(self._entry_size(v) for v in self._cache_entries())
        if local + need <= limit:
            return True
        try:
            self.enforce_limit()
        except Exception:
            pass
        local = sum(self._entry_size(v) for v in self._cache_entries())
        return local + need <= limit

    def refresh_remote_entries(self, timeout=5.0, announce=True, notify=True):
        if self._remote is None:
            return False
        try:
            entries = self._remote.list_entries(timeout=timeout)
        except Exception as exc:
            if announce:
                print(f"[remote-cache] manifest refresh failed: {exc}", flush=True)
            return False
        with self._remote_lock:
            old = set(self._remote_entries.keys())
            new = set(entries.keys())
            self._remote_entries = dict(entries)
            self._remote_manifest_ts = time.time()
        removed = old - new
        added = new - old
        if removed:
            protected = set()
            try:
                protected = set(self._protected_ids(()))
            except Exception:
                protected = set()
            if self._processing:
                protected.add(str(self._processing))
            for vid in sorted(removed):
                if vid in protected:
                    continue
                if os.path.isdir(self._entry_dir(vid)):
                    shutil.rmtree(self._entry_dir(vid), ignore_errors=True)
                    with self._mu:
                        self._ready.discard(vid)
                        self._failed.pop(vid, None)
                        self._llm_cache.pop(vid, None)
                        self._llm_meta_cache.pop(vid, None)
                if notify:
                    try:
                        self._notify(vid)
                    except Exception:
                        pass
            if announce:
                print(
                    f"[remote-cache] remote evicted: {', '.join(sorted(removed))}",
                    flush=True,
                )
        if added and announce and notify:
            for vid in sorted(added):
                try:
                    self._notify(vid)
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
            name="remote-cache-sync",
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
                print(f"[remote-cache] sync error: {exc}", flush=True)
            try:
                queue = list(self._queue_provider() or [])
            except Exception:
                queue = []
            f = common.facade()
            for track in queue:
                if self._remote_sync_stop.is_set():
                    return
                if getattr(track, "platform", None) != "youtube":
                    continue
                vid = f.youtube_video_id(getattr(track, "url", "") or "")
                if not vid or not self._remote_has(vid):
                    continue
                if self._is_local_ready(vid):
                    continue
                if not self._remote_has_room(vid):
                    print(
                        f"[remote-cache] not prefetching {vid}: local mirror cache full",
                        flush=True,
                    )
                    break
                try:
                    self.ensure_local(vid)
                except Exception as exc:
                    print(f"[remote-cache] prefetch failed for {vid}: {exc}", flush=True)
                    break
            self._remote_sync_stop.wait(5.0)

    def _set_remote_progress(self, vid, stage, frac):
        with self._mu:
            self._progress = (
                str(vid), str(stage), max(0.0, min(1.0, float(frac)))
            )

    def ensure_local(self, vid, timeout=600.0):
        """Ensure vid's cache entry exists locally (downloading from remote
        if needed). Returns True when local playback files are ready."""
        if not vid:
            return False
        vid = str(vid)
        if self._is_local_ready(vid):
            return True
        if self._remote is None:
            return False
        if not self._remote_has(vid):
            self.refresh_remote_entries(timeout=3.0, announce=False, notify=False)
            if not self._remote_has(vid):
                return False
        with self._remote_lock:
            event = self._remote_inflight.get(vid)
            if event is None:
                event = threading.Event()
                self._remote_inflight[vid] = event
                owner = True
            else:
                owner = False
        if not owner:
            event.wait(timeout=timeout)
            return self._is_local_ready(vid)
        try:
            self._remote_fetch_entry(vid)
            return self._is_local_ready(vid)
        finally:
            with self._remote_lock:
                self._remote_inflight.pop(vid, None)
            event.set()
            try:
                self._clear_progress(vid)
            except Exception:
                pass
            try:
                self._notify(vid)
            except Exception:
                pass

    def _seed_remote_display_meta(self, vid, meta):
        """Apply the cleaned LLM title/artist from the remote entry metadata
        at download start so the row updates before large files finish."""
        if not isinstance(meta, dict):
            return
        llm = meta.get("llm")
        if not isinstance(llm, dict):
            return
        title = str(llm.get("title") or "").strip() or None
        artist = str(llm.get("artist") or "").strip() or None
        if not (title or artist):
            return
        vid = str(vid)
        with self._mu:
            self._llm_meta_cache[vid] = (title, artist)
        try:
            self._notify(vid)
        except Exception:
            pass

    def _remote_fetch_entry(self, vid):
        t0 = time.monotonic()
        manifest = self._remote.get_entry(vid, timeout=60.0)
        files = manifest.get("files") if isinstance(manifest, dict) else None
        if not isinstance(files, list):
            raise RuntimeError(f"remote entry {vid} has no file list")
        tmp = os.path.join(
            self.root, f".tmp-remote-{vid}-{os.getpid()}-{threading.get_ident()}"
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
        self._set_remote_progress(vid, "Downloading", 0.0)
        self._seed_remote_display_meta(vid, manifest.get("meta"))
        try:
            print(f"[remote-cache] downloading {vid} ({len(files)} files)", flush=True)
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
                    self._set_remote_progress(vid, "Downloading", frac)

                result = self._remote.download_file(
                    vid,
                    name,
                    dest_path,
                    expected_size=item.get("size"),
                    expected_sha256=item.get("sha256"),
                    progress_cb=_progress,
                )
                got = int(result.get("size") or 0)
                downloaded += got
                total_bytes += got
                if total_plan > 0:
                    self._set_remote_progress(vid, "Downloading", downloaded / float(total_plan))
            for req in ("video.mp4", "vocals.wav", "instrumental.wav"):
                p = os.path.join(tmp, req)
                if not (os.path.isfile(p) and os.path.getsize(p) > 0):
                    raise RuntimeError(f"remote entry {vid} missing {req}")
            if not self._remote_has(vid):
                # Entry was deleted (from this client or the remote) while
                # the download was in flight; do not resurrect it locally.
                return
            dest = self._entry_dir(vid)
            if os.path.isdir(dest):
                shutil.rmtree(dest, ignore_errors=True)
            elif os.path.exists(dest):
                os.remove(dest)
            os.replace(tmp, dest)
            with self._mu:
                self._ready.add(vid)
                self._failed.pop(vid, None)
                self._llm_cache.pop(vid, None)
                self._llm_meta_cache.pop(vid, None)
            print(
                f"[remote-cache] cached {vid} locally "
                f"({total_bytes / 1e6:.1f} MB in {time.monotonic() - t0:.1f}s)",
                flush=True,
            )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def mark_played(self, vid):
        """Record play locally, report it to the remote so the remote can
        centrally evict, and remove any locally mirrored evicted entries."""
        if not vid:
            return
        if self._is_local_ready(vid):
            try:
                CacheMixin.mark_played(self, vid)
            except Exception:
                pass
        if self._remote is None:
            return
        try:
            resp = self._remote.mark_played(vid, timeout=15.0)
        except Exception as exc:
            print(f"[remote-cache] played report failed for {vid}: {exc}", flush=True)
            return
        evicted = resp.get("evicted") if isinstance(resp, dict) else None
        if not isinstance(evicted, list):
            evicted = []
        changed = False
        for ev in evicted:
            ev = str(ev)
            with self._remote_lock:
                self._remote_entries.pop(ev, None)
            if self._is_local_ready(ev):
                try:
                    shutil.rmtree(self._entry_dir(ev), ignore_errors=True)
                except Exception:
                    pass
            with self._mu:
                self._ready.discard(ev)
                self._failed.pop(ev, None)
                self._llm_cache.pop(ev, None)
                self._llm_meta_cache.pop(ev, None)
            changed = True
            try:
                self._notify(ev)
            except Exception:
                pass
            print(f"[remote-cache] evicted remotely: {ev}", flush=True)
        if changed:
            self._wake.set()
