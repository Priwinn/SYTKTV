"""YouTube preprocess cache: download video + stems + LRCLIB/ASR subs.

Compatibility facade for the former single-module ``preprocess.py``. The
implementation is split into cohesive submodules while preserving the
public and monkeypatchable names importable from
``backend.services.preprocess``.

Tracks are processed by a background worker strictly in current queue
order (re-read every iteration), so GUI reordering/shuffling is honored
for the next pick. Processed entries live under
``data/preprocess_cache/<video_id>/``; eviction (oldest last-played
first) runs after playback ends and after each successful preprocess
when the cache exceeds the configured size limit.

The bgutil POT server (needed for full-length YouTube downloads) is
managed here: reused if already responding on 127.0.0.1:4416, otherwise
spawned lazily from ``tools/bgutil-pot-provider/server`` via Deno and
owned by this process. On Windows the owned server is placed in a Job
Object with kill-on-close, so Windows ends it when the app exits for any
reason, including ``os._exit`` or a crash. This is best effort (a failure
is logged once); ``stop()`` also terminates it explicitly.
"""

import glob
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from backend.services.lyrics_llm import (
    _AsrCorrectionJob,
    _gemini_api_key,
    _llm_asr_correction_enabled,
    _llm_correct_asr_words,
    _llm_parse,
    _sanitize_api_key,
)
from backend.services.lyrics_metadata import (
    _TRAD_ONLY,
    _detect_song_language,
    _lang_mismatch,
    _lrclib_pairs,
    _pick_caption_track,
    _reconcile_lrc_song_prefs,
    _title_match_score,
    _titles_mismatch,
    _track_base,
)
from backend.services.lyrics_render import (
    _cc_to_lines,
    _despace_cjk_text,
    _is_nospace_char,
    _join_cjk_words,
    _lines_to_ass_events,
    _lrc_enhanced_lines,
    _lrc_to_events,
    _parse_lyricsfile,
    _pick_entry_subs,
    _render_entry_play_subs,
    _vtt_to_lines,
    _words_to_lines,
    _write_ass,
)
from backend.services.cohere_config import (
    COHERE_MODEL_2,
    GEMINI_TRANSCRIBE_MODEL,
    normalize_cohere_model,
)
from backend.services.media_ids import youtube_video_id

from .common import (
    FAILED_RETRY_SEC,
    POT_PORT,
    _COHERE_CHUNK_PAUSE_SEC,
    _REPO_ROOT,
)
from .pot_server import _KillOnCloseJob, _find_deno
from .stems import _peak_of_mix
from .manager import PreprocessManager
