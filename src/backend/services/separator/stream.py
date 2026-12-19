"""Streaming live karaoke separator."""

import numpy as np

from ._compat import resolve_facade_hook
from .coordination import _mark_live_activity
from .weights import _load_model


class KaraokeStreamSeparator:
    """Streaming live separator around the karaoke `bs` model (replaces
    Demucs in the live VR path). Same center-emit streaming protocol as
    the old DemucsVocalsInstSeparator:
    - harness blocks are hop-sized at 48 kHz (1.0 s window / 0.25 s hop),
    - a full window is resampled 48k -> 44.1k for the model,
    - the model's lead stem is resampled back to 48 kHz,
    - instrumental = mix - lead (exact unity reconstruction),
    - only the center hop is emitted; first window prepends half-gain
      raw filler so the output timeline starts at input sample 0."""

    def __init__(self, model_name="bs", samplerate=48000, window_sec=1.0, hop_sec=0.25):
        self.model_name = model_name
        self.samplerate = int(samplerate)
        self.window_sec = float(window_sec)
        self.hop_sec = float(hop_sec)
        load_model = resolve_facade_hook("_load_model", _load_model)
        self.model, self.device, self._chunk = load_model(model_name)
        self._hop_samples = int(round(self.hop_sec * self.samplerate))
        self._window_samples = int(round(self.window_sec * self.samplerate))
        self._in_buf = np.empty((0, 2), dtype=np.float32)
        self._out_buf_v = np.empty((0, 2), dtype=np.float32)
        self._out_buf_i = np.empty((0, 2), dtype=np.float32)
        self._primed = False

    def reset_stream(self) -> None:
        self._in_buf = np.empty((0, 2), dtype=np.float32)
        self._out_buf_v = np.empty((0, 2), dtype=np.float32)
        self._out_buf_i = np.empty((0, 2), dtype=np.float32)
        self._primed = False

    def separate(self, block):
        # Mark both before and after each hop: the start mark stops
        # background work while inference runs; the end mark keeps the
        # grace window fresh even if a cold hop took a while.
        mark_live_activity = resolve_facade_hook("_mark_live_activity", _mark_live_activity)
        mark_live_activity()
        try:
            return self._separate(block)
        finally:
            mark_live_activity()

    def _separate(self, block):
        if block.ndim != 2:
            raise RuntimeError(f"Expected 2D block [samples, channels], got shape {block.shape}")
        if self._hop_samples and self._window_samples and len(block) == self._hop_samples:
            if len(self._in_buf):
                self._in_buf = np.concatenate([self._in_buf, block])
            else:
                self._in_buf = np.array(block, copy=True)
            hop = self._hop_samples
            while len(self._in_buf) >= self._window_samples:
                window = self._in_buf[: self._window_samples]
                vocals, instrumental = self._separate_window(window)
                start = (self._window_samples - hop) // 2
                center_v = vocals[start:start + hop]
                center_i = instrumental[start:start + hop]
                if not self._primed:
                    filler = window[:start].astype(np.float32) * 0.5
                    self._out_buf_v = np.concatenate([filler, center_v])
                    self._out_buf_i = np.concatenate([filler.copy(), center_i])
                    self._primed = True
                else:
                    self._out_buf_v = np.concatenate([self._out_buf_v, center_v])
                    self._out_buf_i = np.concatenate([self._out_buf_i, center_i])
                self._in_buf = self._in_buf[hop:]
            if len(self._out_buf_v) >= hop:
                out_v = np.array(self._out_buf_v[:hop], copy=True)
                out_i = np.array(self._out_buf_i[:hop], copy=True)
                self._out_buf_v = self._out_buf_v[hop:]
                self._out_buf_i = self._out_buf_i[hop:]
                return out_v, out_i
            zeros = np.zeros((hop, block.shape[1]), dtype=np.float32)
            return zeros, zeros.copy()
        return self._separate_window(block)

    def _separate_window(self, window):
        import torch
        from scipy.signal import resample_poly

        x = np.asarray(window, dtype=np.float32)  # [n, 2] at self.samplerate
        n = x.shape[0]
        if self.samplerate != 44100:
            from math import gcd

            g = gcd(44100, self.samplerate)
            up_in, down_in = 44100 // g, self.samplerate // g
            x44 = resample_poly(x.astype(np.float64), up_in, down_in, axis=0).astype(np.float32)
        else:
            x44 = x
        t = torch.from_numpy(np.ascontiguousarray(x44.T))[None].to(self.device)
        with torch.no_grad(), torch.autocast(
            "cuda", dtype=torch.float16, enabled=(self.device == "cuda")
        ):
            out = self.model(t)
        if isinstance(out, (tuple, list)):
            out = out[0]
        arr = out.float().cpu().numpy()  # [1, nstems, ch, T]
        if arr.ndim == 4:
            stem = arr[0, 0]  # [ch, T]
        elif arr.ndim == 3:
            stem = arr[0]  # [ch, T]
        else:
            stem = arr
        lead44 = stem.T.astype(np.float32)  # [T, 2]
        T = x44.shape[0]
        if lead44.shape[0] < T:
            lead44 = np.pad(lead44, ((0, T - lead44.shape[0]), (0, 0)))
        elif lead44.shape[0] > T:
            lead44 = lead44[:T]
        if self.samplerate != 44100:
            from math import gcd

            g = gcd(44100, self.samplerate)
            up_out, down_out = self.samplerate // g, 44100 // g
            lead = resample_poly(lead44.astype(np.float64), up_out, down_out, axis=0).astype(np.float32)
        else:
            lead = lead44
        if lead.shape[0] < n:
            lead = np.pad(lead, ((0, n - lead.shape[0]), (0, 0)))
        elif lead.shape[0] > n:
            lead = lead[:n]
        inst = (x - lead).astype(np.float32)
        return lead.astype(np.float32), inst
