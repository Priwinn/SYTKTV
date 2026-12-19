"""sounddevice stem-bus engine for vocal/instrumental mixes."""

import threading
import time

import numpy as np
import soundfile as sf
import sounddevice as sd


class StemEngine:
    """Streams vocals/instrumental stems mixed by StemMixController gains."""

    def __init__(self, controller, vocals_path, inst_path, output_device=None,
                 loudness_scale=1.0, ref_peak=None):
        # Final gain = pre_gain (peak-matched to the original unity mix at
        # the current slider position) x loudness_scale (cache mean peak
        # matching). No fixed master headroom.
        self.loudness_scale = float(loudness_scale)
        self._pre_gain = 1.0
        self._ref_peak = float(ref_peak) if ref_peak else None
        self._watch_stop = threading.Event()
        self._watcher = None
        self.controller = controller
        voc, self.sr = sf.read(vocals_path, always_2d=True, dtype="float32")
        inst, sr2 = sf.read(inst_path, always_2d=True, dtype="float32")
        if sr2 != self.sr:
            raise ValueError(f"stem sample rates differ: {self.sr} vs {sr2}")
        n = min(len(voc), len(inst))
        self.voc = np.ascontiguousarray(voc[:n])
        self.inst = np.ascontiguousarray(inst[:n])
        self.n = n
        self.duration = n / self.sr
        self._pos = 0.0  # fractional sample position (audio-thread owned)
        self._pending_seek = None
        self._fade_left = 0
        self.rate = 1.0
        self.playing = False
        self.eof = False
        self.output_device = output_device
        self.stream = None

    def seek(self, t_sec):
        self._pending_seek = float(t_sec) * self.sr
        self.rate = 1.0
        self.eof = False

    def time(self):
        if self._pending_seek is not None:
            return self._pending_seek / self.sr
        return self._pos / self.sr

    def _mix_peak(self, gv, gi):
        peak = 0.0
        step = 1 << 20
        for s in range(0, self.n, step):
            mix = self.voc[s:s + step] * gv + self.inst[s:s + step] * gi
            if mix.size:
                peak = max(peak, float(abs(mix).max()))
        return peak

    def _compute_pre_gain(self, gv, gi):
        """Scale so this mix position's peak matches the original
        unity-mix peak (before cache loudness scaling)."""
        ref = self._ref_peak
        if ref is None:
            ref = self._mix_peak(1.0, 1.0)
            self._ref_peak = ref
        peak = self._mix_peak(gv, gi)
        if peak <= 1e-9 or not ref:
            return 1.0
        return max(0.25, min(4.0, ref / peak))

    def _norm_watcher(self):
        last = None
        while not self._watch_stop.is_set():
            try:
                gv, gi = self.controller.get_gains()
                if last is None or abs(gv - last[0]) > 0.005 or abs(gi - last[1]) > 0.005:
                    self._pre_gain = self._compute_pre_gain(gv, gi)
                    last = (gv, gi)
            except Exception:
                pass
            time.sleep(0.1)

    def start(self):
        # Initial pre-gain from the current slider position, then watch
        # for slider moves (recompute off the audio thread).
        try:
            gv0, gi0 = self.controller.get_gains()
            self._pre_gain = self._compute_pre_gain(gv0, gi0)
        except Exception:
            self._pre_gain = 1.0
        self._watch_stop.clear()
        self._watcher = threading.Thread(
            target=self._norm_watcher, daemon=True, name="stem-norm-watch"
        )
        self._watcher.start()
        # Some endpoints reject the stem sample rate; fall back to the
        # device default rate (callback advances by the sr ratio).
        device_candidates = []
        if self.output_device is not None:
            device_candidates.append(self.output_device)
        device_candidates.append(None)
        last_error = None
        for dev in device_candidates:
            rates = [self.sr]
            try:
                if dev is not None:
                    default_sr = int(sd.query_devices(dev)["default_samplerate"])
                else:
                    default_sr = int(sd.query_default_device(kind="output")["default_samplerate"])
                if default_sr and default_sr not in rates:
                    rates.append(default_sr)
            except Exception:
                pass
            for sr_try in rates:
                kwargs = dict(
                    samplerate=sr_try, channels=2, callback=self._cb,
                    blocksize=1024, latency="high",
                )
                if dev is not None:
                    kwargs["device"] = dev
                try:
                    stream = sd.OutputStream(**kwargs)
                    stream.start()
                except Exception as e:  # PortAudioError: try next combo
                    last_error = e
                    continue
                self.stream = stream
                # Stem samples consumed per output frame at rate 1.0.
                self._out_ratio = float(self.sr) / float(sr_try)
                return
        raise RuntimeError(f"could not open stem output stream: {last_error}")

    def stop(self):
        self._watch_stop.set()
        if self.stream:
            try:
                self.stream.stop()
            except Exception:
                pass
            try:
                self.stream.close()
            except Exception:
                pass
            self.stream = None

    def _cb(self, outdata, frames, time_info, status):
        if not self.playing:
            outdata[:] = 0
            return
        if self._pending_seek is not None:
            self._pos = min(max(self._pending_seek, 0.0), float(self.n - 1))
            self._pending_seek = None
            self._fade_left = int(0.02 * self.sr)  # 20ms anti-click fade
        step = frames * self.rate * getattr(self, "_out_ratio", 1.0)
        end = self._pos + step
        if end >= self.n - 2:
            self.eof = True
        idx = self._pos + np.arange(frames, dtype=np.float64) * (self.rate * getattr(self, "_out_ratio", 1.0))
        i0 = np.floor(idx).astype(np.int64)
        frac = (idx - i0).astype(np.float32)[:, None]
        i0c = np.clip(i0, 0, self.n - 2)
        gv, gi = self.controller.get_gains()
        v = self.voc[i0c] * (1.0 - frac) + self.voc[i0c + 1] * frac
        i = self.inst[i0c] * (1.0 - frac) + self.inst[i0c + 1] * frac
        out = (v * gv + i * gi) * (self._pre_gain * self.loudness_scale)
        valid = (idx <= self.n - 2)[:, None]
        out = np.where(valid, out, 0.0).astype(np.float32)
        if self._fade_left > 0:
            f = min(frames, self._fade_left)
            if self._fade_left <= frames:
                ramp = (np.arange(f, dtype=np.float32) / max(1, f))[:, None]
            else:
                ramp = (np.arange(frames, dtype=np.float32) / float(self._fade_left))[:, None]
            out[:f] *= ramp
            self._fade_left -= f
        outdata[:] = np.clip(out, -1.0, 1.0)
        self._pos = end
