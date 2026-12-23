"""Compatibility facade for the Spotify-only capture/preprocess path.

Routes only Spotify.exe to CABLE Input (per-app routing, system default
stays on the speakers), captures CABLE Output at 48 kHz stereo, monitors
it to the speakers while recording, then resamples/trims the recording
to 44.1 kHz and runs the karaoke separator, LRCLIB + Cohere ASR lyrics
and a black mpv display video in a background worker. The finished
stems/lyrics/video/meta are cached under data/spotify_cache/<track_id>/
(the raw recording is deleted once separation and ASR are done).

Implementation lives in :mod:`backend.services.spotify` submodules:
``capture_manager``, ``cache``, ``routing``, ``foreground``, ``background``,
``finalize``, ``session``, ``desktop_audio`` and ``constants``.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
import time
from typing import Callable, Optional

import numpy as np
import soundfile as sf

from backend.services import app_audio
from backend.services.lyrics_render import _render_entry_play_subs
from backend.services.media_ids import spotify_track_id
from backend.services.spotify.capture_manager import SpotifyCaptureManager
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
    "SpotifyCaptureManager",
    "SpotifyCaptureSession",
    "_BackgroundYield",
    "_SENTINEL",
    "_foreground_window",
    "_is_spotify_window",
    "_pause_spotify_playback",
    "_render_entry_play_subs",
    "_restore_foreground",
    "_spotify_window_handles",
    "_start_spotify_uri",
    "app_audio",
    "resolve_speaker_output_index",
    "spotify_external_playing",
    "spotify_track_id",
]
