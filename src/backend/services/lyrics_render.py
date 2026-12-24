"""Compatibility facade for lyrics parsing, ruby layout and ASS rendering.

The implementation now lives in :mod:`backend.lyrics.render` submodules.
"""
# ruff: noqa: F401  (re-exports for the facade's users)

from backend.lyrics.render.ass import (
    _lines_to_ass_events,
    _write_ass,
)
from backend.lyrics.render.lines import (
    _SENTENCE_END_RE,
    _cc_to_lines,
    _join_cjk_words,
    _lrc_enhanced_lines,
    _lrc_to_events,
    _parse_lyricsfile,
    _vtt_to_lines,
    _words_to_lines,
)
from backend.lyrics.render.subs import (
    _pick_entry_subs,
    _render_entry_play_subs,
)
