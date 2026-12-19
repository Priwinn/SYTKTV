"""ASR model choices and normalization (Cohere Transcribe 2 / Gemini Transcribe 1)."""

COHERE_MODEL_2 = "CohereLabs/cohere-transcribe-2.0"
COHERE_MODEL_NANO = "CohereLabs/cohere-transcribe-2.0-nano"
GEMINI_TRANSCRIBE_MODEL = "gemini-transcribe-1"
ASR_MODEL_DEFAULT = GEMINI_TRANSCRIBE_MODEL

COHERE_MODEL_OPTIONS = (
    ("Cohere 2", COHERE_MODEL_2),
    ("Cohere 2 Nano", COHERE_MODEL_NANO),
    ("Gemini Transcribe 1", GEMINI_TRANSCRIBE_MODEL),
)
ASR_MODEL_OPTIONS = COHERE_MODEL_OPTIONS


def normalize_cohere_model(value) -> str:
    """Map a model id, display label, or common shorthand to a canonical id."""
    text = str(value or "").strip()
    if not text:
        return ASR_MODEL_DEFAULT
    low = text.lower()
    for label, model_id in COHERE_MODEL_OPTIONS:
        if low in (label.lower(), model_id.lower()):
            return model_id
    if low in (
        "cohere2", "cohere-2", "cohere 2", "2", "transcribe-2",
        "cohere-transcribe-2", "v2",
    ):
        return COHERE_MODEL_2
    if low in (
        "nano", "2-nano", "2.0-nano", "cohere nano", "cohere-nano",
        "cohere2-nano", "cohere-2-nano", "cohere 2 nano",
        "cohere-transcribe-2-nano", "transcribe-2-nano",
    ):
        return COHERE_MODEL_NANO
    if low in (
        "gemini", "gemini transcribe", "gemini transcribe 1",
        "gemini-transcribe", "gemini-transcribe-1", "transcribe-1",
        "gemini 1",
    ):
        return GEMINI_TRANSCRIBE_MODEL
    return text


def cohere_model_label(value) -> str:
    """Display label for an ASR model id/alias."""
    mid = normalize_cohere_model(value)
    for label, model_id in COHERE_MODEL_OPTIONS:
        if mid == model_id:
            return label
    return COHERE_MODEL_OPTIONS[0][0]


def normalize_asr_model(value) -> str:
    return normalize_cohere_model(value)


def asr_model_label(value) -> str:
    return cohere_model_label(value)
