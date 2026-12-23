"""Shared constants and signals for Spotify capture."""

from __future__ import annotations

CAPTURE_SR = 48000
MODEL_SR = 44100
CHANNELS = 2
DEFAULT_BLOCKSIZE = 4800  # 100 ms
MIN_RECORD_SEC = 3.0
MIN_PROCESS_SEC = 2.0
MIN_PEAK = 1e-4
# A capture whose length differs from the track duration by more than
# max(SEC, FRACTION * duration) is incomplete (skipped) or damaged (paused or
# rewound). The margin allows for trimmed silence at the start and end.
LENGTH_TOLERANCE_SEC = 10.0
LENGTH_TOLERANCE_FRACTION = 0.07
# Background captures of a track rejected on length this often are not retried
# again this session (long real silence at its edges would reject every one).
MAX_BG_LENGTH_REJECTS = 2
_SENTINEL = object()


class _BackgroundYield(Exception):
    """Raised inside background capture when foreground work needs Spotify."""
