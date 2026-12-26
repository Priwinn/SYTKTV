"""Gemini Transcribe 1 API ASR with word timestamps and speaker diarization.

Uploads a WAV file via the Gemini Files API and requests ``gemini-transcribe-1``
with ``wordTimestamp: true`` and (by default) ``diarization: true``. Returns
words in the same shape as the local Cohere ASR path:
``[{"text": str, "start": float, "end": float, "speaker": str}, ...]``
(``speaker`` is omitted when the API did not return a speaker label).
"""

import http.client
import json
import os
import random
import re
import time
import urllib.error
import urllib.request

from backend.services.asr_config import GEMINI_TRANSCRIBE_MODEL

_GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
_GEMINI_UPLOAD_URL = "https://generativelanguage.googleapis.com/upload/v1beta/files"
_RETRY_HTTP_CODES = {429, 500, 502, 503, 504}
# Raised while reading a response, outside urllib's URLError wrapping.
_TRANSIENT_ERRORS = (TimeoutError, ConnectionError, http.client.HTTPException)


class GeminiTranscribeError(RuntimeError):
    """Raised when Gemini Transcribe 1 cannot produce a timestamped transcript."""


class GeminiNoWordsError(GeminiTranscribeError):
    """Raised when Gemini answered, but without any timestamped words."""


def _api_key(api_key=None):
    if api_key:
        return str(api_key).strip()
    from backend.services.lyrics_llm import _gemini_api_key

    return _gemini_api_key()


def _http_error_message(exc):
    try:
        body = exc.read().decode("utf-8", "replace").strip()
    except Exception:
        body = ""
    if len(body) > 300:
        body = body[:300] + "..."
    return f"HTTP {exc.code}" + (f": {body}" if body else "")


def _backoff_sleep(attempt, base=1.5, cap=30.0, retry_after=None):
    """Exponential backoff with +/-20% jitter, honoring Retry-After if larger."""
    delay = min(float(cap), float(base) * (2 ** max(0, int(attempt))))
    delay *= random.uniform(0.8, 1.2)
    if retry_after is not None:
        try:
            delay = max(delay, min(float(cap), float(retry_after)))
        except Exception:
            pass
    time.sleep(max(0.1, delay))


