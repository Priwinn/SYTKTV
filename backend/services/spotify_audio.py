"""Compatibility facade for Spotify desktop audio and CABLE capture session.

Implementation lives in :mod:`backend.services.spotify.constants`,
:mod:`backend.services.spotify.session`,
:mod:`backend.services.spotify.desktop_audio` and
:mod:`backend.platform.windows.windowing`.
"""

from __future__ import annotations

import os
import queue
import subprocess
import threading
import time
from collections import deque
from typing import Callable, Optional

import numpy as np
import soundfile as sf

from backend.services import app_audio
from backend.services.spotify.constants import (
    CAPTURE_SR,
    CHANNELS,
    DEFAULT_BLOCKSIZE,
    MIN_PEAK,
    MIN_PROCESS_SEC,
    MIN_RECORD_SEC,
    MODEL_SR,
    _BackgroundYield,
    _SENTINEL,
)
from backend.services.spotify.desktop_audio import (
    _foreground_window,
    _is_spotify_window,
    _pause_spotify_playback,
    _restore_foreground,
    _spotify_window_handles,
    _start_spotify_uri,
    resolve_speaker_output_index,
    spotify_external_playing,
)
from backend.services.spotify.session import SpotifyCaptureSession

__all__ = [
    "CAPTURE_SR",
    "CHANNELS",
    "DEFAULT_BLOCKSIZE",
    "MIN_PEAK",
    "MIN_PROCESS_SEC",
    "MIN_RECORD_SEC",
    "MODEL_SR",
    "SpotifyCaptureSession",
    "_BackgroundYield",
    "_SENTINEL",
    "_foreground_window",
    "_is_spotify_window",
    "_pause_spotify_playback",
    "_restore_foreground",
    "_spotify_window_handles",
    "_start_spotify_uri",
    "app_audio",
    "resolve_speaker_output_index",
    "spotify_external_playing",
]
