"""Compatibility facade for lyrics parsing, ruby layout and ASS rendering.

The implementation now lives in :mod:`backend.lyrics.render` submodules.
"""
import json
import math
import os
import re

from backend.lyrics.render.ass import (
    _ASS_BASE_MARGIN_V,
    _ASS_PLAY_Y,
    _LATIN_SIZE_OFFSET,
    _ass_dialogue_line,
    _ass_time,
    _contains_cjk,
    _lines_to_ass_events,
    _write_ass,
)
from backend.lyrics.render.fonts import (
    _BRUSH_FONTS,
    _FONT_FACTOR,
    _FONT_FAMILY,
    _FONT_FILES,
    _REPO_ROOT,
    _char_script,
    _font_spec,
    _font_spec_cache,
    _line_font_key,
    _pil_font,
    _pil_fonts,
    _text_width,
)
from backend.lyrics.render.lines import (
    _CJK_RANGE,
    _LRC_RE,
    _SENTENCE_END_RE,
    _VTT_TIMING_RE,
    _banner_events,
    _cc_to_lines,
    _despace_cjk_text,
    _escape_ass_text,
    _is_nospace_char,
    _join_cjk_words,
    _karaoke_current_text,
    _lrc_enhanced_lines,
    _lrc_to_events,
    _parse_lyricsfile,
    _vtt_to_events,
    _vtt_to_lines,
    _words_to_lines,
)
from backend.lyrics.render.ruby import (
    _NUMERAL_KANJI,
    _RUBY_FS,
    _RUBY_FS_ZH,
    _expand_line_for_ruby,
    _expand_text_for_ruby,
    _expand_text_for_ruby_korean,
    _fix_split_counter_groups,
    _romanize_text,
    _romanized_line,
)
from backend.lyrics.render.subs import (
    _load_entry_lines,
    _pick_entry_subs,
    _render_entry_play_subs,
)
