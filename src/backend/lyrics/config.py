"""Environment flags, API keys, and model-chain config for lyrics LLM."""

import fnmatch
import os


DEFAULT_LLM_CORRECT_MODEL = "gemini-helium"
LLM_CORRECTION_DEFAULT_CHAIN = (
    "gemini-helium",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
)
LLM_REF_DEFAULT_CHAIN = (
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
)
DEFAULT_LLM_PARSE_MODEL = "gemini-3.5-flash-lite"
LLM_PARSE_DEFAULT_CHAIN = (DEFAULT_LLM_PARSE_MODEL, "gemini-3.8-flash")
_LLM_CORRECT_MODEL_USER_ENV = "SYTKTV_LLM_CORRECT_MODEL_USER"
_LEGACY_LLM_CORRECT_DEFAULT = "gemini-3.5-flash"
_LEGACY_LLM_CORRECT_DEFAULTS = ("gemini-3.5-flash", "gemini-4-hydrogen")

_DEFAULT_RPM = 5
_DEFAULT_RPD = 20
_DEFAULT_MODEL_LIMITS_ENV = "gemini-3.5*:15/0,gemini-transcribe-1:30/0"
_DEFAULT_STREAM_MODELS_ENV = "*hydrogen*"


def _sanitize_api_key(k):
    v = str(k or "").strip()
    while len(v) >= 2 and (
        (v.startswith('"') and v.endswith('"'))
        or (v.startswith("'") and v.endswith("'"))
    ):
        v = v[1:-1].strip()
    return v


def _gemini_api_key():
    return _sanitize_api_key(
        os.getenv("SYTKTV_GEMINI_API_KEY", "") or os.getenv("GEMINI_API_KEY", "")
    )


def _env_flag(name, default="1"):
    return os.getenv(name, default).strip().lower() not in (
        "0", "false", "no", "off", ""
    )


def _llm_asr_correction_enabled():
    return _env_flag("SYTKTV_LLM_ASR_CORRECT", "1")


def _llm_asr_audio_mode():
    """Return 'auto' (default: audio only when no LRC/CC ref), 'always', or 'off'."""
    raw = os.getenv("SYTKTV_LLM_ASR_AUDIO", "auto").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return "off"
    if raw in ("1", "true", "on", "always"):
        return "always"
    return "auto"


def _llm_asr_audio_enabled():
    return _llm_asr_audio_mode() != "off"


def _llm_asr_lrc_enabled():
    return _env_flag("SYTKTV_LLM_ASR_LRC", "1")


def _llm_asr_cc_enabled():
    return _env_flag("SYTKTV_LLM_ASR_CC", "1")


def _is_legacy_correction_default(model):
    return _sanitize_api_key(model) in _LEGACY_LLM_CORRECT_DEFAULTS


def _llm_correct_model_is_user_choice():
    """True when the AI Model value was typed by the user (Advanced panel)."""
    return _env_flag(_LLM_CORRECT_MODEL_USER_ENV, "0")


def _llm_correction_models(with_reference=False):
    out = []
    if with_reference:
        raw_ref = _sanitize_api_key(os.getenv("SYTKTV_LLM_REF_MODELS", ""))
        if raw_ref:
            chain = [
                _sanitize_api_key(x)
                for x in raw_ref.split(",")
                if _sanitize_api_key(x)
            ]
        else:
            chain = list(LLM_REF_DEFAULT_CHAIN)
        candidates = chain
    else:
        raw_list = _sanitize_api_key(os.getenv("SYTKTV_LLM_CORRECT_MODELS", ""))
        chain = [
            _sanitize_api_key(x)
            for x in raw_list.split(",")
            if _sanitize_api_key(x)
        ] if raw_list else list(LLM_CORRECTION_DEFAULT_CHAIN)

        override = _sanitize_api_key(os.getenv("SYTKTV_LLM_CORRECT_MODEL", ""))
        # Older versions saved previous defaults back to .env on quit; ignore
        # them (unless the user typed one) so the current chain takes effect.
        if (_is_legacy_correction_default(override)
                and not _llm_correct_model_is_user_choice()):
            override = ""
        candidates = ([override] if override else []) + chain
    for m in candidates:
        m = _sanitize_api_key(m)
        if m and m not in out:
            out.append(m)
    return out


def _parse_int_env(name, default):
    try:
        raw = os.getenv(name, "").strip()
        if raw != "":
            return max(0, int(raw))
    except Exception:
        pass
    return int(default)


def _parse_model_limit_rules():
    """Parse SYTKTV_LLM_MODEL_LIMITS like 'gemini-3.5*:0/0,model:5/20'."""
    raw = os.getenv("SYTKTV_LLM_MODEL_LIMITS", _DEFAULT_MODEL_LIMITS_ENV)
    rules = []
    for part in str(raw or "").split(","):
        item = part.strip()
        if not item or ":" not in item:
            continue
        pat, vals = item.split(":", 1)
        pat = pat.strip().lower()
        vals = vals.strip()
        if "/" in vals:
            rpm_s, rpd_s = vals.split("/", 1)
        else:
            rpm_s, rpd_s = vals, "0"
        try:
            rpm = max(0, int(rpm_s.strip()))
            rpd = max(0, int(rpd_s.strip()))
            if pat:
                rules.append((pat, rpm, rpd))
        except Exception:
            continue
    return rules


def _should_stream_model(model):
    raw = os.getenv("SYTKTV_LLM_STREAM_MODELS", _DEFAULT_STREAM_MODELS_ENV).strip()
    if not raw or raw.lower() in ("0", "false", "no", "off", "none"):
        return False
    m_low = str(model or "").strip().lower()
    for pat in raw.split(","):
        p = pat.strip().lower()
        if p and fnmatch.fnmatchcase(m_low, p):
            return True
    return False
