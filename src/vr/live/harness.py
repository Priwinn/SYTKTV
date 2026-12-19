"""Live WASAPI loopback capture/mix/playback harness."""

import queue
import threading
import time
from collections import deque
from typing import Optional

import numpy as np
import sounddevice as sd

from .devices import DeviceRef, create_wasapi_input_settings
from .mix import Stats, StemMixController
from .separator import StemSeparator


def _resolve_create_wasapi_input_settings():
    # Preserve legacy monkeypatching through the facade module when loaded.
    import sys

    facade = sys.modules.get("vr.rt_audio_harness_demucs")
    if facade is not None:
        fn = getattr(facade, "create_wasapi_input_settings", None)
        if fn is not None:
            return fn
    return create_wasapi_input_settings


class LiveLoopbackHarness:
    def __init__(
        self,
        samplerate: int,
        channels: int,
        blocksize: int,
        latency_buffers: int,
        gain: float,
        input_device: DeviceRef,
        output_device: DeviceRef,
        separator: Optional[StemSeparator],
        mix_controller: Optional[StemMixController] = None,
        bypass_high_watermark: int = 6,
        bypass_low_watermark: int = 3,
        bypass_enabled: bool = True,
        output_delay_sec: float = 0.0,
    ) -> None:
        self.samplerate = samplerate
        self.channels = channels
        self.blocksize = blocksize
        self.gain = gain
        self.input_device = input_device
        self.output_device = output_device
        self.capture_queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=max(2, latency_buffers))
        # Global output delay: playback holds blocks until this many are
        # buffered, so lyric display can align to heard audio with
        # lookahead. Queue must be able to hold it.
        self._delay_blocks = int(round(float(output_delay_sec) * samplerate / blocksize)) if blocksize > 0 else 0
        self.playback_queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=max(2, latency_buffers, self._delay_blocks + 1))
        self.stats = Stats(started_at=time.perf_counter())
        self.stop_event = threading.Event()
        self.separator = separator
        self.separator_enabled = self.separator is not None
        self.mix_controller = mix_controller or StemMixController(vocal_mix=0.2)
        self.processor_thread: Optional[threading.Thread] = None
        self.processor_bypass_active = False
        self.bypass_enabled = bypass_enabled
        self.bypass_high_watermark = max(2, bypass_high_watermark)
        self.bypass_low_watermark = max(0, min(bypass_low_watermark, self.bypass_high_watermark - 1))
        # 5ms crossfade between consecutive *processed* blocks hides
        # segment-boundary clicks. Passthrough blocks are contiguous
        # original audio and must never be blended (would smear the
        # previous block's tail into the current head).
        self._crossfade_samples = int(samplerate * 0.005)
        self._prev_out_tail: Optional[np.ndarray] = None
        if self._crossfade_samples > 0:
            self._fade_ramp = np.linspace(0.0, 1.0, self._crossfade_samples, dtype=np.float32)[:, None]
        else:
            self._fade_ramp = None
        # Alignment delay for passthrough/bypass paths, in blocks: the
        # streaming separator's priming lag (window/hop - 1 hops of
        # silence). Raw blocks are delayed by this much so switching
        # between processed and passthrough audio never jumps the timeline.
        _win = getattr(separator, "_window_samples", None)
        _hop = getattr(separator, "_hop_samples", None)
        self._align_delay_hops = int(_win // _hop - 1) if (_win and _hop) else 0
        self._raw_delay: deque = deque()

    def _enqueue_latest(self, q: queue.Queue[np.ndarray], block: np.ndarray) -> None:
        if q.full():
            try:
                q.get_nowait()
                self.stats.dropped_blocks += 1
            except queue.Empty:
                pass

        try:
            q.put_nowait(block)
        except queue.Full:
            self.stats.dropped_blocks += 1

    def _capture_callback(self, indata: np.ndarray, _frames: int, _time_info, status: sd.CallbackFlags) -> None:
        if status:
            print(f"[capture] status: {status}", flush=True)

        block = np.copy(indata)
        self.stats.captured_blocks += 1
        current_peak = float(np.max(np.abs(block))) if block.size else 0.0
        if current_peak > self.stats.input_peak:
            self.stats.input_peak = current_peak

        if self.separator_enabled:
            self._enqueue_latest(self.capture_queue, block)
        else:
            self._enqueue_latest(self.playback_queue, block)

        depth = self.capture_queue.qsize() + self.playback_queue.qsize()
        if depth > self.stats.max_queue_depth:
            self.stats.max_queue_depth = depth

    def _processor_loop(self) -> None:
        prev_processing_active = True
        while not self.stop_event.is_set() or not self.capture_queue.empty():
            try:
                block = self.capture_queue.get(timeout=0.05)
            except queue.Empty:
                continue

            # Feed the alignment delay line every block; pop the raw block
            # whose timeline matches the processed path's constant lag.
            self._raw_delay.append(block)
            aligned_raw = self._raw_delay.popleft() if len(self._raw_delay) > self._align_delay_hops else None

            in_depth = self.capture_queue.qsize()
            if self.bypass_enabled:
                if self.processor_bypass_active and in_depth <= self.bypass_low_watermark:
                    self.processor_bypass_active = False
                elif (not self.processor_bypass_active) and in_depth >= self.bypass_high_watermark:
                    self.processor_bypass_active = True
            else:
                self.processor_bypass_active = False

            out_block = block
            slider_passthrough_active = self.mix_controller.get_vocal_mix() >= 0.999

            # Stateful (streaming) separators must be reset when processing
            # toggles off/on, or their input buffer desyncs from the stream.
            processing_active = not (self.processor_bypass_active or slider_passthrough_active)
            if processing_active != prev_processing_active:
                reset_stream = getattr(self.separator, "reset_stream", None)
                if callable(reset_stream):
                    reset_stream()
                prev_processing_active = processing_active

            is_passthrough = self.processor_bypass_active or slider_passthrough_active
            used_aligned_raw = False
            if is_passthrough:
                self.stats.bypass_blocks += 1
                out_block = aligned_raw if aligned_raw is not None else np.zeros_like(block)
            else:
                started = time.perf_counter()
                try:
                    if self.separator is not None:
                        vocals, instrumental = self.separator.separate(block)
                        v_peak = float(np.max(np.abs(vocals))) if vocals.size else 0.0
                        i_peak = float(np.max(np.abs(instrumental))) if instrumental.size else 0.0
                        if v_peak > self.stats.vocals_peak:
                            self.stats.vocals_peak = v_peak
                        if i_peak > self.stats.instrumental_peak:
                            self.stats.instrumental_peak = i_peak

                        vocal_gain, instrumental_gain = self.mix_controller.get_gains()
                        out_block = np.clip(
                            vocals * vocal_gain + instrumental * instrumental_gain,
                            -1.0,
                            1.0,
                        ).astype(np.float32)
                        # While a streaming separator is priming (silent
                        # outputs), emit the aligned raw block instead so
                        # the timeline has no hole at activation.
                        if not getattr(self.separator, "_primed", True) and aligned_raw is not None:
                            out_block = aligned_raw
                            used_aligned_raw = True
                except Exception as exc:
                    self.stats.processor_errors += 1
                    self.processor_bypass_active = True
                    out_block = aligned_raw if aligned_raw is not None else np.zeros_like(block)
                    used_aligned_raw = aligned_raw is not None
                    print(f"[processor] error: {exc}", flush=True)

                elapsed_ms = (time.perf_counter() - started) * 1000.0
                self.stats.processed_blocks += 1
                self.stats.processor_process_ms_total += elapsed_ms
                if elapsed_ms > self.stats.processor_process_ms_peak:
                    self.stats.processor_process_ms_peak = elapsed_ms

            if out_block.dtype != np.float32:
                out_block = out_block.astype(np.float32)

            fade = self._crossfade_samples
            if not is_passthrough and not used_aligned_raw and fade > 0 and self._fade_ramp is not None and len(out_block) > fade:
                if self._prev_out_tail is not None and self._prev_out_tail.shape == (fade, out_block.shape[1]):
                    out_block = out_block.copy()
                    ramp = self._fade_ramp
                    out_block[:fade] = out_block[:fade] * ramp + self._prev_out_tail * (1.0 - ramp)
                self._prev_out_tail = np.array(out_block[-fade:], copy=True)
            else:
                self._prev_out_tail = None

            self._enqueue_latest(self.playback_queue, out_block)

    def _playback_callback(self, outdata: np.ndarray, frames: int, _time_info, status: sd.CallbackFlags) -> None:
        if status:
            print(f"[playback] status: {status}", flush=True)

        if self._delay_blocks and self.playback_queue.qsize() < self._delay_blocks:
            outdata.fill(0)
            return

        try:
            block = self.playback_queue.get_nowait()
        except queue.Empty:
            outdata.fill(0)
            self.stats.underflow_blocks += 1
            return

        if block.shape[0] != frames:
            outdata.fill(0)
            copy_frames = min(block.shape[0], frames)
            outdata[:copy_frames] = block[:copy_frames]
            self.stats.underflow_blocks += 1
            output_peak = float(np.max(np.abs(outdata))) if outdata.size else 0.0
            if output_peak > self.stats.output_peak:
                self.stats.output_peak = output_peak
            self.stats.played_blocks += 1
            return

        if self.gain != 1.0:
            outdata[:] = np.clip(block * self.gain, -1.0, 1.0)
        else:
            outdata[:] = block

        self.stats.played_blocks += 1
        output_peak = float(np.max(np.abs(outdata))) if outdata.size else 0.0
        if output_peak > self.stats.output_peak:
            self.stats.output_peak = output_peak

    def run(self, duration: float, verbose_interval: float) -> None:
        if self.separator_enabled:
            self.processor_thread = threading.Thread(target=self._processor_loop, daemon=True)
            self.processor_thread.start()

        input_kwargs = {
            "samplerate": self.samplerate,
            "device": self.input_device,
            "channels": self.channels,
            "blocksize": self.blocksize,
            "dtype": "float32",
            "callback": self._capture_callback,
        }

        extra_settings = _resolve_create_wasapi_input_settings()()
        if extra_settings is not None:
            input_kwargs["extra_settings"] = extra_settings

        try:
            with sd.InputStream(**input_kwargs), sd.OutputStream(
                samplerate=self.samplerate,
                device=self.output_device,
                channels=self.channels,
                blocksize=self.blocksize,
                dtype="float32",
                callback=self._playback_callback,
            ):
                self._monitor_loop(duration=duration, verbose_interval=verbose_interval)
        finally:
            self.stop_event.set()
            if self.processor_thread is not None:
                self.processor_thread.join(timeout=1.0)

    def _monitor_loop(self, duration: float, verbose_interval: float) -> None:
        next_log = time.perf_counter() + verbose_interval
        started = time.perf_counter()

        while not self.stop_event.is_set():
            now = time.perf_counter()
            if duration > 0 and now - started >= duration:
                break

            if now >= next_log:
                print(self.format_runtime_stats(), flush=True)
                next_log = now + verbose_interval

            time.sleep(0.05)

    def format_runtime_stats(self) -> str:
        cap_depth = self.capture_queue.qsize()
        play_depth = self.playback_queue.qsize()
        q_depth = cap_depth + play_depth
        est_latency_ms = (q_depth * self.blocksize / self.samplerate) * 1000.0
        avg_process_ms = (
            self.stats.processor_process_ms_total / self.stats.processed_blocks
            if self.stats.processed_blocks
            else 0.0
        )

        processor_segment = ""
        if self.separator_enabled:
            vocal_gain, instrumental_gain = self.mix_controller.get_gains()
            total_mix_blocks = self.stats.processed_blocks + self.stats.bypass_blocks
            bypass_ratio = (self.stats.bypass_blocks / total_mix_blocks) if total_mix_blocks else 0.0
            bypass_note = ""
            if bypass_ratio >= 0.5:
                bypass_note = " [mix-limited: high bypass]"
            processor_segment = (
                f", proc={self.stats.processed_blocks}, bypass={self.stats.bypass_blocks}, "
                f"proc_err={self.stats.processor_errors}, proc_avg_ms={avg_process_ms:.2f}, "
                f"proc_peak_ms={self.stats.processor_process_ms_peak:.2f}, bypass_active={self.processor_bypass_active}, "
                f"bypass_pct={bypass_ratio * 100.0:.1f}%{bypass_note}, "
                f"voc_gain={vocal_gain:.2f}, inst_gain={instrumental_gain:.2f}, "
                f"voc_peak={self.stats.vocals_peak:.4f}, inst_peak={self.stats.instrumental_peak:.4f}"
            )

        return (
            f"[live] q={q_depth} blocks (capture={cap_depth}, playback={play_depth}), "
            f"est_buffer_latency={est_latency_ms:.1f} ms, "
            f"captured={self.stats.captured_blocks}, played={self.stats.played_blocks}, "
            f"drop={self.stats.dropped_blocks}, underflow={self.stats.underflow_blocks}, "
            f"in_peak={self.stats.input_peak:.4f}, out_peak={self.stats.output_peak:.4f}"
            f"{processor_segment}"
        )

    def summary(self) -> str:
        elapsed = time.perf_counter() - self.stats.started_at
        cap_depth = self.capture_queue.qsize()
        play_depth = self.playback_queue.qsize()
        q_depth = cap_depth + play_depth
        est_latency_ms = (q_depth * self.blocksize / self.samplerate) * 1000.0
        peak_latency_ms = (self.stats.max_queue_depth * self.blocksize / self.samplerate) * 1000.0
        avg_process_ms = (
            self.stats.processor_process_ms_total / self.stats.processed_blocks
            if self.stats.processed_blocks
            else 0.0
        )

        processor_lines = []
        if self.separator_enabled:
            vocal_gain, instrumental_gain = self.mix_controller.get_gains()
            total_mix_blocks = self.stats.processed_blocks + self.stats.bypass_blocks
            bypass_ratio = (self.stats.bypass_blocks / total_mix_blocks) if total_mix_blocks else 0.0
            processor_lines = [
                f"processor_processed_blocks: {self.stats.processed_blocks}",
                f"processor_bypass_blocks: {self.stats.bypass_blocks}",
                f"processor_bypass_pct: {bypass_ratio * 100.0:.1f}%",
                f"processor_errors: {self.stats.processor_errors}",
                f"processor_avg_ms: {avg_process_ms:.2f}",
                f"processor_peak_ms: {self.stats.processor_process_ms_peak:.2f}",
                f"processor_bypass_active_end: {self.processor_bypass_active}",
                f"bypass_high_watermark: {self.bypass_high_watermark}",
                f"bypass_low_watermark: {self.bypass_low_watermark}",
                f"vocal_gain_end: {vocal_gain:.2f}",
                f"instrumental_gain_end: {instrumental_gain:.2f}",
                f"vocals_peak: {self.stats.vocals_peak:.4f}",
                f"instrumental_peak: {self.stats.instrumental_peak:.4f}",
            ]

        return "\n".join(
            [
                "===== Live Harness Summary =====",
                f"elapsed_s: {elapsed:.2f}",
                f"samplerate: {self.samplerate}",
                f"channels: {self.channels}",
                f"blocksize: {self.blocksize}",
                f"captured_blocks: {self.stats.captured_blocks}",
                f"played_blocks: {self.stats.played_blocks}",
                f"dropped_blocks: {self.stats.dropped_blocks}",
                f"underflow_blocks: {self.stats.underflow_blocks}",
                f"max_queue_depth: {self.stats.max_queue_depth}",
                f"capture_queue_depth_end: {cap_depth}",
                f"playback_queue_depth_end: {play_depth}",
                f"input_peak: {self.stats.input_peak:.4f}",
                f"output_peak: {self.stats.output_peak:.4f}",
                f"estimated_buffer_latency_ms_now: {est_latency_ms:.1f}",
                f"estimated_buffer_latency_ms_peak: {peak_latency_ms:.1f}",
                *processor_lines,
                "================================",
            ]
        )
