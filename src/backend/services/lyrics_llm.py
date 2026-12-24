"""Compatibility facade for LLM parsing, Gemini quota and ASR correction.

Implementation lives in :mod:`backend.lyrics.*`; historical names remain
importable from here unchanged.
"""

import sys as _sys
import types as _types
import urllib.error
import urllib.request  # noqa: F401  (tests patch it through here)

from backend.lyrics import asr_alignment as _asr_alignment
from backend.lyrics import asr_line_mapping as _asr_line_mapping
from backend.lyrics import asr_text as _asr_text
from backend.lyrics import config as _config
from backend.lyrics import correction as _correction
from backend.lyrics import correction_prompt as _correction_prompt
from backend.lyrics import gemini_client as _gemini_client
from backend.lyrics import gemini_quota as _gemini_quota
from backend.lyrics import parse as _parse
from backend.lyrics.asr_alignment import (
    _align_tokens_to_words,
    _asr_map_corrected_words,
    _fuzzy_align_replace_block,
    _pregroup_asr_words,
)
from backend.lyrics.asr_line_mapping import (
    _asr_map_corrected_lines,
    _build_structured_line,
    _line_drift_rejected,
    _split_overlong_line_words,
)
from backend.lyrics.asr_text import (
    _OPENCC_LOCK,
    _OPENCC_T2S,
    _asr_align_keys,
    _asr_is_cjk_ch,
    _asr_lang_base,
    _asr_norm_token,
    _asr_strip_tone,
    _asr_tokenize_line,
    _has_stray_latin_in_cjk,
    _norm_script_text,
    _zh_to_simplified,
)
from backend.lyrics.config import (
    DEFAULT_LLM_CORRECT_MODEL,
    DEFAULT_LLM_PARSE_MODEL,
    LLM_CORRECTION_DEFAULT_CHAIN,
    LLM_REF_DEFAULT_CHAIN,
    _DEFAULT_MODEL_LIMITS_ENV,
    _DEFAULT_RPD,
    _DEFAULT_RPM,
    _DEFAULT_STREAM_MODELS_ENV,
    _LEGACY_LLM_CORRECT_DEFAULT,
    _env_flag,
    _gemini_api_key,
    _is_legacy_correction_default,
    _llm_asr_audio_enabled,
    _llm_asr_audio_mode,
    _llm_asr_cc_enabled,
    _llm_asr_correction_enabled,
    _llm_asr_lrc_enabled,
    _llm_correction_models,
    _parse_int_env,
    _parse_model_limit_rules,
    _sanitize_api_key,
    _should_stream_model,
)
from backend.lyrics.correction import (
    _LLM_CORRECT_API_LOCK,
    _AsrCorrectionJob,
    _llm_correct_asr_words,
    _prepare_correction_audio,
)
from backend.lyrics.correction_prompt import (
    _LLM_ASR_CORRECT_PROMPT,
    _LLM_ASR_RESPONSE_SCHEMA,
)
from backend.lyrics.gemini_client import (
    _extract_json_value,
    _gemini_json_generate,
    _http_error_body,
    _read_sse_generate_response,
)
from backend.lyrics.gemini_quota import (
    _QUOTA_STATE_PATH,
    _QUOTA_TRACKER,
    _REPO_ROOT,
    _ModelQuotaTracker,
    _backoff_delay,
    _pacific_date_str,
    get_quota_status,
)
from backend.lyrics.parse import (
    _LLM_PARSE_PROMPT,
    _LLM_PARSE_SCHEMA,
    _llm_parse,
)
from backend.services.lyrics_metadata import _detect_song_language
from backend.services.lyrics_render import _SENTENCE_END_RE, _join_cjk_words

__all__ = [
    "DEFAULT_LLM_CORRECT_MODEL",
    "DEFAULT_LLM_PARSE_MODEL",
    "LLM_CORRECTION_DEFAULT_CHAIN",
    "LLM_REF_DEFAULT_CHAIN",
    "get_quota_status",
    "_AsrCorrectionJob",
    "_DEFAULT_MODEL_LIMITS_ENV",
    "_DEFAULT_RPD",
    "_DEFAULT_RPM",
    "_DEFAULT_STREAM_MODELS_ENV",
    "_LLM_ASR_CORRECT_PROMPT",
    "_LLM_ASR_RESPONSE_SCHEMA",
    "_LLM_CORRECT_API_LOCK",
    "_LLM_PARSE_PROMPT",
    "_LLM_PARSE_SCHEMA",
    "_LEGACY_LLM_CORRECT_DEFAULT",
    "_is_legacy_correction_default",
    "_ModelQuotaTracker",
    "_OPENCC_LOCK",
    "_OPENCC_T2S",
    "_QUOTA_STATE_PATH",
    "_QUOTA_TRACKER",
    "_REPO_ROOT",
    "_SENTENCE_END_RE",
    "_align_tokens_to_words",
    "_asr_align_keys",
    "_asr_is_cjk_ch",
    "_asr_lang_base",
    "_asr_map_corrected_lines",
    "_asr_map_corrected_words",
    "_asr_norm_token",
    "_asr_strip_tone",
    "_asr_tokenize_line",
    "_backoff_delay",
    "_build_structured_line",
    "_detect_song_language",
    "_env_flag",
    "_extract_json_value",
    "_fuzzy_align_replace_block",
    "_gemini_api_key",
    "_gemini_json_generate",
    "_has_stray_latin_in_cjk",
    "_http_error_body",
    "_join_cjk_words",
    "_line_drift_rejected",
    "_llm_asr_audio_enabled",
    "_llm_asr_audio_mode",
    "_llm_asr_cc_enabled",
    "_llm_asr_correction_enabled",
    "_llm_asr_lrc_enabled",
    "_llm_correct_asr_words",
    "_llm_correction_models",
    "_llm_parse",
    "_norm_script_text",
    "_pacific_date_str",
    "_parse_int_env",
    "_parse_model_limit_rules",
    "_pregroup_asr_words",
    "_prepare_correction_audio",
    "_read_sse_generate_response",
    "_sanitize_api_key",
    "_should_stream_model",
    "_split_overlong_line_words",
    "_zh_to_simplified",
]

_MODULES = (
    _config,
    _gemini_quota,
    _gemini_client,
    _parse,
    _correction_prompt,
    _asr_text,
    _asr_alignment,
    _asr_line_mapping,
    _correction,
)
_NAME_TARGETS = {}
for _mod in _MODULES:
    for _name in __all__:
        if _name not in _NAME_TARGETS and hasattr(_mod, _name):
            _NAME_TARGETS[_name] = _mod


class _LyricsLlmFacade(_types.ModuleType):
    """Propagate monkeypatches on this facade to the defining module."""

    def __setattr__(self, name, value):
        target = _NAME_TARGETS.get(name)
        if target is not None:
            setattr(target, name, value)
        super().__setattr__(name, value)


_sys.modules[__name__].__class__ = _LyricsLlmFacade
