"""LLM metadata parsing, quota-aware Gemini calls, and ASR lyric correction."""

import datetime
import difflib
import fnmatch
import json
import math
import os
import random
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.request

from backend.services.lyrics_metadata import _detect_song_language
from backend.services.lyrics_render import _SENTENCE_END_RE, _join_cjk_words

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None


_REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
_QUOTA_STATE_PATH = os.path.join(_REPO_ROOT, "data", "llm_quota_state.json")

_LLM_PARSE_PROMPT = "\n".join([
    "You extract the song artist and title from a YouTube music video.",
    "Reply with ONLY a JSON object, no other text:",
    '{"artist": "...", "title": "...", "language": "..."}',
    "Rules:",
    "- artist: the performing artist/band (not the record label/channel if that differs)",
    "- title: the song title only, without 'Official Video', 'MV', brackets, feat. credits, or album info",
    "- preserve the original language/script of the title",
    "- if both the original script and a romanization/transliteration of the artist or song title are present (e.g. hangul plus latin, kana/kanji plus romaji), keep ONLY the original script version and drop the romanized one",
    '- language: ISO 639-1 code of the language actually sung in the song (e.g. "ko", "en", "ja", "zh", "es") — judge by the song itself, not the title script (an English title can be a Korean song)',
    "- use your own knowledge of the song and artist (discography, well-known songs) to decide artist, title, and language when the metadata alone is ambiguous — do not rely only on the provided title/description text",
    "- if you cannot tell, make your best guess from context",
])

_LLM_PARSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "artist": {"type": "STRING"},
        "title": {"type": "STRING"},
        "language": {"type": "STRING"},
    },
    "required": ["artist", "title", "language"],
}


_LLM_ASR_CORRECT_PROMPT = """You are correcting a noisy ASR lyric transcript for karaoke synchronization.

Song: {title}
Artist: {artist}
Language: {language}
Duration: {duration} seconds
{audio_instruction}
{reference_block}
Noisy ASR transcript lines (JSON with id, start/end seconds, text):
{input_json}

Instructions:
- Fix misheard words, homophones, wrong characters, wrong spacing, and dropped/extra words using the reference lyrics (if provided), the attached audio (if provided), your knowledge of the song, and surrounding context.
- Keep the lyrics faithful to what is actually sung in this recording: if the recording cuts/shortens a song, skips verses, or repeats a chorus differently, match the recording rather than forcing un-sung reference lines.
- If YouTube manual captions (CC) are provided as reference, note that YouTube CC sometimes translates mixed-language hooks (e.g. translating English lines inside Korean/Japanese/Spanish songs into the main language) or includes title cards/video credits. Always keep the words and language actually sung in the recording (preserve original English/mixed-language hooks from the ASR/audio instead of translated CC wording, and drop non-lyric title/credit lines).
- Spoken MV dialogue, intro/outro chatter, or non-singing noise picked up by ASR: if you are confident from the audio/context it is non-singing speech or noise, omit it; otherwise preserve conservatively. Never invent or paraphrase lyrics over spoken dialogue.
- Restore genuinely sung missed chorus/hook lines ONLY when confident they belong at that gap in the recording (provide numeric "start" and "end" in seconds and "source_ids": []).
- Keep the song's original language and script (preserve mixed-language hooks such as English words in Korean/Japanese songs). Do not translate or romanize. For Chinese lyrics, always output Simplified Chinese characters (简体中文), never Traditional Chinese. Preserve contractions, colloquial forms, and natural Korean word spacing.
- Keep lines short and singable for karaoke (one short phrase per line: <= ~16 characters for Chinese/Japanese, <= ~32 characters for Korean, <= ~45 characters for Latin languages). Only merge adjacent input lines if a single short phrase or word was broken mid-phrase; split multi-clause or long lines into separate lines referencing the same "source_ids".
- Return ONLY valid JSON matching the schema:
{{"lines": [{{"source_ids": [0], "text": "corrected lyric line"}}]}}
where "start" and "end" are optional and only needed when "source_ids" is empty ([]).
"""

_LLM_ASR_RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "lines": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "source_ids": {
                        "type": "ARRAY",
                        "items": {"type": "INTEGER"},
                    },
                    "text": {"type": "STRING"},
                    "start": {"type": "NUMBER"},
                    "end": {"type": "NUMBER"},
                },
                "required": ["source_ids", "text"],
            },
        }
    },
    "required": ["lines"],
}


