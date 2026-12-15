"""Spotify-only capture/preprocess path through VB-CABLE.

Routes only Spotify.exe to CABLE Input (per-app routing, system default
stays on the speakers), captures CABLE Output at 48 kHz stereo, monitors
it to the speakers while recording, then resamples/trims the recording
to 44.1 kHz and runs the karaoke separator, LRCLIB + Cohere ASR lyrics
and a black mpv display video in a background worker. The finished
stems/raw/lyrics/video/meta are cached under data/spotify_cache/<track_id>/.

When enabled, a background prefetch worker also picks uncached Spotify tracks
from the queue and captures them silently through desktop Spotify (routes
Spotify to CABLE with monitor off, pauses Spotify via WM_APPCOMMAND, restores
routing) only while the Spotify player is not busy with foreground playback/VR.
YouTube tracks are untouched: other apps keep playing to the speakers.
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from collections import deque
from typing import Callable, Optional

import numpy as np
import soundfile as sf

from backend.services import app_audio

CAPTURE_SR = 48000
MODEL_SR = 44100
CHANNELS = 2
DEFAULT_BLOCKSIZE = 4800  # 100 ms
MIN_RECORD_SEC = 3.0
MIN_PROCESS_SEC = 2.0
MIN_PEAK = 1e-4
_SENTINEL = object()


class _BackgroundYield(Exception):
    """Raised inside background capture when foreground work needs Spotify."""


def spotify_track_id(track_or_uri: str | None) -> Optional[str]:
    """Extract a Spotify track id from a URI or open.spotify.com URL."""
    text = str(track_or_uri or "").strip()
    if not text:
        return None
    m = re.search(r"spotify:track:([A-Za-z0-9]+)", text)
    if m:
        return m.group(1)
    m = re.search(r"open\.spotify\.com/(?:intl-[^/]+/)?track/([A-Za-z0-9]+)", text)
    if m:
        return m.group(1)
    m = re.search(r"/track/([A-Za-z0-9]+)", text)
    if m:
        return m.group(1)
    return None


def spotify_external_playing() -> bool:
    """True when Spotify.exe has an active render session on the default
    (speaker) endpoint — i.e. the user/player is busy playing outside our
    cable capture. Best-effort via pycaw; False if unavailable."""
    try:
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            from pycaw.pycaw import AudioUtilities

            for s in AudioUtilities.GetAllSessions():
                proc = getattr(s, "Process", None)
                if proc is None:
                    continue
                try:
                    name = proc.name()
                except Exception:
                    continue
                if (name or "").lower() != "spotify.exe":
                    continue
                try:
                    if int(getattr(s, "State", 0) or 0) == 1:
                        return True
                except Exception:
                    continue
    except Exception:
        pass
    return False


def _foreground_window():
    try:
        import win32gui

        return win32gui.GetForegroundWindow()
    except Exception:
        return None


def _restore_foreground(hwnd) -> None:
    if not hwnd:
        return
    try:
        import win32gui

        if win32gui.IsWindow(hwnd) and win32gui.GetForegroundWindow() != hwnd:
            win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass


def _spotify_window_handles() -> list:
    """Visible top-level windows belonging to Spotify.exe (Windows)."""
    try:
        import win32gui
        import win32process

        pids: set[int] = set()
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq Spotify.exe", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=5,
        ).stdout
        for line in out.splitlines():
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) >= 2 and parts[0].lower() == "spotify.exe":
                try:
                    pids.add(int(parts[1]))
                except Exception:
                    pass
        if not pids:
            return []
        wins_visible: list = []
        wins_hidden: list = []

        def _cb(hwnd, _):
            try:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                if pid in pids:
                    title = (win32gui.GetWindowText(hwnd) or "").strip()
                    if title:
                        if win32gui.IsWindowVisible(hwnd):
                            wins_visible.append(hwnd)
                        else:
                            wins_hidden.append(hwnd)
            except Exception:
                pass

        win32gui.EnumWindows(_cb, None)
        return wins_visible + wins_hidden
    except Exception:
        return []


def _pause_spotify_playback() -> bool:
    """Pause the desktop Spotify player via WM_APPCOMMAND media play/pause
    targeted at its own window (does not touch other apps/media)."""
    try:
        import win32gui

        for hwnd in _spotify_window_handles():
            win32gui.PostMessage(hwnd, 0x0319, 0, 14 << 16)
            return True
    except Exception:
        pass
    return False


def _start_spotify_uri(uri: str) -> bool:
    """Open/play a Spotify URI in the desktop app without a browser tab."""
    try:
        os.startfile(uri)
        return True
    except Exception:
        return False


def resolve_speaker_output_index(svv: str | None = None) -> Optional[int]:
    """WASAPI output index for the current system-default speakers.

    Never returns a CABLE device when another WASAPI output is available.
    """
    try:
        import sounddevice as sd
    except Exception:
        return None

    devices = sd.query_devices()
    hostnames = [h["name"] for h in sd.query_hostapis()]
    candidates: list[int] = []
    try:
        endpoint_id = app_audio.current_default_output_id(svv)
        friendly = app_audio.endpoint_friendly_name(endpoint_id)
        if friendly:
            idx = app_audio.match_wasapi_output_index(friendly, devices, hostnames)
            if idx is not None:
                candidates.append(int(idx))
    except Exception:
        pass
    try:
        for api in sd.query_hostapis():
            if api.get("name") == "Windows WASAPI":
                idx = api.get("default_output_device", -1)
                if idx is not None and int(idx) >= 0:
                    candidates.append(int(idx))
    except Exception:
        pass
    # Last resort: first WASAPI render device that is not a cable.
    try:
        for i, d in enumerate(devices):
            if d.get("max_output_channels", 0) <= 0:
                continue
            host = hostnames[d["hostapi"]] if d.get("hostapi") is not None else ""
            if "wasapi" in host.lower() and "cable" not in d.get("name", "").lower():
                candidates.append(int(i))
    except Exception:
        pass
    for idx in candidates:
        try:
            if "cable" not in devices[idx].get("name", "").lower():
                return idx
        except Exception:
            continue
    return candidates[0] if candidates else None


class SpotifyCaptureSession:
    """Capture CABLE Output to a 48 kHz float WAV while monitoring to a
    speaker output stream. Audio callbacks only copy/enqueue; disk writes
    happen on a writer thread so capture timing is not blocked."""

    def __init__(
        self,
        input_device: int,
        output_device: Optional[int],
        record_path: str,
        samplerate: int = CAPTURE_SR,
        channels: int = CHANNELS,
        blocksize: int = DEFAULT_BLOCKSIZE,
        monitor: bool = True,
        log_fn: Callable[[str], None] = print,
    ):
        self.input_device = int(input_device)
        self.output_device = int(output_device) if output_device is not None else None
        self.record_path = record_path
        self.samplerate = int(samplerate)
        self.channels = int(channels)
        self.blocksize = int(blocksize)
        self.monitor = bool(monitor and self.output_device is not None)
        self.log = log_fn

        self._input_stream = None
        self._output_stream = None
        self._sf = None
        self._writer_thread: Optional[threading.Thread] = None
        self._write_q: queue.Queue = queue.Queue()
        self._monitor_q: deque = deque()
        self._monitor_lock = threading.Lock()
        self._max_monitor_blocks = 8
        self._stop_flag = threading.Event()
        self._started = False
        self._write_error: Optional[BaseException] = None
        self._write_drops = 0
        self._monitor_underflows = 0
        self._monitor_dropped = 0
        self._input_statuses = 0
        self._output_statuses = 0
        self._captured_frames = 0
        self._peak = 0.0
        self._first_audio_at: Optional[float] = None
        self._last_audio_at = 0.0

    def activity(self) -> dict:
        """Snapshot of captured frames + detected audio onset/activity."""
        now = time.monotonic()
        first = self._first_audio_at
        last = self._last_audio_at
        frames = int(self._captured_frames)
        return {
            "frames": frames,
            "seconds": frames / float(self.samplerate),
            "peak": float(self._peak),
            "audio_started": first is not None,
            "elapsed_since_start": (now - first) if first is not None else 0.0,
            "last_audio_age": (now - last) if last > 0 else None,
        }

    def set_monitor(self, enabled: bool) -> None:
        """Enable/disable live monitor passthrough without stopping capture."""
        with self._monitor_lock:
            self.monitor = bool(enabled and self.output_device is not None)
            if not self.monitor:
                self._monitor_q.clear()

    # ---------- lifecycle ----------
    def start(self) -> None:
        self._sf = sf.SoundFile(
            self.record_path,
            mode="w",
            samplerate=self.samplerate,
            channels=self.channels,
            subtype="FLOAT",
        )
        self._writer_thread = threading.Thread(
            target=self._writer_loop, daemon=True, name="spotify-capture-writer"
        )
        self._writer_thread.start()

        # Open capture first so the monitor queue has data before playback
        # starts; monitor failure still leaves recording working.
        try:
            self._input_stream = self._make_input_stream()
            self._input_stream.start()
            self._started = True
            if self.monitor:
                try:
                    self._output_stream = self._make_output_stream()
                    self._output_stream.start()
                except Exception as exc:
                    self.log(f"[spotify-capture] monitor output unavailable ({exc}); recording without monitor")
                    self._output_stream = None
                    self.monitor = False
        except Exception:
            self._cleanup()
            raise

    def stop(self) -> dict:
        self._stop_flag.set()
        try:
            if self._input_stream is not None:
                try:
                    self._input_stream.stop()
                except Exception:
                    pass
                try:
                    self._input_stream.close()
                except Exception:
                    pass
                self._input_stream = None
            if self._output_stream is not None:
                try:
                    self._output_stream.stop()
                except Exception:
                    pass
                try:
                    self._output_stream.close()
                except Exception:
                    pass
                self._output_stream = None
        finally:
            try:
                self._write_q.put_nowait(_SENTINEL)
            except Exception:
                pass
            if self._writer_thread is not None:
                self._writer_thread.join(timeout=5.0)
                self._writer_thread = None
            if self._sf is not None:
                try:
                    self._sf.close()
                except Exception:
                    pass
                self._sf = None
            self._started = False
        frames = int(self._captured_frames)
        return {
            "frames": frames,
            "seconds": frames / float(self.samplerate),
            "peak": float(self._peak),
            "write_drops": int(self._write_drops),
            "write_error": repr(self._write_error) if self._write_error else None,
            "monitor_underflows": int(self._monitor_underflows),
            "monitor_dropped": int(self._monitor_dropped),
            "input_statuses": int(self._input_statuses),
            "output_statuses": int(self._output_statuses),
            "path": self.record_path,
        }

    def _cleanup(self) -> None:
        try:
            if self._input_stream is not None:
                self._input_stream.stop()
                self._input_stream.close()
        except Exception:
            pass
        try:
            if self._output_stream is not None:
                self._output_stream.stop()
                self._output_stream.close()
        except Exception:
            pass
        self._input_stream = None
        self._output_stream = None
        self._stop_flag.set()
        try:
            self._write_q.put_nowait(_SENTINEL)
        except Exception:
            pass
        if self._writer_thread is not None:
            self._writer_thread.join(timeout=2.0)
            self._writer_thread = None
        if self._sf is not None:
            try:
                self._sf.close()
            except Exception:
                pass
            self._sf = None

    def _make_input_stream(self):
        import sounddevice as sd

        return sd.InputStream(
            samplerate=self.samplerate,
            channels=self.channels,
            device=self.input_device,
            dtype="float32",
            blocksize=self.blocksize,
            callback=self._input_callback,
        )

    def _make_output_stream(self):
        import sounddevice as sd

        return sd.OutputStream(
            samplerate=self.samplerate,
            channels=self.channels,
            device=self.output_device,
            dtype="float32",
            blocksize=self.blocksize,
            callback=self._output_callback,
        )

    # ---------- callbacks ----------
    def _input_callback(self, indata, frames, time_info, status) -> None:
        if status:
            self._input_statuses += 1
        block = np.array(indata, dtype=np.float32, copy=True, order="C")
        if block.ndim != 2:
            block = block.reshape(-1, 1)
        if block.shape[1] == 1 and self.channels == 2:
            block = np.repeat(block, 2, axis=1)
        elif block.shape[1] > self.channels:
            block = block[:, : self.channels]
        self._captured_frames += int(block.shape[0])
        try:
            peak = float(np.max(np.abs(block)))
            if peak > self._peak:
                self._peak = peak
            if peak > 1e-4:
                now = time.monotonic()
                self._last_audio_at = now
                if self._first_audio_at is None:
                    self._first_audio_at = now
        except Exception:
            pass
        try:
            self._write_q.put_nowait(block)
        except Exception:
            self._write_drops += 1
        if self.monitor:
            with self._monitor_lock:
                self._monitor_q.append(block)
                while len(self._monitor_q) > self._max_monitor_blocks:
                    self._monitor_q.popleft()
                    self._monitor_dropped += 1

    def _output_callback(self, outdata, frames, time_info, status) -> None:
        if status:
            self._output_statuses += 1
        if not self.monitor or self._stop_flag.is_set():
            outdata.fill(0)
            return
        block = None
        with self._monitor_lock:
            if self._monitor_q:
                block = self._monitor_q.popleft()
        if block is None:
            outdata.fill(0)
            self._monitor_underflows += 1
            return
        n = min(int(block.shape[0]), int(outdata.shape[0]))
        if n > 0:
            outdata[:n] = np.clip(block[:n], -1.0, 1.0)
            if n < outdata.shape[0]:
                outdata[n:] = 0.0

    def _writer_loop(self) -> None:
        while True:
            item = self._write_q.get()
            if item is _SENTINEL:
                break
            if self._sf is None:
                continue
            try:
                self._sf.write(item)
            except Exception as exc:
                self._write_error = exc


class SpotifyCaptureManager:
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
    ):
        self.cache_root = cache_root
        os.makedirs(self.cache_root, exist_ok=True)
        self._settings_provider = settings_provider or (lambda: (True, 1))
        self._monitor_output_resolver = monitor_output_resolver or resolve_speaker_output_index
        self._lyrics_manager = lyrics_manager
        self._queue_provider = queue_provider
        self._busy_provider = busy_provider
        self._cache_limit_provider = cache_limit_provider
        self._start_uri_fn = start_uri_fn or _start_spotify_uri
        self._pause_fn = pause_fn or _pause_spotify_playback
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
        self._pending_tracks: set[str] = set()
        self._progress_lock = threading.Lock()
        self._progress: Optional[tuple[str, str, Optional[float]]] = None
        self._bg_thread = threading.Thread(
            target=self._background_loop, daemon=True, name="spotify-bg-capture"
        )
        self._bg_thread.start()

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
            try:
                act = bg["session"].activity()
            except Exception:
                act = {}
            frac = 0.0
            try:
                if expected and float(expected) > 0:
                    if act.get("audio_started"):
                        frac = float(act.get("elapsed_since_start", 0.0) or 0.0) / float(expected)
                else:
                    frac = float(act.get("seconds", 0.0) or 0.0) / 180.0
            except Exception:
                frac = 0.0
            frac = max(0.0, min(0.999, frac))
            return (track_id, "Recording", frac)
        with self._progress_lock:
            return self._progress

    # ---------- routing ----------
    def _route_spotify_to_cable(self) -> None:
        svv = app_audio.find_soundvolumeview()
        if not svv:
            raise RuntimeError("SoundVolumeView.exe not found")
        cable = app_audio.find_cable_input_friendly_id(svv)
        if not cable:
            raise RuntimeError("CABLE Input render device not found")
        speaker = app_audio.find_default_output_friendly_id(svv)
        if speaker:
            self._speaker_friendly = speaker
        if not app_audio.set_app_default_output("Spotify.exe", cable, svv):
            raise RuntimeError("SoundVolumeView SetAppDefault failed")
        self._routed = True
        self.log(
            f"[spotify-capture] Spotify.exe -> {cable} "
            f"(per-app only; system default unchanged: {speaker or 'speakers'})"
        )

    def _restore_spotify(self) -> None:
        if not self._routed:
            return
        svv = app_audio.find_soundvolumeview()
        target = (
            self._speaker_friendly
            or app_audio.find_default_output_friendly_id(svv)
            or "DefaultRenderDevice"
        )
        if svv:
            app_audio.set_app_default_output("Spotify.exe", target, svv)
        self._routed = False
        self.log(f"[spotify-capture] Spotify.exe -> {target} (per-app restored)")

    # ---------- capture ----------
    def start_track(self, track, monitor: Optional[bool] = None) -> bool:
        with self._lock:
            if not self._enabled:
                return False
        track_id = spotify_track_id(getattr(track, "uri", None) or getattr(track, "url", ""))
        if not track_id:
            self.log(f"[spotify-capture] no track id for {getattr(track, 'title', track)!r}; capture skipped")
            return False

        # Finalize any previous active recording before routing/recording.
        if self._active is not None:
            self.stop_track(reason="next track")
        # Foreground capture owns Spotify and CABLE; yield background prefetch.
        self.suspend_background("foreground")

        tmpdir = None
        try:
            self._route_spotify_to_cable()
            from vr.rt_audio_harness_demucs import find_vb_cable_input

            input_dev = find_vb_cable_input(preferred_host_name="Windows WASAPI")
            if input_dev is None:
                raise RuntimeError("CABLE Output capture device not found")
            output_dev = None
            if monitor is not False:
                try:
                    output_dev = self._monitor_output_resolver()
                except Exception:
                    output_dev = None
            ts = int(time.time() * 1000)
            tmpdir = os.path.join(self.cache_root, f".tmp-{track_id}-{ts}-{os.getpid()}")
            os.makedirs(tmpdir, exist_ok=True)
            raw48 = os.path.join(tmpdir, "raw48.wav")
            session = SpotifyCaptureSession(
                input_device=input_dev,
                output_device=output_dev,
                record_path=raw48,
                monitor=(output_dev is not None and monitor is not False),
                log_fn=self.log,
            )
            session.start()
            entry = {
                "track_id": track_id,
                "title": getattr(track, "title", "") or "",
                "artist": getattr(track, "artist", "") or "",
                "uri": getattr(track, "uri", "") or "",
                "url": getattr(track, "url", "") or "",
                "duration": getattr(track, "duration", None),
                "tmpdir": tmpdir,
                "raw48": raw48,
                "session": session,
                "started_at": time.time(),
            }
            with self._lock:
                self._active = entry
            mon_txt = "speakers" if session.monitor else "no monitor"
            self.log(
                f"[spotify-capture] recording '{entry['title']}' — {entry['artist']} "
                f"(CABLE Output -> {mon_txt} + {raw48})"
            )
            return True
        except Exception as exc:
            self.log(f"[spotify-capture] start failed for {getattr(track, 'title', track)!r}: {exc}")
            self._restore_spotify()
            if tmpdir:
                shutil.rmtree(tmpdir, ignore_errors=True)
            self.resume_background("foreground")
            return False

    def stop_track(self, reason: str = "stop", process: bool = True, discard: bool = False):
        with self._lock:
            active = self._active
            self._active = None
        if active is None:
            return None
        session: SpotifyCaptureSession = active["session"]
        stats = {}
        try:
            stats = session.stop()
        except Exception as exc:
            self.log(f"[spotify-capture] stop session error: {exc}")
        try:
            self._restore_spotify()
        except Exception as exc:
            self.log(f"[spotify-capture] restore routing error: {exc}")

        tmpdir = active["tmpdir"]
        seconds = float(stats.get("seconds", 0.0) or 0.0)
        peak = float(stats.get("peak", 0.0) or 0.0)
        if (
            discard
            or not process
            or seconds < MIN_RECORD_SEC
            or peak < MIN_PEAK
        ):
            shutil.rmtree(tmpdir, ignore_errors=True)
            why = "discarded"
            if not discard and not process:
                why = "not processed"
            elif not discard and process and seconds < MIN_RECORD_SEC:
                why = f"too short ({seconds:.1f}s)"
            elif not discard and process and peak < MIN_PEAK:
                why = "silent"
            self.log(
                f"[spotify-capture] stopped '{active['title']}' ({reason}): "
                f"{seconds:.1f}s peak={peak:.4f} -> {why}"
            )
            self.resume_background("foreground")
            return stats

        job = {
            "track_id": active["track_id"],
            "title": active["title"],
            "artist": active["artist"],
            "uri": active["uri"],
            "url": active["url"],
            "duration": active["duration"],
            "tmpdir": tmpdir,
            "raw48": active["raw48"],
            "stats": {
                "seconds": seconds,
                "peak": peak,
                "write_drops": stats.get("write_drops", 0),
                "monitor_underflows": stats.get("monitor_underflows", 0),
                "write_error": stats.get("write_error"),
            },
            "reason": reason,
        }
        with self._lock:
            self._pending_tracks.add(active["track_id"])
        self._jobs.put(job)
        self.log(
            f"[spotify-capture] stopped '{active['title']}' ({reason}): "
            f"{seconds:.1f}s peak={peak:.4f}; queued for separation"
        )
        self.resume_background("foreground")
        return stats

    def set_active_monitor(self, enabled: bool) -> bool:
        """Turn foreground-capture monitoring on/off while leaving the
        recording session running (used during VR live output)."""
        with self._lock:
            active = self._active
        session = active.get("session") if active else None
        if session is None:
            return False
        try:
            session.set_monitor(bool(enabled))
            return True
        except Exception:
            return False

    def resume_active_after_vr(self, monitor: bool = True) -> bool:
        """After VR routing restore, re-assert CABLE routing + monitor for a
        foreground capture that stayed active through VR ON."""
        with self._lock:
            active = self._active
        if active is None:
            return False
        try:
            self._route_spotify_to_cable()
        except Exception:
            pass
        session = active.get("session")
        if session is not None:
            try:
                session.set_monitor(bool(monitor))
            except Exception:
                pass
        return True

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

    def is_cached(self, track_id: str) -> bool:
        if not track_id:
            return False
        p = self.cache_entry_paths(track_id)
        return all(
            os.path.exists(p[k]) and os.path.getsize(p[k]) > 0
            for k in ("raw", "vocals", "instrumental", "meta")
        )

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
                         romanize="off", scale=1.0):
        """Render subs_play.ass for a cached Spotify entry using the same
        structured-line/ASS renderer as preprocessed YouTube playback."""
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
        from backend.services.preprocess import _render_entry_play_subs

        return _render_entry_play_subs(
            entry,
            meta,
            source=source,
            display_lines=display_lines,
            romanize=romanize,
            scale=scale,
            play_w=1280,
            script_family=script_family,
        )

    def _make_black_video(self, path: str, duration_sec: float) -> bool:
        """Create a compact black 1280x720/24fps mp4 of duration_sec so
        mpv can display the ASS lyrics window like preprocessed YouTube."""
        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        # Slightly longer than the stems so the engine's EOF owns ending,
        # not mpv's video end-frame.
        dur = max(0.1, float(duration_sec) + 0.25)
        try:
            subprocess.run(
                [
                    ffmpeg, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=black:s=1280x720:r=24",
                    "-t", f"{dur:.3f}",
                    "-c:v", "libx264", "-preset", "ultrafast",
                    "-tune", "stillimage", "-crf", "30",
                    "-pix_fmt", "yuv420p", "-an", path,
                ],
                check=True,
                timeout=120,
            )
        except Exception as exc:
            self.log(f"[spotify-capture] black video generation failed: {exc}")
            return False
        return os.path.exists(path) and os.path.getsize(path) > 0

    # ---------- background prefetch (idle desktop Spotify) ----------
    def _should_yield_background(self) -> bool:
        if self._shutdown_flag.is_set():
            return True
        with self._lock:
            if not self._enabled or self._bg_preempt.is_set() or self._bg_hold_reasons:
                return True
        if self._busy_provider is not None:
            try:
                if self._busy_provider():
                    return True
            except Exception:
                pass
        return False

    def _pick_background_track(self):
        if self._queue_provider is None:
            return None
        try:
            items = list(self._queue_provider() or [])
        except Exception:
            return None
        now = time.time()
        with self._lock:
            busy_ids = set(self._pending_tracks)
            if self._active:
                busy_ids.add(str(self._active.get("track_id", "")))
            if self._bg_active:
                busy_ids.add(str(self._bg_active.get("track_id", "")))
        for track in items:
            try:
                if getattr(track, "platform", None) != "spotify":
                    continue
                sid = spotify_track_id(
                    getattr(track, "uri", None) or getattr(track, "url", "") or ""
                )
                if not sid or sid in busy_ids or self.is_cached(sid):
                    continue
                failed = self._bg_failed.get(sid)
                if failed and now - failed < 300.0:
                    continue
                return track
            except Exception:
                continue
        return None

    def _cache_total_bytes(self) -> int:
        total = 0
        try:
            for name in os.listdir(self.cache_root):
                if name.startswith("."):
                    continue
                p = os.path.join(self.cache_root, name)
                if not os.path.isdir(p):
                    continue
                for fn in os.listdir(p):
                    try:
                        fp = os.path.join(p, fn)
                        if os.path.isfile(fp):
                            total += os.path.getsize(fp)
                    except Exception:
                        pass
        except Exception:
            pass
        return total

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

    def _background_loop(self) -> None:
        while not self._shutdown_flag.is_set():
            self._bg_wake.wait(1.0)
            self._bg_wake.clear()
            if self._shutdown_flag.is_set():
                break
            if self._should_yield_background():
                continue
            with self._lock:
                if self._pending_tracks:
                    continue
            if spotify_external_playing():
                continue
            if not self._within_cache_limit():
                continue
            track = self._pick_background_track()
            if track is None:
                continue
            sid = spotify_track_id(
                getattr(track, "uri", None) or getattr(track, "url", "") or ""
            )
            if not sid or self.is_cached(sid):
                continue
            with self._lock:
                if (
                    self._shutdown_flag.is_set()
                    or not self._enabled
                    or self._bg_hold_reasons
                    or self._bg_preempt.is_set()
                    or self._active is not None
                    or self._bg_active is not None
                ):
                    continue
                self._bg_active = {
                    "track_id": sid,
                    "title": getattr(track, "title", "") or "",
                }
                self._bg_idle.clear()
            try:
                self._run_background_capture(track, sid)
            except Exception as exc:
                self.log(
                    f"[spotify-capture] background capture error for "
                    f"{getattr(track, 'title', track)!r}: {exc}"
                )
            finally:
                with self._lock:
                    self._bg_active = None
                self._bg_idle.set()

    def _ensure_spotify_stopped(self, session) -> bool:
        """Pause Spotify and confirm the capture stream actually goes quiet.
        Retries once if the first pause didn't take. Checking silence (rather
        than trusting the pause call) prevents restoring Spotify to speakers
        while desktop playback is still running."""
        for _attempt in range(2):
            try:
                self._pause_fn()
            except Exception as exc:
                self.log(f"[spotify-capture] pause attempt error: {exc}")
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                try:
                    act = session.activity()
                    age = act.get("last_audio_age")
                    if age is None or age > 0.6:
                        return True
                except Exception:
                    break
                time.sleep(0.1)
        try:
            act = session.activity()
            age = act.get("last_audio_age")
            return age is None or age > 0.5
        except Exception:
            return False

    def _run_background_capture(self, track, sid: str) -> None:
        title = getattr(track, "title", "") or sid
        artist = getattr(track, "artist", "") or ""
        uri = getattr(track, "uri", None) or f"spotify:track:{sid}"
        expected = None
        try:
            if getattr(track, "duration", None) and float(track.duration) > 0:
                expected = float(track.duration)
        except Exception:
            expected = None
        if self._should_yield_background():
            return
        tmpdir = os.path.join(
            self.cache_root, f".tmp-{sid}-bg-{int(time.time() * 1000)}-{os.getpid()}"
        )
        raw48 = os.path.join(tmpdir, "raw48.wav")
        session = None
        playback_started = False
        prev_fg = _foreground_window()
        try:
            try:
                self._route_spotify_to_cable()
            except Exception as exc:
                self.log(f"[spotify-capture] background routing failed for '{title}': {exc}")
                self._bg_failed[sid] = time.time()
                return
            from vr.rt_audio_harness_demucs import find_vb_cable_input

            input_dev = find_vb_cable_input(preferred_host_name="Windows WASAPI")
            if input_dev is None:
                raise RuntimeError("CABLE Output capture device not found")
            os.makedirs(tmpdir, exist_ok=True)
            session = SpotifyCaptureSession(
                input_device=input_dev,
                output_device=None,
                record_path=raw48,
                monitor=False,
                log_fn=self.log,
            )
            session.start()
            with self._lock:
                if self._bg_active is not None:
                    self._bg_active["session"] = session
                    self._bg_active["expected_duration"] = expected
            if not self._start_uri_fn(uri):
                raise RuntimeError("could not start Spotify playback")
            playback_started = True
            self.log(
                f"[spotify-capture] background capturing '{title}' — {artist} "
                f"(silent via CABLE; monitor off)"
            )
            # Wait for actual audio onset (Spotify startup/loading latency).
            onset_deadline = time.monotonic() + 15.0
            started = False
            while time.monotonic() < onset_deadline:
                # os.startfile activates Spotify briefly; put the user's
                # previous window back immediately while waiting.
                _restore_foreground(prev_fg)
                if self._should_yield_background():
                    raise _BackgroundYield()
                if session.activity().get("audio_started"):
                    started = True
                    break
                time.sleep(0.1)
            _restore_foreground(prev_fg)
            if not started:
                raise RuntimeError("no audio detected from Spotify playback")
            wait_start = time.monotonic()
            hard_timeout = (expected + 30.0) if expected else 180.0
            while True:
                if self._should_yield_background():
                    raise _BackgroundYield()
                _restore_foreground(prev_fg)
                act = session.activity()
                elapsed = float(act.get("elapsed_since_start", 0.0) or 0.0)
                if expected:
                    # Pause slightly before the end to avoid Spotify autoplay
                    # rolling into the next recommendation track.
                    if elapsed >= max(0.5, expected - 0.15):
                        break
                else:
                    age = act.get("last_audio_age")
                    if age is not None and age > 2.0 and elapsed > 0.5:
                        break
                if time.monotonic() - wait_start >= hard_timeout:
                    break
                time.sleep(0.1)
            stopped = self._ensure_spotify_stopped(session)
            stats = session.stop()
            session = None
            with self._lock:
                if self._bg_active is not None:
                    self._bg_active["session"] = None
            _restore_foreground(prev_fg)
            if stopped:
                try:
                    self._restore_spotify()
                except Exception as exc:
                    self.log(f"[spotify-capture] restore routing error: {exc}")
            else:
                # Safety: never restore speakers while Spotify is still audible.
                self.log(
                    "[spotify-capture] WARNING: desktop Spotify did not pause; "
                    "keeping it routed to CABLE (silent)"
                )
            seconds = float(stats.get("seconds", 0.0) or 0.0)
            peak = float(stats.get("peak", 0.0) or 0.0)
            if seconds < MIN_RECORD_SEC or peak < MIN_PEAK:
                shutil.rmtree(tmpdir, ignore_errors=True)
                self._bg_failed[sid] = time.time()
                self.log(
                    f"[spotify-capture] background skipped '{title}': "
                    f"{seconds:.1f}s peak={peak:.4f}"
                )
                return
            job = {
                "track_id": sid,
                "title": title,
                "artist": artist,
                "uri": uri,
                "url": getattr(track, "url", "") or "",
                "duration": getattr(track, "duration", None),
                "expected_duration": expected,
                "background": True,
                "tmpdir": tmpdir,
                "raw48": raw48,
                "stats": {
                    "seconds": seconds,
                    "peak": peak,
                    "write_drops": stats.get("write_drops", 0),
                    "monitor_underflows": 0,
                    "write_error": stats.get("write_error"),
                },
                "reason": "background prefetch",
            }
            with self._lock:
                self._pending_tracks.add(sid)
            self._set_progress(sid, "Separator", None)
            self._jobs.put(job)
            self.log(
                f"[spotify-capture] background pulled '{title}': "
                f"{seconds:.1f}s — queued for separation"
            )
        except _BackgroundYield:
            stopped = True
            if session is not None and playback_started:
                try:
                    stopped = self._ensure_spotify_stopped(session)
                except Exception:
                    stopped = False
            if session is not None:
                try:
                    session.stop()
                except Exception:
                    pass
                session = None
            with self._lock:
                if self._bg_active is not None:
                    self._bg_active["session"] = None
            self._clear_progress(sid)
            if stopped:
                try:
                    self._restore_spotify()
                except Exception:
                    pass
            else:
                self.log(
                    "[spotify-capture] WARNING: desktop Spotify did not pause on yield; "
                    "keeping it routed to CABLE (silent)"
                )
            _restore_foreground(prev_fg)
            shutil.rmtree(tmpdir, ignore_errors=True)
            self.log(f"[spotify-capture] background yielded '{title}'")
        except Exception as exc:
            stopped = True
            if session is not None and playback_started:
                try:
                    stopped = self._ensure_spotify_stopped(session)
                except Exception:
                    stopped = False
            if session is not None:
                try:
                    session.stop()
                except Exception:
                    pass
                session = None
            with self._lock:
                if self._bg_active is not None:
                    self._bg_active["session"] = None
            self._clear_progress(sid)
            if stopped:
                try:
                    self._restore_spotify()
                except Exception:
                    pass
            else:
                self.log(
                    "[spotify-capture] WARNING: desktop Spotify did not pause after error; "
                    "keeping it routed to CABLE (silent)"
                )
            _restore_foreground(prev_fg)
            shutil.rmtree(tmpdir, ignore_errors=True)
            self._bg_failed[sid] = time.time()
            self.log(f"[spotify-capture] background capture failed for '{title}': {exc}")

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

    def _finalize_job(self, job: dict) -> None:
        tmpdir = job["tmpdir"]
        raw48 = job["raw48"]
        title = job.get("title") or job["track_id"]
        if not os.path.exists(raw48):
            shutil.rmtree(tmpdir, ignore_errors=True)
            raise RuntimeError(f"recording file missing: {raw48}")
        data, sr = sf.read(raw48, always_2d=True, dtype="float32")
        if data.shape[1] == 1:
            data = np.repeat(data, 2, axis=1)
        else:
            data = data[:, :2]
        if sr != CAPTURE_SR:
            raise RuntimeError(f"unexpected capture sample rate {sr}")

        # Trim digital silence / capture pre-roll (relative threshold, 0.1s pad).
        peak = float(np.max(np.abs(data))) if data.size else 0.0
        thr = max(1e-5, peak * 0.001)
        mag = np.max(np.abs(data), axis=1) if data.size else np.zeros(0)
        if mag.size and np.any(mag > thr):
            idx = np.where(mag > thr)[0]
            pad = int(CAPTURE_SR * 0.1)
            first = max(0, int(idx[0]) - pad)
            last = min(len(data), int(idx[-1]) + 1 + pad)
            if job.get("background") and job.get("expected_duration"):
                try:
                    exp_end = int(idx[0]) + int(round(float(job["expected_duration"]) * CAPTURE_SR))
                    last = min(last, min(len(data), exp_end + pad))
                except Exception:
                    pass
            data = data[first:last]

        from scipy.signal import resample_poly

        data44 = resample_poly(data.astype(np.float64), 147, 160, axis=0).astype(np.float32)
        seconds44 = len(data44) / float(MODEL_SR)
        if seconds44 < MIN_PROCESS_SEC:
            shutil.rmtree(tmpdir, ignore_errors=True)
            self.log(
                f"[spotify-capture] skipped '{title}': trimmed recording too short "
                f"({seconds44:.1f}s)"
            )
            return

        raw_path = os.path.join(tmpdir, "raw.wav")
        sf.write(raw_path, data44, MODEL_SR, subtype="FLOAT")
        try:
            os.remove(raw48)
        except Exception:
            pass

        # Lyrics phase 1: LLM metadata + Cohere ASR run BEFORE separation;
        # optional LLM ASR correction then continues on a background thread
        # while the separator runs.
        lyrics_state = None
        if self._lyrics_manager is not None:
            try:
                from models import Track

                _dur = None
                try:
                    if job.get("duration"):
                        _dur = float(job["duration"])
                except Exception:
                    _dur = None
                lyr_track = Track(
                    title=job.get("title", "") or title,
                    artist=job.get("artist", "") or "",
                    platform="spotify",
                    url=job.get("url", "") or "",
                    uri=job.get("uri", "") or "",
                    duration=_dur or float(seconds44),
                )
                self.log(f"[spotify-capture] lyrics: LRC + Cohere ASR for '{title}'")
                self._set_progress(job["track_id"], "Cohere ASR", None)
                lyrics_state = self._lyrics_manager.prepare_audio_lyrics(
                    lyr_track, tmpdir, raw_path, duration_hint=seconds44
                )
            except Exception as exc:
                self.log(f"[spotify-capture] lyrics prep failed for '{title}': {exc}")
                lyrics_state = None
        else:
            self.log("[spotify-capture] lyrics manager unavailable; caching without lyrics")

        try:
            parallel, batch = self._settings_provider()
            parallel = bool(parallel)
            batch = max(1, int(batch or 1))
        except Exception:
            parallel, batch = True, 1
        vocals_path = os.path.join(tmpdir, "vocals.wav")
        inst_path = os.path.join(tmpdir, "instrumental.wav")
        self._set_progress(job["track_id"], "Separator", None)
        self.log(
            f"[spotify-capture] separating '{title}' "
            f"({seconds44:.1f}s, parallel={parallel}, batch={batch})"
        )
        from backend.services.karaoke_sep import separate_file

        separate_file(
            raw_path,
            vocals_path,
            inst_path,
            parallel=parallel,
            batch_size=batch,
        )
        for p in (raw_path, vocals_path, inst_path):
            if not os.path.exists(p) or os.path.getsize(p) <= 0:
                raise RuntimeError(f"separator produced no {os.path.basename(p)}")

        # mpv display surface for lyrics: compact black 1280x720 video of
        # the captured audio duration.
        video_path = os.path.join(tmpdir, "video.mp4")
        video_ok = self._make_black_video(video_path, seconds44)

        # Lyrics phase 2: collect optional LLM correction (usually already
        # finished during separation), fetch LRCLIB, select/write assets.
        lyrics_meta = {}
        if lyrics_state is not None:
            try:
                self._set_progress(job["track_id"], "Lyrics", None)
                lyrics_meta = self._lyrics_manager.finish_audio_lyrics(
                    lyrics_state
                ) or {}
            except Exception as exc:
                self.log(f"[spotify-capture] lyrics failed for '{title}': {exc}")

        peak_amp = float(np.max(np.abs(data44))) if data44.size else 0.0
        meta = {
            "source": "spotify_cable_capture",
            "track_id": job["track_id"],
            "title": job.get("title", ""),
            "artist": job.get("artist", ""),
            "uri": job.get("uri", ""),
            "url": job.get("url", ""),
            "duration": job.get("duration"),
            "recorded_seconds": round(float(job["stats"].get("seconds", 0.0)), 3),
            "trimmed_seconds": round(float(seconds44), 3),
            "sample_rate": MODEL_SR,
            "channels": 2,
            "width": 1280,
            "video_height": 720,
            "video_available": bool(video_ok),
            "peak": round(float(job["stats"].get("peak", 0.0)), 5),
            "peak_amplitude": peak_amp,
            "separator": {"parallel": parallel, "batch_size": batch},
            "capture_stats": job.get("stats", {}),
            "processed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "cache_version": 2,
        }
        meta.update(lyrics_meta)
        with open(os.path.join(tmpdir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2, ensure_ascii=False)

        final_dir = self.cache_dir(job["track_id"])
        old_dir = None
        if os.path.exists(final_dir):
            old_dir = f"{final_dir}.old-{int(time.time() * 1000)}"
            try:
                os.replace(final_dir, old_dir)
            except Exception:
                shutil.rmtree(final_dir, ignore_errors=True)
                old_dir = None
        try:
            os.replace(tmpdir, final_dir)
        except Exception:
            if old_dir and os.path.exists(old_dir) and not os.path.exists(final_dir):
                try:
                    os.replace(old_dir, final_dir)
                except Exception:
                    pass
            raise
        if old_dir:
            shutil.rmtree(old_dir, ignore_errors=True)
        self.log(
            f"[spotify-capture] cached '{title}': {seconds44:.1f}s "
            f"raw+vocals+instrumental+video={bool(video_ok)} "
            f"lyrics={meta.get('selected_source', 'none')} -> {final_dir}"
        )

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
        try:
            names = os.listdir(self.cache_root)
        except Exception:
            return (0, 0)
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

    # ---------- lifecycle helpers ----------
    def wait_idle(self, timeout: float = 120.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._jobs.unfinished_tasks == 0 and not self._busy.is_set():
                return True
            time.sleep(0.05)
        return False

    def shutdown(self) -> None:
        try:
            self.stop_track(reason="shutdown", process=False, discard=True)
        except Exception:
            pass
        self._shutdown_flag.set()
        self._bg_preempt.set()
        self._bg_wake.set()
        self.wait_background_idle(timeout=3.0)
        if self._bg_thread and self._bg_thread.is_alive():
            self._bg_thread.join(timeout=3.0)
        try:
            self._jobs.put(None)
        except Exception:
            pass
        if self._worker and self._worker.is_alive():
            self._worker.join(timeout=2.0)
