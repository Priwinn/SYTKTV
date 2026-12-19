"""Shared constants and facade lookup helper for the preprocess package."""

import os
import sys

_REPO_ROOT = os.path.dirname(
    os.path.dirname(
        os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )
    )
)
os.environ.setdefault("HF_HOME", os.path.join(_REPO_ROOT, "data", "hf_cache"))
FAILED_RETRY_SEC = 300.0
POT_PORT = 4416
_COHERE_CHUNK_PAUSE_SEC = 0.25


def facade():
    """Return the backend.services.preprocess facade module.

    Module-level helpers were patch points when preprocess lived in a
    single module (for example ``preprocess._gemini_api_key`` and
    ``preprocess._peak_of_mix``). Resolving them on the facade at call time
    preserves that monkeypatch surface after the package split.
    """
    return sys.modules[__package__]


def infer_script_family(base_lang, sample):
    """Song script family (ja|ko|zh|None) from base language and text."""
    if base_lang in ("ja", "ko", "zh"):
        return base_lang
    if any(0x3040 <= ord(c) <= 0x30FF or 0xFF66 <= ord(c) <= 0xFF9D for c in sample):
        return "ja"
    if any(0xAC00 <= ord(c) <= 0xD7A3 for c in sample):
        return "ko"
    if any(0x3400 <= ord(c) <= 0x9FFF or 0xF900 <= ord(c) <= 0xFAFF for c in sample):
        return "zh"
    return None
