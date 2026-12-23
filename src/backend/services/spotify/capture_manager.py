"""Spotify capture manager: lifecycle, settings, progress and workers."""

from __future__ import annotations

import os
import queue
import threading
import time
from typing import Callable, Optional

from backend.services.spotify.background import BackgroundMixin
from backend.services.spotify.cache import CacheMixin
from backend.services.spotify.compat import legacy_symbol
from backend.services.spotify.desktop_audio import (
    _pause_spotify_playback,
    _start_spotify_uri,
    resolve_speaker_output_index,
)
from backend.services.spotify.finalize import FinalizeMixin
from backend.services.spotify.foreground import ForegroundMixin
from backend.services.spotify.remote_sync import SpotifyRemoteCacheMixin
from backend.services.spotify.routing import RoutingMixin


class SpotifyCaptureManager(
    SpotifyRemoteCacheMixin,
    CacheMixin,
    RoutingMixin,
    ForegroundMixin,
    BackgroundMixin,
    FinalizeMixin,
):
    """Manage Spotify per-app cable routing, capture sessions and background
    WAV/resample/separator caching."""

    def __init__(
        self,
        cache_root: str,
        settings_provider: Optional[Callable[[], tuple[bool, int]]] = None,
        monitor_output_resolver: Optional[Callable[[], Optional[int]]] = None,
        lyrics_manager=None,
        queue_provider: Optional[Callable[[], list]] = None,
        busy_provider: Optional[Callable[[], bool]] = None,
        cache_limit_provider: Optional[Callable[[], int]] = None,
        start_uri_fn: Optional[Callable[[str], bool]] = None,
        pause_fn: Optional[Callable[[], bool]] = None,
        log_fn: Callable[[str], None] = print,
        protected_provider: Optional[Callable[[], set]] = None,
    ):
        self.cache_root = cache_root
        os.makedirs(self.cache_root, exist_ok=True)
        self._protected_provider = protected_provider
        self._settings_provider = settings_provider or (lambda: (True, 1))
        self._monitor_output_resolver = monitor_output_resolver or legacy_symbol(
            "resolve_speaker_output_index", resolve_speaker_output_index
        )
        self._lyrics_manager = lyrics_manager
        self._queue_provider = queue_provider
        self._busy_provider = busy_provider
        self._cache_limit_provider = cache_limit_provider
        self._start_uri_fn = start_uri_fn or legacy_symbol(
            "_start_spotify_uri", _start_spotify_uri
        )
        self._pause_fn = pause_fn or legacy_symbol(
            "_pause_spotify_playback", _pause_spotify_playback
        )
        self.log = log_fn
        # Preprocess Spotify is enabled by default (set SYTKTV_SPOTIFY_CAPTURE=0
        # or use the Next Up > Preprocess toggle to disable).
        self._enabled = os.getenv("SYTKTV_SPOTIFY_CAPTURE", "1").strip().lower() not in (
            "0", "false", "no", "off"
        )
        self._lock = threading.RLock()
        self._active: Optional[dict] = None
        self._routed = False
        self._speaker_friendly: Optional[str] = None
        self._jobs: queue.Queue = queue.Queue()
        self._busy = threading.Event()
        self._shutdown_flag = threading.Event()
        self._worker = threading.Thread(
            target=self._worker_loop, daemon=True, name="spotify-capture-worker"
        )
        self._worker.start()
        # Background prefetch worker: uses the desktop Spotify player when
        # it is not busy playing (no live Spotify playback / VR / external
        # Spotify playback) to silently capture queued uncached tracks.
        self._bg_hold_reasons: set[str] = set()
        self._bg_preempt = threading.Event()
        self._bg_wake = threading.Event()
        self._bg_active: Optional[dict] = None
        self._bg_idle = threading.Event()
        self._bg_idle.set()
        self._bg_failed: dict[str, float] = {}
        self._bg_length_rejects: dict[str, int] = {}
        self._pending_tracks: set[str] = set()
        self._bg_pause_unknown = False
        self._bg_playback_owned = False
        self._bg_playback_started = False
        self._pause_lock = threading.Lock()
        self._bg_partials: dict[str, dict] = {}
        self._progress_lock = threading.Lock()
        self._progress: Optional[tuple[str, str, Optional[float]]] = None
        self._cleanup_stale_tmp()
        self._scan_cache_at_startup()
        self._bg_thread = threading.Thread(
            target=self._background_loop, daemon=True, name="spotify-bg-capture"
        )
        self._bg_thread.start()
        self._init_spotify_remote_cache()

    # ---------- settings ----------
    def get_enabled(self) -> bool:
        with self._lock:
            return bool(self._enabled)

    def set_enabled(self, enabled: bool) -> bool:
        enabled = bool(enabled)
        with self._lock:
            self._enabled = enabled
            has_active = self._active is not None
            holds = bool(self._bg_hold_reasons)
        if enabled:
            if not holds:
                self._bg_preempt.clear()
            self._bg_wake.set()
        else:
            self._bg_preempt.set()
            self._bg_wake.set()
            self.wait_background_idle(timeout=3.0)
            if has_active:
                self.stop_track(reason="disabled", process=True)
            # Leave CABLE routing in place if we couldn't verify desktop
            # Spotify stopped, so disabling never leaks playback to speakers.
            if self._routed:
                if not self._bg_pause_unknown:
                    try:
                        self._restore_spotify()
                    except Exception:
                        pass
                else:
                    self.log(
                        "[spotify-capture] capture OFF: Spotify pause unverified; "
                        "keeping CABLE routing (silent)"
                    )
        return enabled

    # ---------- background prefetch coordination ----------
    def suspend_background(self, reason: str) -> None:
        """Hold/preempt background prefetch (foreground Spotify capture,
        VR ON, etc.). Waits until an in-flight background capture yields."""
        with self._lock:
            self._bg_hold_reasons.add(reason)
        self._bg_preempt.set()
        self._bg_wake.set()
        self.wait_background_idle(timeout=5.0)

    def resume_background(self, reason: str) -> None:
        with self._lock:
            self._bg_hold_reasons.discard(reason)
            holds = bool(self._bg_hold_reasons)
        if not holds:
            self._bg_preempt.clear()
        self._bg_wake.set()

    def wait_background_idle(self, timeout: float = 5.0) -> bool:
        return self._bg_idle.wait(timeout)

    # ---------- progress (Next Up overlay) ----------
    def _set_progress(self, track_id: str, stage: str, frac: Optional[float] = None) -> None:
        with self._progress_lock:
            self._progress = (str(track_id), str(stage), frac)

    def _clear_progress(self, track_id: Optional[str] = None) -> None:
        with self._progress_lock:
            if track_id is None or (self._progress and self._progress[0] == str(track_id)):
                self._progress = None

    def progress_snapshot(self):
        """(track_id, stage, fraction_or_None) for the Next Up progress
        strip: live recording fraction from session activity while the
        background worker is capturing, then finalize stages."""
        with self._lock:
            bg = self._bg_active
        if bg and bg.get("session") is not None:
            track_id = str(bg.get("track_id") or "")
            expected = bg.get("expected_duration")
            base = float(bg.get("progress_base_sec", 0.0) or 0.0)
            try:
                act = bg["session"].activity()
            except Exception:
                act = {}
            frac = 0.0
            try:
                if expected and float(expected) > 0:
                    if act.get("audio_started") or base > 0:
                        frac = (base + float(act.get("elapsed_since_start", 0.0) or 0.0)) / float(expected)
                else:
                    frac = (base + float(act.get("seconds", 0.0) or 0.0)) / 180.0
            except Exception:
                frac = 0.0
            frac = max(0.0, min(0.999, frac))
            return (track_id, "Recording", frac)
        with self._progress_lock:
            return self._progress

    # ---------- background worker ----------
    def _worker_loop(self) -> None:
        while not self._shutdown_flag.is_set():
            try:
                job = self._jobs.get(timeout=0.2)
            except queue.Empty:
                continue
            if job is None:
                break
            self._busy.set()
            try:
                self._finalize_job(job)
            except Exception as exc:
                with self._lock:
                    self._bg_failed[str(job.get("track_id", ""))] = time.time()
                self.log(f"[spotify-capture] preprocess failed for {job.get('title')!r}: {exc}")
            finally:
                with self._lock:
                    self._pending_tracks.discard(str(job.get("track_id", "")))
                self._clear_progress(str(job.get("track_id", "")))
                self._busy.clear()
                try:
                    self._jobs.task_done()
                except Exception:
                    pass

    # ---------- lifecycle helpers ----------
    def wait_idle(self, timeout: float = 120.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._jobs.unfinished_tasks == 0 and not self._busy.is_set():
                return True
            time.sleep(0.05)
        return False

    def shutdown(self) -> None:
        # Stop background prefetch from starting any new playback first.
        self._shutdown_flag.set()
        self._bg_preempt.set()
        self._bg_wake.set()
        try:
            self.stop_track(reason="shutdown", process=False, discard=True)
        except Exception:
            pass
        # Give the background worker time to yield and pause desktop Spotify
        # itself (the silence check can take a few seconds).
        self.wait_background_idle(timeout=6.0)
        if self._bg_thread and self._bg_thread.is_alive():
            self._bg_thread.join(timeout=4.0)
        # Last-resort stop of a background desktop track that we started
        # but could not confirm paused (e.g., worker was still in API retry).
        with self._pause_lock:
            with self._lock:
                still_owned = (
                    bool(self._bg_playback_owned)
                    or bool(self._bg_pause_unknown)
                    or bool(getattr(self, "_bg_playback_started", False))
                )
            if still_owned:
                for _attempt in range(2):
                    try:
                        paused = bool(self._pause_fn())
                    except Exception:
                        paused = False
                    if paused:
                        with self._lock:
                            self._bg_playback_owned = False
                            self._bg_playback_started = False
                            self._bg_pause_unknown = False
                        break
                    time.sleep(0.2)
                else:
                    with self._lock:
                        self._bg_pause_unknown = True
        self._cleanup_all_partials()
        if self._routed and not self._bg_pause_unknown:
            try:
                self._restore_spotify()
            except Exception:
                pass
        try:
            self._jobs.put(None)
        except Exception:
            pass
        if self._worker and self._worker.is_alive():
            self._worker.join(timeout=2.0)
        try:
            self._stop_remote_sync()
        except Exception:
            pass