DEFAULT_LLM_CORRECT_MODEL = "gemini-4-hydrogen"
LLM_CORRECTION_DEFAULT_CHAIN = (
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
_LEGACY_LLM_CORRECT_DEFAULT = "gemini-3.5-flash"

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
        # Older versions saved the old default back to .env on quit; ignore it
        # so the new priority chain takes effect.
        if override == _LEGACY_LLM_CORRECT_DEFAULT:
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


def _pacific_date_str():
    if ZoneInfo is not None:
        try:
            return datetime.datetime.now(
                ZoneInfo("America/Los_Angeles")
            ).strftime("%Y-%m-%d")
        except Exception:
            pass
    tz = datetime.timezone(datetime.timedelta(hours=-8))
    return datetime.datetime.now(tz).strftime("%Y-%m-%d")


def _backoff_delay(attempt, base=1.0, cap=8.0, min_delay=0.0):
    """Exponential backoff with +/-20% jitter."""
    raw = min(float(cap), float(base) * (2 ** max(0, int(attempt))))
    jittered = raw * random.uniform(0.8, 1.2)
    return max(float(min_delay), min(float(cap), jittered))


class _ModelQuotaTracker:
    """Thread-safe per-model RPM/RPD tracker with Pacific-date persistence."""

    def __init__(self, state_path=_QUOTA_STATE_PATH):
        self._lock = threading.Lock()
        self._state_path = state_path
        self._date = None
        self._daily = {}  # model -> {"count": int, "exhausted": bool}
        self._rpm_times = {}  # model -> list[float] (monotonic)
        self._cooldown_until = {}  # model -> float (monotonic)
        self._fail_streak = {}  # model -> int consecutive failures
        self._loaded = False

    def _load_locked(self):
        today = _pacific_date_str()
        if self._loaded and self._date == today:
            return
        self._date = today
        self._daily = {}
        try:
            if self._state_path and os.path.exists(self._state_path):
                with open(self._state_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict) and data.get("date") == today:
                    models = data.get("models") or {}
                    if isinstance(models, dict):
                        for k, v in models.items():
                            if isinstance(v, dict):
                                self._daily[str(k)] = {
                                    "count": max(0, int(v.get("count") or 0)),
                                    "exhausted": bool(v.get("exhausted")),
                                }
        except Exception:
            pass
        self._loaded = True

    def _save_locked(self):
        if not self._state_path:
            return
        try:
            parent = os.path.dirname(os.path.abspath(self._state_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
            tmp = self._state_path + ".tmp"
            payload = {"date": self._date, "models": self._daily}
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self._state_path)
        except Exception:
            pass

    @staticmethod
    def get_limits(model):
        def_rpm = _parse_int_env("SYTKTV_LLM_DEFAULT_RPM", _DEFAULT_RPM)
        def_rpd = _parse_int_env("SYTKTV_LLM_DEFAULT_RPD", _DEFAULT_RPD)
        m_low = str(model or "").strip().lower()
        for pat, rpm, rpd in _parse_model_limit_rules():
            if fnmatch.fnmatchcase(m_low, pat):
                return rpm, rpd
        return def_rpm, def_rpd

    def _entry_locked(self, model):
        self._load_locked()
        if model not in self._daily:
            self._daily[model] = {"count": 0, "exhausted": False}
        return self._daily[model]

    def acquire(self, model, wait_budget=20.0):
        """Reserve one request slot for ``model``.

        Returns (True, 0.0) if acquired, or (False, reason) if RPD-exhausted
        or waiting for RPM would exceed ``wait_budget``.
        """
        rpm, rpd = self.get_limits(model)
        while True:
            sleep_for = 0.0
            with self._lock:
                entry = self._entry_locked(model)
                if entry["exhausted"] or (rpd > 0 and entry["count"] >= rpd):
                    return False, "rpd"
                now = time.monotonic()
                cd = self._cooldown_until.get(model, 0.0)
                if cd > now:
                    rem = cd - now
                    if rem <= min(float(wait_budget), 5.0):
                        sleep_for = rem
                    else:
                        return False, "cooldown"
                if sleep_for == 0.0 and rpm > 0:
                    times = [t for t in self._rpm_times.get(model, []) if now - t < 60.0]
                    self._rpm_times[model] = times
                    if len(times) >= rpm:
                        wait_sec = (times[0] + 60.1) - now
                        if wait_sec <= float(wait_budget):
                            sleep_for = max(0.05, wait_sec)
                        else:
                            return False, "rpm"
                if sleep_for == 0.0:
                    entry["count"] += 1
                    self._rpm_times.setdefault(model, []).append(now)
                    self._save_locked()
                    return True, 0.0
            time.sleep(sleep_for)
            wait_budget = max(0.0, float(wait_budget) - sleep_for)

    def record_429(self, model, body_text="", retry_after=None):
        """Update quota state from an HTTP 429 response.

        Returns (is_daily_or_zero, retry_delay_sec).
        """
        low = str(body_text or "").lower()
        is_daily_or_zero = any(
            tok in low
            for tok in (
                "perday",
                "per_day",
                "generaterequestsperday",
                "requests_per_day",
                '"limit": "0"',
                '"limit": 0',
                "quota_limit_value\": \"0\"",
                "free_tier_requests, limit: 0",
            )
        )
        api_delay = None
        m = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', str(body_text or ""))
        if m:
            try:
                api_delay = float(m.group(1))
            except Exception:
                api_delay = None
        if api_delay is None and retry_after:
            try:
                api_delay = float(retry_after)
            except Exception:
                api_delay = None

        with self._lock:
            entry = self._entry_locked(model)
            if is_daily_or_zero:
                entry["exhausted"] = True
                self._save_locked()
                return True, 0.0
            streak = self._fail_streak.get(model, 0) + 1
            self._fail_streak[model] = streak
            base_cd = 60.0 if ("perminute" in low or "per_minute" in low) else 15.0
            exp_cd = min(300.0, base_cd * (2 ** (streak - 1))) * random.uniform(0.85, 1.15)
            if api_delay is not None:
                delay = api_delay if streak == 1 else max(api_delay, min(300.0, 10.0 * (2 ** (streak - 1))))
            else:
                delay = exp_cd
            delay = max(1.0, float(delay))
            self._cooldown_until[model] = time.monotonic() + delay
        return False, float(delay)

    def record_success(self, model):
        """Reset failure streak and cooldown after a successful response."""
        with self._lock:
            self._fail_streak[model] = 0
            self._cooldown_until.pop(model, None)

    def record_transient_failure(self, model, base_sec=15.0, cap_sec=300.0):
        """Apply per-model exponential backoff cooldown after 5xx/timeout."""
        with self._lock:
            streak = self._fail_streak.get(model, 0) + 1
            self._fail_streak[model] = streak
            cd = min(float(cap_sec), float(base_sec) * (2 ** (streak - 1))) * random.uniform(0.85, 1.15)
            cd = max(5.0, cd)
            self._cooldown_until[model] = max(
                self._cooldown_until.get(model, 0.0),
                time.monotonic() + cd,
            )
            return cd

    def refund(self, model):
        """Refund a reserved slot when a request failed before reaching API."""
        with self._lock:
            self._load_locked()
            ent = self._daily.get(model)
            if ent and ent["count"] > 0:
                ent["count"] -= 1
                self._save_locked()
            times = self._rpm_times.get(model)
            if times:
                times.pop()

    def status(self, models=None):
        with self._lock:
            self._load_locked()
            now = time.monotonic()
            out = {"date_pt": self._date, "models": {}}
            names = list(models or self._daily.keys())
            for m in names:
                rpm, rpd = self.get_limits(m)
                ent = self._daily.get(m, {"count": 0, "exhausted": False})
                recent = [t for t in self._rpm_times.get(m, []) if now - t < 60.0]
                out["models"][m] = {
                    "rpm_used": len(recent),
                    "rpm_limit": rpm,
                    "rpd_used": ent["count"],
                    "rpd_limit": rpd,
                    "exhausted": ent["exhausted"],
                    "fail_streak": self._fail_streak.get(m, 0),
                    "cooldown_sec": round(max(0.0, self._cooldown_until.get(m, 0.0) - now), 1),
                }
            return out


_QUOTA_TRACKER = _ModelQuotaTracker()
_LLM_CORRECT_API_LOCK = threading.Lock()


def get_quota_status(models=None):
    """Return tracked RPM/RPD usage per model for the current Pacific day."""
    return _QUOTA_TRACKER.status(models or _llm_correction_models())


def _http_error_body(exc):
    try:
        return exc.read().decode("utf-8", "replace").strip()
    except Exception:
        return ""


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


def _read_sse_generate_response(resp):
    """Parse SSE chunks from :streamGenerateContent?alt=sse.

    Returns (text, finish_reason, usage_metadata, error_dict_or_none).
    """
    text_parts = []
    finish_reason = None
    usage_meta = {}
    data_lines = []

    def _consume_event(lines):
        nonlocal finish_reason, usage_meta
        if not lines:
            return None
        payload = "\n".join(lines).strip()
        if not payload or payload == "[DONE]":
            return None
        chunk = json.loads(payload)
        if isinstance(chunk, dict) and chunk.get("error"):
            return chunk["error"]
        cand = (chunk.get("candidates") or [{}])[0]
        parts = (cand.get("content") or {}).get("parts") or []
        for p in parts:
            if not p.get("thought"):
                t = p.get("text", "")
                if t:
                    text_parts.append(t)
        if cand.get("finishReason"):
            finish_reason = cand["finishReason"]
        if chunk.get("usageMetadata"):
            usage_meta = chunk["usageMetadata"]
        return None

    for raw_line in resp:
        line = raw_line.decode("utf-8", "replace").rstrip("\r\n")
        if line == "":
            err = _consume_event(data_lines)
            data_lines = []
            if err:
                return "", finish_reason, usage_meta, err
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    if data_lines:
        err = _consume_event(data_lines)
        if err:
            return "", finish_reason, usage_meta, err
    return "".join(text_parts), finish_reason, usage_meta, None


def _gemini_json_generate(
    prompt,
    models=None,
    max_output_tokens=16384,
    timeout=45,
    response_schema=None,
    file_part=None,
    usage_out=None,
    rpm_wait_budget=None,
    thinking_level=None,
    stream=None,
):
    """Call Gemini generateContent API with JSON response and return
    (model, response_text) or (None, None). Honors per-model RPM/RPD limits,
    inspects 429 payloads, and falls back through the model chain."""
    key = _gemini_api_key()
    if not key:
        return None, None
    chain = []
    for m in (models or _llm_correction_models(False)):
        m = _sanitize_api_key(m)
        if m and m not in chain:
            chain.append(m)
    if rpm_wait_budget is None:
        rpm_wait_budget = float(_parse_int_env("SYTKTV_LLM_RPM_WAIT_MAX_SEC", 20))
    if thinking_level is None:
        thinking_level = os.getenv("SYTKTV_LLM_THINKING_LEVEL", "LOW").strip().upper()
    if thinking_level in ("", "OFF", "NONE", "DEFAULT"):
        thinking_level = ""

    parts_in = []
    if file_part:
        parts_in.append(file_part)
    parts_in.append({"text": prompt})

    max_retries = _parse_int_env("SYTKTV_LLM_MODEL_RETRIES", 2)
    for model in chain:
        tokens = max_output_tokens
        cur_thinking = thinking_level
        use_stream = _should_stream_model(model) if stream is None else bool(stream)
        include_thoughts = use_stream
        for attempt in range(max_retries + 1):
            ok, reason = _QUOTA_TRACKER.acquire(model, wait_budget=rpm_wait_budget)
            if not ok:
                print(
                    f"[preprocess] LLM model {model} skipped ({reason} limit)",
                    flush=True,
                )
                break
            try:
                gen_cfg = {
                    "temperature": 0,
                    "maxOutputTokens": int(tokens),
                    "responseMimeType": "application/json",
                }
                if response_schema:
                    gen_cfg["responseSchema"] = response_schema
                if cur_thinking:
                    tc = {"thinkingLevel": cur_thinking}
                    if include_thoughts:
                        tc["includeThoughts"] = True
                    gen_cfg["thinkingConfig"] = tc
                body = json.dumps({
                    "contents": [{"parts": parts_in}],
                    "generationConfig": gen_cfg,
                }).encode("utf-8")
                endpoint = (
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent?alt=sse"
                    if use_stream
                    else f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                )
                req = urllib.request.Request(
                    endpoint,
                    data=body,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": key,
                    },
                    method="POST",
                )
                t0 = time.monotonic()
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    if use_stream:
                        text, finish_reason, raw_usage, sse_err = _read_sse_generate_response(r)
                        if sse_err:
                            raise RuntimeError(f"SSE error: {sse_err}")
                    else:
                        data = json.loads(r.read().decode("utf-8"))
                        cand = (data.get("candidates") or [{}])[0]
                        parts = (cand.get("content") or {}).get("parts") or []
                        text = "".join(
                            p.get("text", "") for p in parts if not p.get("thought")
                        )
                        finish_reason = cand.get("finishReason")
                        raw_usage = data.get("usageMetadata") or {}
                elapsed = time.monotonic() - t0
                if finish_reason == "MAX_TOKENS" and attempt < max_retries and tokens < 32768:
                    tokens = min(32768, tokens * 2)
                    continue
                if text.strip():
                    _QUOTA_TRACKER.record_success(model)
                    if isinstance(usage_out, dict):
                        usage_out.clear()
                        usage_out.update(raw_usage)
                        usage_out["model"] = model
                        usage_out["elapsed_sec"] = round(elapsed, 2)
                        usage_out["stream"] = use_stream
                    return model, text
                break
            except urllib.error.HTTPError as e:
                err_body = _http_error_body(e)
                if e.code == 400 and "thinking" in err_body.lower() and attempt < max_retries:
                    _QUOTA_TRACKER.refund(model)
                    if include_thoughts:
                        include_thoughts = False
                    elif cur_thinking:
                        cur_thinking = "LOW" if cur_thinking == "MINIMAL" else ""
                    continue
                if e.code == 429:
                    ra = e.headers.get("Retry-After") if e.headers else None
                    is_daily, delay = _QUOTA_TRACKER.record_429(
                        model, err_body, retry_after=ra
                    )
                    print(
                        f"[preprocess] LLM {model} 429 "
                        f"({'daily/0' if is_daily else f'cooldown {delay:.1f}s'})",
                        flush=True,
                    )
                    if not is_daily and attempt < max_retries and delay <= 8.0:
                        time.sleep(_backoff_delay(attempt, base=max(1.0, delay), cap=8.0, min_delay=delay))
                        continue
                    break
                if e.code in (500, 502, 503, 504):
                    if attempt < max_retries:
                        wait_s = _backoff_delay(attempt, base=1.0, cap=8.0)
                        time.sleep(wait_s)
                        continue
                    cd_s = _QUOTA_TRACKER.record_transient_failure(model)
                    print(
                        f"[preprocess] LLM {model} HTTP {e.code}; cooldown {cd_s:.1f}s",
                        flush=True,
                    )
                    break
                print(
                    f"[preprocess] LLM {model} HTTP {e.code}: {err_body[:200]}",
                    flush=True,
                )
                break
            except urllib.error.URLError as e:
                if isinstance(getattr(e, "reason", None), TimeoutError):
                    cd_s = _QUOTA_TRACKER.record_transient_failure(model)
                    print(
                        f"[preprocess] LLM {model} timeout; cooldown {cd_s:.1f}s",
                        flush=True,
                    )
                else:
                    _QUOTA_TRACKER.refund(model)
                    print(
                        f"[preprocess] LLM {model} network error: {e}",
                        flush=True,
                    )
                break
            except Exception as e:
                cd_s = _QUOTA_TRACKER.record_transient_failure(model)
                print(
                    f"[preprocess] LLM {model} request error ({e}); cooldown {cd_s:.1f}s",
                    flush=True,
                )
                break
    return None, None


def _extract_json_value(text):
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    dec = json.JSONDecoder()
    for m in re.finditer(r"[\[{]", text):
        try:
            obj, _end = dec.raw_decode(text[m.start():])
            return obj
        except Exception:
            continue
    return None


def _asr_lang_base(language):
    return str(language or "").lower().split("-")[0]


def _asr_is_cjk_ch(ch):
    o = ord(ch)
    return (
        0x3040 <= o <= 0x30FF
        or 0x3400 <= o <= 0x9FFF
        or 0xF900 <= o <= 0xFAFF
        or 0x20000 <= o <= 0x2A6DF
    )


def _asr_tokenize_line(text, lang_base):
    """Split corrected lyric text into word tokens: whitespace words for
    Latin/Korean, characters for Chinese/Japanese (matching Cohere ASR
    word granularity for karaoke)."""
    text = unicodedata.normalize("NFKC", text or "").strip()
    if not text:
        return []
    if lang_base in ("zh", "ja"):
        tokens, buf = [], ""
        for ch in text:
            if ch.isspace():
                if buf:
                    tokens.append(buf)
                    buf = ""
                continue
            if _asr_is_cjk_ch(ch):
                if buf:
                    tokens.append(buf)
                    buf = ""
                tokens.append(ch)
            elif ch.isalnum() or ch in "'’":
                buf += ch
            # punctuation is dropped in CJK tokens (matches Cohere output)
        if buf:
            tokens.append(buf)
        return tokens
    return text.split()


def _asr_norm_token(tok):
    s = unicodedata.normalize("NFKC", tok or "").lower()
    return "".join(ch for ch in s if ch.isalnum())


def _asr_strip_tone(s):
    return "".join(
        ch for ch in unicodedata.normalize("NFD", s or "")
        if unicodedata.category(ch) != "Mn"
    )


def _asr_align_keys(tokens, lang_base):
    """Produce phonetic/normalized alignment keys per token.

    - zh Hanzi -> toneless pinyin
    - ja Kanji/Kana -> normalized romaji
    - ko Hangul -> NFD jamo decomposition (partial syllable similarity)
    - others -> lowercase NFKC alphanumeric
    """
    keys = []
    cache = {}
    for tok in tokens:
        if tok in cache:
            keys.append(cache[tok])
            continue
        has_han = any(
            0x3400 <= ord(c) <= 0x9FFF or 0xF900 <= ord(c) <= 0xFAFF
            for c in tok
        )
        has_kana = any(
            0x3040 <= ord(c) <= 0x30FF or 0xFF66 <= ord(c) <= 0xFF9D
            for c in tok
        )
        has_hangul = any(0xAC00 <= ord(c) <= 0xD7A3 for c in tok)

        if lang_base == "zh" and has_han:
            try:
                from backend.services.romanization import romanize_groups

                out = ""
                for base, reading, _s, _l in romanize_groups(tok, "zh"):
                    if reading:
                        out += _asr_strip_tone(reading).replace(" ", "")
                    else:
                        out += _asr_norm_token(base)
                key = out or _asr_norm_token(tok)
            except Exception:
                key = _asr_norm_token(tok)
        elif lang_base == "ja" and (has_han or has_kana):
            if tok in ("は", "ハ"):
                key = "ha"
            elif tok in ("へ", "ヘ"):
                key = "he"
            else:
                try:
                    from backend.services.romanization import romanize_groups

                    out = ""
                    for base, reading, _s, _l in romanize_groups(tok, "ja"):
                        out += _asr_norm_token(reading or base)
                    key = out or _asr_norm_token(tok)
                except Exception:
                    key = _asr_norm_token(tok)
        elif has_hangul:
            s = unicodedata.normalize("NFKC", tok or "").lower()
            decomposed = "".join(
                ch for ch in unicodedata.normalize("NFD", s)
                if ch.isalnum() or (0x1100 <= ord(ch) <= 0x11FF)
            )
            key = decomposed or _asr_norm_token(tok)
        else:
            key = _asr_norm_token(tok)
        cache[tok] = key
        keys.append(key)
    return keys


def _pregroup_asr_words(words):
    """Group raw ASR words into input lines with integer IDs for Gemini.

    Unlike ``_words_to_lines``, avoids splitting on mid-phrase periods when
    the inter-word gap is tiny (< 0.25s), preventing broken words such as
    ``서 있. / 던 날`` before the LLM sees the transcript.
    """
    grouped = []
    cur = []
    n = len(words)
    for idx, w in enumerate(words):
        if cur:
            gap = float(w["start"]) - float(cur[-1]["end"])
            dur = float(w["end"]) - float(cur[0]["start"])
            chars = sum(len(x["text"]) + 1 for x in cur)
            if gap > 0.7 or dur > 6.5 or chars > 48:
                grouped.append(cur)
                cur = []
        cur.append(w)
        nxt_gap = (
            float(words[idx + 1]["start"]) - float(w["end"])
            if idx + 1 < n
            else 999.0
        )
        w_txt = (w["text"] or "").strip()
        if _SENTENCE_END_RE.search(w_txt):
            nxt_txt = (words[idx + 1]["text"] or "").strip() if idx + 1 < n else ""
            chars = sum(len(x["text"]) + 1 for x in cur)
            looks_stray_period = (
                idx + 1 < n
                and nxt_gap < 0.25
                and w_txt.endswith(".")
                and chars < 28
                and not (nxt_txt[:1].isupper())
            )
            if not looks_stray_period:
                grouped.append(cur)
                cur = []
    if cur:
        grouped.append(cur)

    lines = []
    for li, line in enumerate(grouped):
        start = float(line[0]["start"])
        end = float(line[-1]["end"])
        if li + 1 < len(grouped):
            nxt = float(grouped[li + 1][0]["start"])
            end = min(end + 0.5, nxt) if nxt > end else end + 0.3
        else:
            end = end + 0.5
        _all = "".join(w["text"] for w in line)
        if any(0x3040 <= ord(c) <= 0x30FF or 0xFF66 <= ord(c) <= 0xFF9D for c in _all):
            _fam = "ja"
        elif any(0xAC00 <= ord(c) <= 0xD7A3 for c in _all):
            _fam = "ko"
        elif any(0x3400 <= ord(c) <= 0x9FFF or 0xF900 <= ord(c) <= 0xFAFF for c in _all):
            _fam = "zh"
        else:
            _fam = None
        lines.append({
            "id": li,
            "start": start,
            "end": max(end, start + 0.5),
            "text": _join_cjk_words(line, _fam)[0],
            "words": [
                {
                    "text": w["text"],
                    "start": float(w["start"]),
                    "end": float(w["end"]),
                }
                for w in line
            ],
        })
    return lines


def _fuzzy_align_replace_block(corr_keys, orig_keys, i1, i2, j1, j2, mapping):
    """Monotonic DP alignment inside an unequal-length replace block.

    Supports 1-to-1 phonetic fuzzy matches (similarity >= 0.45) and 1-to-many /
    many-to-1 merged tokens (e.g. ``遥`` <-> ``は る か`` or ``you've`` <->
    ``you have``), assigning a [orig_start_idx, orig_end_idx] span or single
    index per matched corrected token.
    """
    n_c = i2 - i1
    n_o = j2 - j1
    if n_c <= 0 or n_o <= 0:
        return
    if n_c == n_o:
        for k in range(n_c):
            mapping[i1 + k] = (j1 + k, j1 + k)
        return

    # Guard against huge DP on malformed blocks.
    if n_c * n_o > 2500:
        return

    def _sim(a, b):
        if not a or not b:
            return 0.0
        if a == b:
            return 1.0
        return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()

    # DP table: score[a][b] = best score aligning corr[0:a] and orig[0:b]
    dp = [[0.0] * (n_o + 1) for _ in range(n_c + 1)]
    bp = [[None] * (n_o + 1) for _ in range(n_c + 1)]
    for a in range(1, n_c + 1):
        dp[a][0] = dp[a - 1][0] - 0.05
        bp[a][0] = ("skip_c", a - 1, 0)
    for b in range(1, n_o + 1):
        dp[0][b] = dp[0][b - 1] - 0.05
        bp[0][b] = ("skip_o", 0, b - 1)

    for a in range(1, n_c + 1):
        ck = corr_keys[i1 + a - 1]
        for b in range(1, n_o + 1):
            best = dp[a - 1][b] - 0.05
            act = ("skip_c", a - 1, b)
            cand_o = dp[a][b - 1] - 0.05
            if cand_o > best:
                best = cand_o
                act = ("skip_o", a, b - 1)
            # 1-to-1 match
            s11 = _sim(ck, orig_keys[j1 + b - 1])
            if s11 >= 0.45:
                v = dp[a - 1][b - 1] + s11
                if v > best:
                    best = v
                    act = ("match", a - 1, b - 1, 1, 1)
            # 1-to-k (1 corrected token spans up to 3 orig tokens)
            for ko in (2, 3):
                if b >= ko:
                    ok_join = "".join(orig_keys[j1 + b - ko:j1 + b])
                    s1k = _sim(ck, ok_join)
                    if s1k >= 0.65:
                        v = dp[a - 1][b - ko] + s1k + 0.1
                        if v > best:
                            best = v
                            act = ("match", a - 1, b - ko, 1, ko)
            # k-to-1 (up to 3 corrected tokens span 1 orig token)
            for kc in (2, 3):
                if a >= kc:
                    ck_join = "".join(corr_keys[i1 + a - kc:i1 + a])
                    sk1 = _sim(ck_join, orig_keys[j1 + b - 1])
                    if sk1 >= 0.65:
                        v = dp[a - kc][b - 1] + sk1 + 0.1
                        if v > best:
                            best = v
                            act = ("match", a - kc, b - 1, kc, 1)
            dp[a][b] = best
            bp[a][b] = act

    a, b = n_c, n_o
    while a > 0 or b > 0:
        act = bp[a][b]
        if act is None:
            break
        kind = act[0]
        if kind == "match":
            _, pa, pb, kc, ko = act
            if kc == 1:
                mapping[i1 + pa] = (j1 + pb, j1 + pb + ko - 1)
            else:
                # Multiple corrected tokens share one orig token span: leave to
                # interpolation only if span has multiple tokens, OR record span
                # so caller can split the single orig word's interval across kc.
                for off in range(kc):
                    mapping[i1 + pa + off] = (j1 + pb, j1 + pb + ko - 1, off, kc)
            a, b = pa, pb
        else:
            a, b = act[1], act[2]


def _align_tokens_to_words(
    tokens,
    orig_words,
    lang_base,
    duration=None,
    line_spans=None,
    return_orig_end=False,
):
    """Map ``tokens`` onto ``orig_words`` timestamps using phonetic keys + DP."""
    if not tokens:
        return ([], 0) if return_orig_end else []
    orig_texts = [str(w.get("text") or "") for w in (orig_words or [])]
    corr_keys = _asr_align_keys(tokens, lang_base)
    orig_keys = _asr_align_keys(orig_texts, lang_base)

    mapping = [None] * len(tokens)
    sm = difflib.SequenceMatcher(None, corr_keys, orig_keys, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                mapping[i1 + k] = (j1 + k, j1 + k)
        elif tag == "replace":
            _fuzzy_align_replace_block(
                corr_keys, orig_keys, i1, i2, j1, j2, mapping
            )

    last_orig_idx = max(
        (m[1] for m in mapping if m is not None and m[1] < len(orig_words)),
        default=-1,
    )

    times = [None] * len(tokens)
    for i, m_item in enumerate(mapping):
        if m_item is None:
            continue
        oi0 = m_item[0]
        oi1 = m_item[1]
        if oi0 >= len(orig_words) or oi1 >= len(orig_words):
            continue
        try:
            st = float(orig_words[oi0].get("start", 0.0))
            en = float(orig_words[oi1].get("end", st))
        except Exception:
            continue
        if not (math.isfinite(st) and math.isfinite(en)):
            continue
        if en < st:
            st, en = en, st
        if len(m_item) == 4:
            # k corrected tokens sharing one orig span: subdivide proportionally
            _, _, off, kc = m_item
            span = max(0.02, en - st)
            step = span / float(kc)
            times[i] = [st + off * step, st + (off + 1) * step]
        else:
            times[i] = [st, en]

    if line_spans is None:
        ls = float(orig_words[0]["start"]) if orig_words else 0.0
        le = float(orig_words[-1]["end"]) if orig_words else 0.0
        line_spans = [(0, len(tokens), ls, le)]

    def _prev_time(idx, which="end"):
        for k in range(idx - 1, -1, -1):
            if times[k] is not None:
                return times[k][1 if which == "end" else 0]
        return None

    def _next_time(idx, which="start"):
        for k in range(idx, len(times)):
            if times[k] is not None:
                return times[k][0 if which == "start" else 1]
        return None

    matched_durs = []
    matched_lens = []
    for idx, tp in enumerate(times):
        if tp is not None and tp[1] > tp[0]:
            matched_durs.append(tp[1] - tp[0])
            matched_lens.append(max(1, len(tokens[idx])))
    if matched_durs:
        _sd = sorted(matched_durs)
        med_dur = _sd[len(_sd) // 2]
        avg_len = sum(matched_lens) / float(len(matched_lens))
    else:
        med_dur, avg_len = 0.3, 1.0
    avg_len = max(1.0, avg_len)

    def _est_dur(k):
        return max(0.06, med_dur * max(1, len(tokens[k])) / avg_len)

    def _seg_ideal(seg_start, seg_end):
        return sum(_est_dur(k) for k in range(seg_start, seg_end))

    def _distribute(seg_start, seg_end, left, right):
        weights = [max(1, len(tokens[k])) for k in range(seg_start, seg_end)]
        total = float(sum(weights)) or 1.0
        span = max(0.01, right - left)
        cur = left
        for off, k in enumerate(range(seg_start, seg_end)):
            d = span * weights[off] / total
            times[k] = [cur, cur + d]
            cur += d

    for a, b, ls, le in line_spans:
        valid_window = le > ls
        if not any(times[k] is not None for k in range(a, b)):
            ideal = _seg_ideal(a, b)
            if valid_window:
                left, right = ls, le
            else:
                left, right = _prev_time(a), _next_time(b)
                if left is None and right is None:
                    left, right = 0.0, max(0.1, ideal)
                elif left is None:
                    left = max(0.0, right - max(0.1, ideal))
                elif right is None:
                    right = left + max(0.1, ideal)
            _distribute(a, b, left, right)
            continue
        i = a
        while i < b:
            if times[i] is not None:
                i += 1
                continue
            seg_start = i
            while i < b and times[i] is None:
                i += 1
            seg_end = i
            k_count = seg_end - seg_start
            ideal = _seg_ideal(seg_start, seg_end)
            prev_i = (
                seg_start - 1
                if seg_start > a and times[seg_start - 1] is not None
                else None
            )
            next_i = (
                seg_end
                if seg_end < b and times[seg_end] is not None
                else None
            )
            prev_end = (
                times[prev_i][1] if prev_i is not None
                else _prev_time(seg_start)
            )
            next_start = (
                times[next_i][0] if next_i is not None
                else _next_time(seg_end)
            )
            if prev_end is not None:
                gap_l = prev_end
            elif valid_window:
                gap_l = ls
            elif next_start is not None:
                gap_l = max(0.0, next_start - ideal)
            else:
                gap_l = 0.0
            if next_start is not None:
                gap_r = next_start
            elif valid_window and le > gap_l:
                gap_r = le
            else:
                gap_r = gap_l + ideal
            gap = max(0.0, gap_r - gap_l)
            min_gap = max(0.06 * k_count, 0.05)
            if gap >= min_gap:
                span = min(ideal, gap)
                if prev_i is None and next_start is not None:
                    left, right = gap_r - span, gap_r
                else:
                    left, right = gap_l, gap_l + span
                _distribute(seg_start, seg_end, left, right)
                continue
            borrowed = False
            if next_i is not None and times[next_i] is not None:
                ns, ne = times[next_i]
                dur = ne - ns
                if dur > 0.1:
                    take = min(
                        ideal,
                        max(0.05 * k_count, dur * 0.5),
                        max(0.05, dur - 0.05),
                    )
                    if take > 0.02:
                        times[next_i] = [ns + take, ne]
                        _distribute(seg_start, seg_end, ns, ns + take)
                        borrowed = True
            if not borrowed and prev_i is not None and times[prev_i] is not None:
                ps, pe = times[prev_i]
                dur = pe - ps
                if dur > 0.1:
                    take = min(
                        ideal,
                        max(0.05 * k_count, dur * 0.5),
                        max(0.05, dur - 0.05),
                    )
                    if take > 0.02:
                        times[prev_i] = [ps, pe - take]
                        _distribute(seg_start, seg_end, pe - take, pe)
                        borrowed = True
            if not borrowed:
                if valid_window and prev_i is None and next_i is None:
                    left, right = ls, le
                elif next_start is not None:
                    span = max(min_gap, ideal)
                    if next_start > span:
                        left, right = next_start - span, next_start
                    else:
                        left, right = 0.0, max(span, 0.05 * k_count)
                elif prev_end is not None:
                    left, right = prev_end, prev_end + max(min_gap, ideal)
                elif valid_window:
                    left, right = ls, le
                else:
                    left, right = 0.0, max(0.1, ideal)
                _distribute(seg_start, seg_end, left, right)

    words = []
    prev_start = 0.0
    dur = float(duration) if duration and float(duration) > 0 else None
    for tok, tpair in zip(tokens, times):
        if tpair is None:
            continue
        st, en = float(tpair[0]), float(tpair[1])
        st = max(0.0, st, prev_start)
        if dur is not None:
            st = min(st, dur)
        if not math.isfinite(en) or en <= st:
            en = st + 0.05
        if dur is not None:
            st = min(st, max(0.0, dur - 0.01))
            en = min(max(en, st + 0.01), dur)
        prev_start = st
        words.append({
            "text": tok,
            "start": round(st, 3),
            "end": round(en, 3),
        })
    if return_orig_end:
        return words, last_orig_idx + 1
    return words


def _asr_map_corrected_words(corrected_lines, orig_words, duration, language):
    """Map LLM-corrected lyric lines globally onto ASR word timestamps.

    Kept for backward compatibility and as fallback when ``source_ids`` are
    not present or non-monotonic.
    """
    lang_base = _asr_lang_base(language)
    tokens = []
    line_spans = []
    for line in corrected_lines or []:
        text = str(line.get("text") or "").strip()
        toks = _asr_tokenize_line(text, lang_base)
        if not toks:
            continue
        ls = float(line.get("start") or 0.0)
        le = float(line.get("end") or 0.0)
        if not math.isfinite(ls):
            ls = 0.0
        if not math.isfinite(le):
            le = 0.0
        if duration and float(duration) > 0:
            dur = float(duration)
            ls = max(0.0, min(dur, ls))
            le = max(0.0, min(dur, le))
        a = len(tokens)
        tokens.extend(toks)
        line_spans.append((a, len(tokens), ls, le))
    return _align_tokens_to_words(
        tokens, orig_words, lang_base, duration=duration, line_spans=line_spans
    )


def _norm_script_text(text):
    return "".join(
        ch for ch in unicodedata.normalize("NFKC", text or "").lower()
        if ch.isalnum()
    )


def _has_stray_latin_in_cjk(corr_text, raw_text, lrc_norm):
    """Detect stray single-letter Latin artifacts like 'A' inside CJK lines."""
    cjk_cnt = sum(1 for ch in corr_text if _asr_is_cjk_ch(ch) or 0xAC00 <= ord(ch) <= 0xD7A3)
    if cjk_cnt < 3:
        return False
    latin_tokens = re.findall(r"[A-Za-z]+", corr_text)
    raw_latin = set(w.lower() for w in re.findall(r"[A-Za-z]+", raw_text))
    for lt in latin_tokens:
        low = lt.lower()
        if len(lt) == 1 and low not in raw_latin and low not in (lrc_norm or ""):
            return True
    return False


def _line_drift_rejected(corr_text, pool_words, lang_base, lrc_norm):
    """Guard against wild per-line hallucination when source_ids anchor a line."""
    raw_text = " ".join(str(w.get("text") or "") for w in pool_words)
    if _has_stray_latin_in_cjk(corr_text, raw_text, lrc_norm):
        return True
    corr_norm = _norm_script_text(corr_text)
    if corr_norm and lrc_norm and corr_norm in lrc_norm:
        return False
    corr_toks = _asr_tokenize_line(corr_text, lang_base)
    raw_toks = [str(w.get("text") or "") for w in pool_words]
    if not corr_toks or not raw_toks:
        return False
    ck = "".join(_asr_align_keys(corr_toks, lang_base))
    rk = "".join(_asr_align_keys(raw_toks, lang_base))
    if not ck or not rk:
        return False
    sim = difflib.SequenceMatcher(None, ck, rk, autojunk=False).ratio()
    ratio = len(ck) / float(max(1, len(rk)))
    if sim < 0.15 and (ratio > 2.5 or ratio < 0.35):
        return True
    return False


_OPENCC_T2S = None
_OPENCC_LOCK = threading.Lock()


def _zh_to_simplified(text):
    """Deterministically convert Traditional Chinese to Simplified Chinese."""
    s = str(text or "")
    if not s:
        return s
    global _OPENCC_T2S
    if _OPENCC_T2S is None:
        with _OPENCC_LOCK:
            if _OPENCC_T2S is None:
                try:
                    from opencc import OpenCC

                    _OPENCC_T2S = OpenCC("t2s")
                except Exception:
                    _OPENCC_T2S = False
    if _OPENCC_T2S:
        try:
            s = _OPENCC_T2S.convert(s)
        except Exception:
            pass
    # OpenCC t2s leaves 著 unchanged (for 著作/著名); in lyrics 著 after verbs
    # (哭著/說著/看著) is almost always Simplified 着.
    return re.sub(
        r"(?<![显顯原名编編合论論巨专專])著(?![名作称稱述])",
        "着",
        s,
    )


def _split_overlong_line_words(line_words, lang_base):
    """Break a line on internal vocal pauses (> 0.65s) and recursively split
    lines that exceed karaoke length/duration caps at the best boundary."""
    if not line_words:
        return []
    fam = lang_base if lang_base in ("ja", "zh") else None
    if lang_base in ("zh", "ja"):
        max_chars, max_dur, min_toks = 16, 6.8, 2
    elif lang_base == "ko":
        max_chars, max_dur, min_toks = 32, 6.8, 2
    else:
        max_chars, max_dur, min_toks = 46, 6.8, 2

    # 1. Split first on clear vocal pauses inside merged lines.
    pause_groups = []
    cur = [line_words[0]]
    for w in line_words[1:]:
        if float(w["start"]) - float(cur[-1]["end"]) > 0.65:
            pause_groups.append(cur)
            cur = [w]
        else:
            cur.append(w)
    if cur:
        pause_groups.append(cur)

    def _split_rec(seg):
        joined = _join_cjk_words(seg, fam)[0]
        dur = float(seg[-1]["end"]) - float(seg[0]["start"])
        if (len(joined) <= max_chars and dur <= max_dur) or len(seg) < min_toks * 2:
            return [seg]
        # Cumulative char lengths for balance scoring.
        lengths = [len(w["text"]) for w in seg]
        total_len = max(1, sum(lengths))
        best_k = None
        best_score = -1e9
        prefix = lengths[0]
        for k in range(min_toks, len(seg) - min_toks + 1):
            gap = max(0.0, float(seg[k]["start"]) - float(seg[k - 1]["end"]))
            prev_t = str(seg[k - 1]["text"] or "").strip()
            next_t = str(seg[k]["text"] or "").strip()
            score = gap * 8.0
            if prev_t and prev_t[-1] in ".,!?;:、，。！？…":
                score += 4.0
            if (
                lang_base not in ("zh", "ja")
                and prev_t
                and any("a" <= c <= "z" or "A" <= c <= "Z" for c in prev_t)
                and next_t
                and next_t[0].isupper()
                and k >= 2
            ):
                score += 3.0
            right_len = total_len - prefix
            score -= (abs(prefix - right_len) / float(total_len)) * 2.5
            if score > best_score:
                best_score = score
                best_k = k
            prefix += lengths[k]
        if best_k is None:
            return [seg]
        return _split_rec(seg[:best_k]) + _split_rec(seg[best_k:])

    out = []
    for grp in pause_groups:
        out.extend(_split_rec(grp))
    return out


def _build_structured_line(line_words, lang_base, next_start=None):
    fam = lang_base if lang_base in ("ja", "zh") else None
    start = float(line_words[0]["start"])
    end = float(line_words[-1]["end"])
    if next_start is not None:
        end = min(end + 0.5, next_start) if next_start > end else end + 0.3
    else:
        end = end + 0.5
    return {
        "start": round(start, 3),
        "end": round(max(end, start + 0.5), 3),
        "text": _join_cjk_words(line_words, fam)[0],
        "words": [
            {
                "text": w["text"],
                "start": float(w["start"]),
                "end": float(w["end"]),
            }
            for w in line_words
        ],
    }


def _asr_map_corrected_lines(
    corrected_lines, input_lines, orig_words, duration, language, lrc_text=None
):
    """Map LLM-corrected lines onto ASR word timestamps while preserving
    line boundaries via ``source_ids``.

    Returns ``(words, lines)`` where ``words`` is the flat monotonic list for
    ``transcript.json`` and ``lines`` is the structured list for
    ``lines_asr.json``.
    """
    lang_base = _asr_lang_base(language)
    n_in = len(input_lines or [])
    has_ids = bool(corrected_lines) and all(
        isinstance(line.get("source_ids"), list) for line in corrected_lines
    )
    if not has_ids or n_in == 0:
        words = _asr_map_corrected_words(
            corrected_lines, orig_words, duration, language
        )
        from backend.services.lyrics_render import _words_to_lines

        return words, (_words_to_lines(words) if words else None)

    lrc_norm = _norm_script_text(lrc_text or "")

    # Partition corrected lines into contiguous groups sharing anchored input ids
    # or unanchored inserted lines (source_ids == []).
    groups = []
    for cl in corrected_lines:
        sids = sorted({
            int(i) for i in (cl.get("source_ids") or [])
            if isinstance(i, int) and 0 <= int(i) < n_in
        })
        text = str(cl.get("text") or "").strip()
        if not text:
            continue
        if not sids:
            groups.append({"sids": [], "items": [{"text": text, "start": cl.get("start"), "end": cl.get("end")}]})
            continue
        if groups:
            last_anchored = next(
                (g for g in reversed(groups) if g["sids"]), None
            )
            if last_anchored is not None:
                prev_max = max(last_anchored["sids"])
                cur_min = min(sids)
                if (set(sids) & set(last_anchored["sids"])) or (
                    cur_min < prev_max and prev_max - cur_min <= 2
                ):
                    if groups[-1] is last_anchored:
                        last_anchored["sids"] = sorted(
                            set(last_anchored["sids"]) | set(sids)
                        )
                        last_anchored["items"].append({
                            "text": text,
                            "start": cl.get("start"),
                            "end": cl.get("end"),
                        })
                        continue
                if cur_min < prev_max:
                    # Significantly non-monotonic ids: fall back to global alignment.
                    words = _asr_map_corrected_words(
                        corrected_lines, orig_words, duration, language
                    )
                    from backend.services.lyrics_render import _words_to_lines

                    return words, (_words_to_lines(words) if words else None)
        groups.append({"sids": sids, "items": [{"text": text, "start": cl.get("start"), "end": cl.get("end")}]})

    if not groups:
        return [], None

    flat_orig = []
    line_ranges = []
    for il in input_lines:
        lw = il.get("words") or []
        a = len(flat_orig)
        flat_orig.extend(lw)
        line_ranges.append((a, len(flat_orig)))
    orig_cursor = 0

    per_line_words = []
    for gi, grp in enumerate(groups):
        if grp["sids"]:
            s_lo = grp["sids"][0]
            s_hi = grp["sids"][-1]
            raw_lo = line_ranges[s_lo][0]
            raw_hi = line_ranges[s_hi][1]
            prev_lo = line_ranges[max(0, s_lo - 1)][0]
            pool_start = max(orig_cursor, prev_lo) if s_lo > 0 else orig_cursor
            if pool_start >= raw_hi:
                pool_start = raw_lo
            lookahead_hi = (
                min(len(flat_orig), raw_hi + 3, line_ranges[s_hi + 1][1])
                if s_hi + 1 < n_in
                else raw_hi
            )
            pool_words = flat_orig[pool_start:lookahead_hi]
            if not pool_words:
                continue
            combined_text = " ".join(it["text"] for it in grp["items"])
            if _line_drift_rejected(combined_text, pool_words, lang_base, lrc_norm):
                # Revert only this hallucinated/drifted group to raw ASR lines.
                for sid in grp["sids"]:
                    a_sid, b_sid = line_ranges[sid]
                    rw = list(flat_orig[max(orig_cursor, a_sid):b_sid])
                    if rw:
                        per_line_words.append(rw)
                orig_cursor = max(orig_cursor, raw_hi)
                continue
            grp_tokens = []
            grp_spans = []
            ls_pool = float(pool_words[0]["start"])
            end_anchor_idx = max(pool_start, min(lookahead_hi - 1, raw_hi - 1))
            le_pool = float(flat_orig[end_anchor_idx]["end"])
            for it in grp["items"]:
                toks = _asr_tokenize_line(it["text"], lang_base)
                if not toks:
                    continue
                a = len(grp_tokens)
                grp_tokens.extend(toks)
                grp_spans.append((a, len(grp_tokens), ls_pool, le_pool))
            if not grp_tokens:
                continue
            mapped, matched_rel_end = _align_tokens_to_words(
                grp_tokens,
                pool_words,
                lang_base,
                duration=duration,
                line_spans=grp_spans,
                return_orig_end=True,
            )
            if matched_rel_end > 0:
                orig_cursor = max(orig_cursor, pool_start + matched_rel_end)
            for a, b, _ls, _le in grp_spans:
                lw = mapped[a:b]
                if lw:
                    per_line_words.extend(_split_overlong_line_words(lw, lang_base))
        else:
            # Restored line with source_ids == []: distribute across [start, end]
            # clamped between surrounding anchored timestamps.
            prev_end = (
                per_line_words[-1][-1]["end"]
                if per_line_words
                else 0.0
            )
            next_start = None
            for ng in groups[gi + 1:]:
                if ng["sids"]:
                    nw = input_lines[ng["sids"][0]].get("words") or []
                    if nw:
                        next_start = float(nw[0]["start"])
                        break
            if duration and float(duration) > 0:
                dur_f = float(duration)
                next_start = dur_f if next_start is None else min(dur_f, next_start)
            for it in grp["items"]:
                toks = _asr_tokenize_line(it["text"], lang_base)
                if not toks:
                    continue
                try:
                    ls = float(it.get("start") or prev_end)
                    le = float(it.get("end") or (ls + max(0.5, 0.25 * len(toks))))
                except Exception:
                    ls = prev_end
                    le = prev_end + max(0.5, 0.25 * len(toks))
                if not math.isfinite(ls):
                    ls = prev_end
                if not math.isfinite(le) or le <= ls:
                    le = ls + max(0.4, 0.2 * len(toks))
                ls = max(prev_end, ls)
                if next_start is not None:
                    le = min(le, next_start)
                if le <= ls + 0.05:
                    continue
                weights = [max(1, len(t)) for t in toks]
                tot = float(sum(weights)) or 1.0
                span = le - ls
                cur = ls
                lw = []
                for off, t in enumerate(toks):
                    d = span * weights[off] / tot
                    lw.append({
                        "text": t,
                        "start": round(cur, 3),
                        "end": round(cur + d, 3),
                    })
                    cur += d
                prev_end = le
                per_line_words.extend(_split_overlong_line_words(lw, lang_base))

    # Enforce strict monotonic starts across lines (+ Simplified Chinese for zh).
    flat_words = []
    final_line_words = []
    prev_st = 0.0
    dur = float(duration) if duration and float(duration) > 0 else None
    for lw in per_line_words:
        cleaned = []
        for w in lw:
            st = max(0.0, float(w["start"]), prev_st)
            en = float(w["end"])
            if dur is not None:
                st = min(st, max(0.0, dur - 0.01))
            if not math.isfinite(en) or en <= st:
                en = st + 0.05
            if dur is not None:
                en = min(max(en, st + 0.01), dur)
            prev_st = st
            wtxt = _zh_to_simplified(w["text"]) if lang_base == "zh" else w["text"]
            nw = {"text": wtxt, "start": round(st, 3), "end": round(en, 3)}
            cleaned.append(nw)
            flat_words.append(nw)
        if cleaned:
            final_line_words.append(cleaned)

    out_lines = []
    for i, lw in enumerate(final_line_words):
        nxt_s = (
            float(final_line_words[i + 1][0]["start"])
            if i + 1 < len(final_line_words)
            else None
        )
        out_lines.append(_build_structured_line(lw, lang_base, next_start=nxt_s))
    return flat_words, out_lines


def _prepare_correction_audio(audio_src, tmp_dir):
    """Encode ``audio_src`` to a compact 16 kHz mono WAV for Gemini upload."""
    if not audio_src or not os.path.exists(audio_src):
        return None
    import shutil
    import subprocess

    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    base_dir = tmp_dir or os.path.dirname(audio_src)
    out_wav = os.path.join(base_dir, f".llm_corr_{os.getpid()}_{threading.get_ident()}.wav")
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(
            subprocess, "IDLE_PRIORITY_CLASS", 0x00000040
        )
    try:
        subprocess.run(
            [
                ffmpeg, "-y", "-v", "error", "-i", audio_src,
                "-vn", "-ar", "16000", "-ac", "1", out_wav,
            ],
            check=True,
            **kwargs,
        )
        if os.path.exists(out_wav) and os.path.getsize(out_wav) > 0:
            return out_wav
    except Exception as e:
        print(f"[preprocess] LLM audio prep failed: {e}", flush=True)
        try:
            if os.path.exists(out_wav):
                os.remove(out_wav)
        except Exception:
            pass
    return None


def _llm_correct_asr_words(
    track,
    words,
    llm=None,
    duration=None,
    enabled=None,
    lrc_text=None,
    cc_text=None,
    audio_path=None,
    use_audio=None,
    use_lrc=None,
    use_cc=None,
    models=None,
    return_details=False,
    tmp_dir=None,
    language_override=None,
):
    """Ask Gemini to correct ASR lyrics using optional LRC/manual-CC reference,
    optional recording audio, song knowledge, and timestamped lines, then
    map corrected text back onto word-level timestamps while preserving
    line groupings.

    Returns ``(words, lines)`` normally (or ``(words, lines, meta)`` when
    ``return_details=True``), or ``None`` if disabled/failed.
    """
    if enabled is None:
        enabled = _llm_asr_correction_enabled()
    if not words or not enabled:
        return None
    if use_lrc is None:
        use_lrc = _llm_asr_lrc_enabled()
    if use_cc is None:
        use_cc = _llm_asr_cc_enabled()

    lrc_clean = str(lrc_text or "").strip() if use_lrc else ""
    cc_clean = str(cc_text or "").strip() if use_cc else ""
    has_ref = bool(lrc_clean or cc_clean)
    if use_audio is None:
        audio_mode = _llm_asr_audio_mode()
        use_audio = (audio_mode == "always") or (audio_mode == "auto" and not has_ref)

    title = str((llm or {}).get("title") or getattr(track, "title", "") or "")
    artist = str((llm or {}).get("artist") or getattr(track, "artist", "") or "")
    language = str(language_override or (llm or {}).get("language") or "")
    if not language:
        prefs = _detect_song_language(f"{title} {artist}")
        language = prefs[0] if prefs else ""
    if _asr_lang_base(language) == "zh":
        if lrc_clean:
            lrc_clean = _zh_to_simplified(lrc_clean)
        if cc_clean:
            cc_clean = _zh_to_simplified(cc_clean)
    input_lines = _pregroup_asr_words(words)
    if not input_lines:
        return None

    dur = None
    for cand in (duration, getattr(track, "duration", None)):
        if cand:
            try:
                dur = float(cand)
                if dur > 0:
                    break
            except Exception:
                pass
    if dur is None:
        try:
            dur = max(float(w.get("end", 0.0)) for w in words) + 5.0
        except Exception:
            dur = None

    inp = [
        {
            "id": line["id"],
            "start": round(float(line["start"]), 2),
            "end": round(float(line["end"]), 2),
            "text": str(line["text"]),
        }
        for line in input_lines
    ]

    if lrc_clean:
        ref_clean = lrc_clean
        ref_kind = "lrc"
        reference_block = (
            "Reference lyrics (official/LRCLIB text; timing may differ from this "
            "recording, and some sections may be cut or repeated differently):\n"
            + ref_clean
            + "\n"
        )
    elif cc_clean:
        ref_clean = cc_clean
        ref_kind = "cc"
        reference_block = (
            "Reference lyrics (YouTube manual CC captions; note that YouTube CC "
            "sometimes translates mixed-language hooks into the main language "
            "or includes non-lyric title/credit lines — always keep the original "
            "sung words/language from the ASR/audio and ignore credits):\n"
            + ref_clean
            + "\n"
        )
    else:
        ref_clean = ""
        ref_kind = "none"
        reference_block = ""

    corr_wav = None
    uploaded_name = ""
    file_part = None
    key = _gemini_api_key()
    if use_audio and audio_path and key:
        corr_wav = _prepare_correction_audio(audio_path, tmp_dir)

    audio_instruction = (
        "The recording's audio is attached. Listen carefully to verify the "
        "actual sung words, distinguish spoken MV dialogue/noise from singing, "
        "and confirm repeated or omitted sections."
        if corr_wav
        else ""
    )

    prompt = _LLM_ASR_CORRECT_PROMPT.format(
        title=title,
        artist=artist,
        language=language or "unknown",
        duration=(round(dur, 2) if dur else "unknown"),
        audio_instruction=audio_instruction,
        reference_block=reference_block,
        input_json=json.dumps(inp, ensure_ascii=False),
    )

    usage_meta = {}
    try:
        if corr_wav:
            try:
                from backend.services.gemini_transcribe import (
                    _delete_uploaded_file,
                    _upload_audio,
                )

                uri, uploaded_name, mime = _upload_audio(
                    corr_wav, key, timeout=180, retries=2, mime="audio/wav"
                )
                file_part = {"fileData": {"fileUri": uri, "mimeType": mime}}
            except Exception as e:
                print(
                    f"[preprocess] LLM audio upload skipped for '{title}': {e}",
                    flush=True,
                )
                file_part = None

        with _LLM_CORRECT_API_LOCK:
            model, text = _gemini_json_generate(
                prompt,
                models=(models or _llm_correction_models(with_reference=has_ref)),
                response_schema=_LLM_ASR_RESPONSE_SCHEMA,
                file_part=file_part,
                usage_out=usage_meta,
                timeout=(75 if file_part else 45),
            )
    finally:
        if uploaded_name and key:
            try:
                from backend.services.gemini_transcribe import _delete_uploaded_file

                _delete_uploaded_file(uploaded_name, key)
            except Exception:
                pass
        if corr_wav:
            try:
                os.remove(corr_wav)
            except Exception:
                pass

    if not text:
        return None
    data = _extract_json_value(text)
    if isinstance(data, dict):
        raw_lines = data.get("lines") or []
    elif isinstance(data, list):
        raw_lines = data
    else:
        raw_lines = []
    corrected_lines = []
    for line in raw_lines:
        if not isinstance(line, dict):
            continue
        ltext = str(line.get("text") or "").strip()
        if _asr_lang_base(language) == "zh" and ltext:
            ltext = _zh_to_simplified(ltext)
        if not ltext:
            continue
        entry = {
            "start": line.get("start", 0.0),
            "end": line.get("end", 0.0),
            "text": ltext,
        }
        if isinstance(line.get("source_ids"), list):
            entry["source_ids"] = line["source_ids"]
        corrected_lines.append(entry)
    if not corrected_lines:
        return None

    corrected_words, structured_lines = _asr_map_corrected_lines(
        corrected_lines,
        input_lines,
        words,
        dur,
        language,
        lrc_text=ref_clean,
    )
    if not corrected_words:
        return None
    if len(corrected_words) < max(1, int(len(words) * 0.25)) or len(corrected_words) > max(20, len(words) * 4):
        print(
            f"[preprocess] LLM ASR correction rejected for '{title}': "
            f"token count {len(corrected_words)} vs ASR {len(words)}",
            flush=True,
        )
        return None
    print(
        f"[preprocess] LLM ASR corrected '{title}': "
        f"{len(words)} -> {len(corrected_words)} words ({model}, "
        f"audio={bool(file_part)}, ref={ref_kind})",
        flush=True,
    )
    if return_details:
        usage_meta["used_audio"] = bool(file_part)
        usage_meta["used_lrc"] = bool(lrc_clean)
        usage_meta["used_cc"] = bool(cc_clean and not lrc_clean)
        usage_meta["ref_kind"] = ref_kind
        return corrected_words, structured_lines, usage_meta
    return corrected_words, structured_lines


class _AsrCorrectionJob:
    """Run optional LLM ASR correction on a background thread so its API
    call overlaps separation."""

    def __init__(
        self,
        track,
        raw_words,
        llm=None,
        duration=None,
        lrc_text=None,
        cc_text=None,
        audio_path=None,
        tmp_dir=None,
        language_override=None,
    ):
        self.track = track
        self.raw_words = raw_words
        self.llm = llm
        self.duration = duration
        self.lrc_text = lrc_text
        self.cc_text = cc_text
        self.audio_path = audio_path
        self.tmp_dir = tmp_dir
        self.language_override = language_override
        self.result = None
        self.lines_result = None
        self.error = None
        self._done = threading.Event()
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="asr-llm-correct"
        )

    def start(self):
        self._thread.start()
        return self

    def _run(self):
        try:
            res = _llm_correct_asr_words(
                self.track,
                self.raw_words,
                llm=self.llm,
                duration=self.duration,
                enabled=True,
                lrc_text=self.lrc_text,
                cc_text=self.cc_text,
                audio_path=self.audio_path,
                tmp_dir=self.tmp_dir,
                language_override=self.language_override,
            )
            if isinstance(res, tuple):
                self.result, self.lines_result = res[0], res[1]
            else:
                self.result = res
                self.lines_result = None
        except Exception as e:
            self.error = e
            print(
                f"[preprocess] LLM ASR correction failed for "
                f"{getattr(self.track, 'title', '')}: {e}",
                flush=True,
            )
        finally:
            self._done.set()

    def wait(self):
        if self._done.is_set():
            self._thread.join(timeout=1.0)
        elif self._thread.is_alive():
            self._thread.join()
        return self.result


def _llm_parse(track, description=""):
    """Port of extension fetchLlmParse (direct Gemini transport only):
    {artist, title, language} or None. Key via header, never logged."""
    if not _gemini_api_key():
        return None
    duration = getattr(track, "duration", None)
    prompt = (
        _LLM_PARSE_PROMPT
        + "\n\nVideo title: " + str(getattr(track, "title", "") or "")[:300]
        + "\nChannel: " + str(getattr(track, "artist", "") or "")[:200]
        + "\nDescription: " + str(description or "")[:1500]
        + "\nDuration seconds: " + (str(duration) if duration else "unknown")
    )
    _model, text = _gemini_json_generate(
        prompt,
        models=[DEFAULT_LLM_PARSE_MODEL, "gemini-3.8-flash"],
        max_output_tokens=1024,
        timeout=12,
        response_schema=_LLM_PARSE_SCHEMA,
        rpm_wait_budget=5.0,
    )
    if not text:
        return None
    parsed = _extract_json_value(text)
    if not isinstance(parsed, dict):
        return None
    title = str(parsed.get("title") or "").strip()
    if not title:
        return None
    lang_raw = str(parsed.get("language") or "").strip().lower()
    result = {
        "artist": str(parsed.get("artist") or "").strip(),
        "title": title,
        "language": lang_raw if re.fullmatch(r"[a-z]{2,3}(-[a-z0-9]+)?", lang_raw) else "",
    }
    print(f"[preprocess] LLM parse: {result}", flush=True)
    return result
