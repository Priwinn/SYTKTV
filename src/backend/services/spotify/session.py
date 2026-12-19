"""Spotify CABLE capture session."""

from __future__ import annotations

import queue
import threading
import time
from collections import deque
from typing import Callable, Optional

import numpy as np
import soundfile as sf

from backend.services.spotify.constants import (
    CAPTURE_SR,
    CHANNELS,
    DEFAULT_BLOCKSIZE,
    _SENTINEL,
)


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
