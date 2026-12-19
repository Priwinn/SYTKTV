"""Stem separator interfaces and Demucs-backed separator."""

from typing import Optional, Tuple

import numpy as np


class StemSeparator:
    def separate(self, block: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        raise NotImplementedError


class DemucsVocalsInstSeparator(StemSeparator):
    """Real separator backend using repository Demucs models."""

    def __init__(
        self,
        model_name: str = "htdemucs",
        device: str = "cpu",
        segment_sec: Optional[float] = None,
        overlap: float = 0.25,
        loudness_match: bool = True,
        hop_sec: Optional[float] = None,
        samplerate: int = 48000,
    ) -> None:
        try:
            import torch
            from demucs.apply import apply_model
            from demucs.pretrained import get_model
        except Exception as exc:
            raise RuntimeError(
                "Unable to import Demucs runtime. Ensure torch and demucs dependencies are available."
            ) from exc

        self.torch = torch
        self.apply_model = apply_model
        self.device = torch.device(device)
        self.overlap = overlap
        self.loudness_match = bool(loudness_match)

        self.model = get_model(name=model_name)
        self.model.to(self.device)
        self.model.eval()

        if hasattr(self.model, "segment") and segment_sec is not None and segment_sec > 0:
            self.model.segment = float(segment_sec)

        # Streaming state (only used when hop_sec < segment_sec): each
        # call appends one hop; inference runs on the last full window
        # and only the center hop is emitted (see separate()).
        self._hop_samples = int(round(hop_sec * samplerate)) if hop_sec else None
        self._window_samples = int(round(segment_sec * samplerate)) if (hop_sec and segment_sec) else None
        self._in_buf = np.empty((0, 2), dtype=np.float32)
        self._out_buf_v = np.empty((0, 2), dtype=np.float32)
        self._out_buf_i = np.empty((0, 2), dtype=np.float32)
        self._primed = False

        self.sources = list(getattr(self.model, "sources", []))
        if "vocals" not in self.sources:
            raise RuntimeError(f"Demucs model '{model_name}' does not expose a 'vocals' source.")

        self.vocal_index = self.sources.index("vocals")
        self.inst_indices = [idx for idx in range(len(self.sources)) if idx != self.vocal_index]

    def reset_stream(self) -> None:
        self._in_buf = np.empty((0, 2), dtype=np.float32)
        self._out_buf_v = np.empty((0, 2), dtype=np.float32)
        self._out_buf_i = np.empty((0, 2), dtype=np.float32)
        self._primed = False

    def separate(self, block: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """Separate one block. In streaming mode (hop_sec set and block
        length == hop), blocks are buffered into segment-length windows
        and only the center hop of each window enters the output stream,
        so algorithmic latency is the lookahead ((window-hop)/2) instead
        of a full window — while every emitted sample keeps full-window
        context. Before the first window fills, emits silence (priming
        delay); the first window prepends a passthrough filler for the
        pre-center samples so the output timeline never duplicates or
        skips. Output is delayed by a constant (silence-priming) offset."""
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
                center_v = vocals[start : start + hop]
                center_i = instrumental[start : start + hop]
                if not self._primed:
                    # Filler: half-gain passthrough split across stems for the
                    # pre-center samples, so the emitted timeline starts at
                    # input sample 0 and mixed level stays ≈ input.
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

    def _separate_window(self, block: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        if block.ndim != 2:
            raise RuntimeError(f"Expected 2D block [samples, channels], got shape {block.shape}")

        mix = np.copy(block).astype(np.float32)
        tensor_mix = self.torch.from_numpy(mix.T).unsqueeze(0).to(self.device)

        with self.torch.no_grad():
            estimates = self.apply_model(
                self.model,
                tensor_mix,
                shifts=0,
                split=True,
                overlap=self.overlap,
                progress=False,
                device=self.device,
                num_workers=0,
            )

        vocals_t = estimates[:, self.vocal_index, :, :]
        if self.inst_indices:
            inst_t = estimates[:, self.inst_indices, :, :].sum(dim=1)
        else:
            inst_t = self.torch.zeros_like(vocals_t)

        vocals = vocals_t.squeeze(0).detach().cpu().numpy().T.astype(np.float32)
        instrumental = inst_t.squeeze(0).detach().cpu().numpy().T.astype(np.float32)

        if self.loudness_match:
            eps = 1e-8
            out_mix = vocals + instrumental
            in_rms = float(np.sqrt(np.mean(np.square(mix), dtype=np.float64)))
            out_rms = float(np.sqrt(np.mean(np.square(out_mix), dtype=np.float64)))
            if out_rms > eps and in_rms > eps:
                gain = float(np.clip(in_rms / out_rms, 0.5, 6.0))
                vocals *= gain
                instrumental *= gain

        vocals = np.clip(vocals, -1.0, 1.0).astype(np.float32)
        instrumental = np.clip(instrumental, -1.0, 1.0).astype(np.float32)
        return vocals, instrumental


def create_separator(
    separator_name: str,
    demucs_model: str,
    demucs_device: str,
    demucs_segment_sec: Optional[float],
    demucs_overlap: float,
    demucs_loudness_match: bool,
    demucs_hop_sec: Optional[float] = None,
) -> Optional[StemSeparator]:
    if separator_name == "none":
        return None
    if separator_name == "demucs-vocals-inst":
        return DemucsVocalsInstSeparator(
            model_name=demucs_model,
            device=demucs_device,
            segment_sec=demucs_segment_sec,
            overlap=demucs_overlap,
            loudness_match=demucs_loudness_match,
            hop_sec=demucs_hop_sec,
        )
    raise ValueError(f"Unknown separator: {separator_name}")
