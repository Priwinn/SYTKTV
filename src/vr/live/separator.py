"""Live stem separator interface and karaoke separator factory."""

from typing import Optional, Tuple

import numpy as np


class StemSeparator:
    def separate(self, block: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        raise NotImplementedError


def create_separator(
    separator_name: str = "bs",
    samplerate: int = 48000,
    window_sec: float = 1.0,
    hop_sec: float = 0.25,
) -> Optional[StemSeparator]:
    """Create the live karaoke separator, or None when disabled.

    ``separator_name`` is a karaoke model name (default ``bs``) or ``none``.
    """
    name = str(separator_name or "bs").strip().lower()
    if name in ("none", "off"):
        return None
    if name not in ("bs", "anvuew", "gabox", "mel"):
        raise ValueError(f"Unknown live VR separator: {separator_name}")
    from backend.services.karaoke_sep import KaraokeStreamSeparator

    return KaraokeStreamSeparator(
        model_name=name,
        samplerate=samplerate,
        window_sec=window_sec,
        hop_sec=hop_sec,
    )