def _urlopen_json(url, data, headers, method, timeout, retries):
    """Open a JSON API request, retrying transient HTTP errors with exponential backoff."""
    last_error = None
    for attempt in range(max(1, int(retries) + 1)):
        req = urllib.request.Request(
            url, data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                return json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as exc:
            last_error = GeminiTranscribeError(_http_error_message(exc))
            if exc.code in _RETRY_HTTP_CODES and attempt < retries:
                ra = exc.headers.get("Retry-After") if exc.headers else None
                _backoff_sleep(attempt, retry_after=ra)
                continue
            raise last_error from exc
        except urllib.error.URLError as exc:
            last_error = GeminiTranscribeError(f"network error: {exc.reason}")
            if attempt < retries:
                _backoff_sleep(attempt)
                continue
            raise last_error from exc
        except _TRANSIENT_ERRORS as exc:
            last_error = GeminiTranscribeError(f"network error: {exc!r}")
            if attempt < retries:
                _backoff_sleep(attempt)
                continue
            raise last_error from exc
    raise last_error or GeminiTranscribeError("request failed")


def _infer_audio_mime(path):
    ext = os.path.splitext(str(path or ""))[1].lower()
    if ext == ".mp3":
        return "audio/mp3"
    if ext == ".ogg":
        return "audio/ogg"
    if ext == ".flac":
        return "audio/flac"
    if ext in (".m4a", ".aac"):
        return "audio/aac"
    return "audio/wav"


def _upload_audio(path, api_key, timeout=300, retries=3, mime=None):
    """Upload an audio file with resumable upload; returns (uri, name, mime)."""
    mime = mime or _infer_audio_mime(path)
    display_name = os.path.basename(path)
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        raise GeminiTranscribeError(f"cannot read audio file: {exc}") from exc

    start_headers = {
        "Content-Type": "application/json; charset=UTF-8",
        "x-goog-api-key": api_key,
        "X-Goog-Upload-Protocol": "resumable",
        "X-Goog-Upload-Command": "start",
        "X-Goog-Upload-Header-Content-Length": str(size),
        "X-Goog-Upload-Header-Content-Type": mime,
    }
    start_body = json.dumps({"file": {"displayName": display_name}}).encode("utf-8")
    last_error = None
    upload_url = ""
    for attempt in range(max(1, int(retries) + 1)):
        req = urllib.request.Request(
            _GEMINI_UPLOAD_URL + "?uploadType=resumable",
            data=start_body,
            headers=start_headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                upload_url = resp.headers.get("x-goog-upload-url") or ""
            if upload_url:
                break
            last_error = GeminiTranscribeError("upload start returned no upload URL")
        except urllib.error.HTTPError as exc:
            last_error = GeminiTranscribeError(_http_error_message(exc))
            if exc.code in _RETRY_HTTP_CODES and attempt < retries:
                ra = exc.headers.get("Retry-After") if exc.headers else None
                _backoff_sleep(attempt, retry_after=ra)
                continue
            raise last_error from exc
        except urllib.error.URLError as exc:
            last_error = GeminiTranscribeError(f"network error: {exc.reason}")
            if attempt < retries:
                _backoff_sleep(attempt)
                continue
            raise last_error from exc
        except _TRANSIENT_ERRORS as exc:
            last_error = GeminiTranscribeError(f"network error: {exc!r}")
            if attempt < retries:
                _backoff_sleep(attempt)
                continue
            raise last_error from exc
    if not upload_url:
        raise last_error or GeminiTranscribeError("upload start failed")

    with open(path, "rb") as f:
        audio_bytes = f.read()
    put_headers = {
        "Content-Length": str(len(audio_bytes)),
        "X-Goog-Upload-Offset": "0",
        "X-Goog-Upload-Command": "upload, finalize",
    }
    data = _urlopen_json(
        upload_url, audio_bytes, put_headers, "PUT", timeout, retries
    )
    info = data.get("file", data) if isinstance(data, dict) else {}
    name = str(info.get("name") or "")
    uri = str(info.get("uri") or "")
    state = str(info.get("state") or "")

    # Usually ACTIVE immediately; poll briefly if the service is still
    # processing the uploaded file.
    for _ in range(30):
        if state == "ACTIVE" or not name:
            break
        time.sleep(1.0)
        poll_url = f"{_GEMINI_API_BASE}/{name}"
        info = _urlopen_json(
            poll_url, None,
            {"x-goog-api-key": api_key}, "GET", 60, 1,
        )
        uri = str(info.get("uri") or uri)
        state = str(info.get("state") or state)
    if not uri:
        raise GeminiTranscribeError("upload returned no file URI")
    if state and state != "ACTIVE":
        raise GeminiTranscribeError(f"uploaded file state is {state}")
    return uri, name, str(info.get("mimeType") or mime)


def _delete_uploaded_file(name, api_key):
    if not name:
        return
    try:
        req = urllib.request.Request(
            f"{_GEMINI_API_BASE}/{name}",
            headers={"x-goog-api-key": api_key},
            method="DELETE",
        )
        with urllib.request.urlopen(req, timeout=30):
            pass
    except Exception:
        pass


def _parse_offset(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("s"):
        text = text[:-1].strip()
    try:
        return float(text)
    except ValueError:
        pass
    match = re.fullmatch(
        r"(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m)?(\d+(?:\.\d+)?)s?",
        text,
    )
    if match:
        hours = float(match.group(1) or 0.0)
        minutes = float(match.group(2) or 0.0)
        seconds = float(match.group(3) or 0.0)
        return hours * 3600.0 + minutes * 60.0 + seconds
    return None


_COLLAPSE_RUN_WORDS = 12
_COLLAPSE_MAX_SPAN_SEC = 1.0


def _has_collapsed_timing(words):
    """True when a run of consecutive words is implausibly squeezed together."""
    if not words or len(words) < _COLLAPSE_RUN_WORDS:
        return False
    run = _COLLAPSE_RUN_WORDS
    for start_idx in range(0, len(words) - run + 1):
        chunk = words[start_idx:start_idx + run]
        try:
            span = float(chunk[-1]["end"]) - float(chunk[0]["start"])
        except Exception:
            continue
        if span < _COLLAPSE_MAX_SPAN_SEC:
            return True
    return False


def _parse_words(data):
    words = []
    for cand in (data.get("candidates") or [])[:1]:
        parts = ((cand.get("content") or {}).get("parts") or [])
        for part in parts:
            transcription = part.get("audioTranscription") or {}
            part_speaker = str(
                transcription.get("speakerLabel")
                or transcription.get("speaker_label")
                or part.get("speakerLabel")
                or part.get("speaker_label")
                or ""
            ).strip()
            for item in transcription.get("words") or []:
                text = str(item.get("word") or item.get("text") or "").strip()
                if not text:
                    continue
                start = _parse_offset(
                    item.get("startOffset", item.get("start_offset"))
                )
                end = _parse_offset(
                    item.get("endOffset", item.get("end_offset"))
                )
                if start is None or end is None:
                    continue
                if end < start:
                    end = start
                word = {
                    "text": text,
                    "start": round(float(start), 3),
                    "end": round(float(end), 3),
                }
                speaker = str(
                    item.get("speakerLabel") or item.get("speaker_label")
                    or part_speaker or ""
                ).strip()
                if speaker:
                    word["speaker"] = speaker
                words.append(word)
    words.sort(key=lambda w: (w["start"], w["end"]))
    return words


def transcribe_words(
    wav_path,
    api_key=None,
    timeout=300,
    retries=3,
    language_codes=None,
    diarization=True,
    allow_collapsed=False,
):
    """Transcribe ``wav_path`` with Gemini Transcribe 1 and word timestamps.

    When ``diarization`` is enabled (default), the request enables speaker
    diarization and each returned word carries the API's ``speakerLabel`` in
    an optional ``speaker`` field.

    Raises GeminiTranscribeError on missing key, upload/API failure, or when
    no timestamped words are returned (callers treat ASR as unavailable).
    """
    key = _api_key(api_key)
    if not key:
        raise GeminiTranscribeError("Gemini API key not configured")
    if not os.path.exists(wav_path):
        raise GeminiTranscribeError(f"audio file not found: {wav_path}")

    uploaded_name = ""
    try:
        uri, uploaded_name, mime = _upload_audio(
            wav_path, key, timeout=timeout, retries=retries
        )
        config = {"wordTimestamp": True}
        if diarization:
            config["diarization"] = True
        if language_codes:
            config["languageCodes"] = list(language_codes)
        body = json.dumps({
            "contents": [
                {
                    "parts": [
                        {
                            "fileData": {
                                "fileUri": uri,
                                "mimeType": mime,
                            }
                        }
                    ]
                }
            ],
            "generationConfig": {
                "audioTranscriptionConfig": config,
            },
        }).encode("utf-8")
        url = f"{_GEMINI_API_BASE}/models/{GEMINI_TRANSCRIBE_MODEL}:generateContent"
        data = _urlopen_json(
            url,
            body,
            {"Content-Type": "application/json", "x-goog-api-key": key},
            "POST",
            timeout,
            retries,
        )
        words = _parse_words(data)
        if not words:
            raise GeminiNoWordsError("no timestamped words returned")
        if _has_collapsed_timing(words) and not allow_collapsed:
            raise GeminiTranscribeError("collapsed word timestamps returned")
        return words
    finally:
        _delete_uploaded_file(uploaded_name, key)
