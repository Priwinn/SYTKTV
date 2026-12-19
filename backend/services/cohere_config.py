"""Compatibility facade for ASR model configuration.

New code should import from :mod:`backend.services.asr_config`.
"""

from backend.services.asr_config import (
    ASR_MODEL_DEFAULT,
    ASR_MODEL_OPTIONS,
    COHERE_MODEL_2,
    COHERE_MODEL_NANO,
    COHERE_MODEL_OPTIONS,
    GEMINI_TRANSCRIBE_MODEL,
    asr_model_label,
    cohere_model_label,
    normalize_asr_model,
    normalize_cohere_model,
)

__all__ = [
    "ASR_MODEL_DEFAULT",
    "ASR_MODEL_OPTIONS",
    "COHERE_MODEL_2",
    "COHERE_MODEL_NANO",
    "COHERE_MODEL_OPTIONS",
    "GEMINI_TRANSCRIBE_MODEL",
    "asr_model_label",
    "cohere_model_label",
    "normalize_asr_model",
    "normalize_cohere_model",
]
