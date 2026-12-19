"""Shared constants and signals for Spotify capture."""

from __future__ import annotations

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
