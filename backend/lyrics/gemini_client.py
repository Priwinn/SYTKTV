"""Gemini generateContent HTTP/SSE transport and JSON extraction."""

import json
import os
import re
import time
import urllib.error
import urllib.request

from backend.lyrics import config as _config
from backend.lyrics import gemini_quota as _gemini_quota


def _http_error_body(exc):
    try:
        return exc.read().decode("utf-8", "replace").strip()
    except Exception:
        return ""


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
    key = _config._gemini_api_key()
    if not key:
        return None, None
    chain = []
    for m in (models or _config._llm_correction_models(False)):
        m = _config._sanitize_api_key(m)
        if m and m not in chain:
            chain.append(m)
    if rpm_wait_budget is None:
        rpm_wait_budget = float(_config._parse_int_env("SYTKTV_LLM_RPM_WAIT_MAX_SEC", 20))
    if thinking_level is None:
        thinking_level = os.getenv("SYTKTV_LLM_THINKING_LEVEL", "LOW").strip().upper()
    if thinking_level in ("", "OFF", "NONE", "DEFAULT"):
        thinking_level = ""

    parts_in = []
    if file_part:
        parts_in.append(file_part)
    parts_in.append({"text": prompt})

    max_retries = _config._parse_int_env("SYTKTV_LLM_MODEL_RETRIES", 2)
    for model in chain:
        tokens = max_output_tokens
        cur_thinking = thinking_level
        use_stream = _config._should_stream_model(model) if stream is None else bool(stream)
        include_thoughts = use_stream
        for attempt in range(max_retries + 1):
            ok, reason = _gemini_quota._QUOTA_TRACKER.acquire(model, wait_budget=rpm_wait_budget)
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
                    _gemini_quota._QUOTA_TRACKER.record_success(model)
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
                    _gemini_quota._QUOTA_TRACKER.refund(model)
                    if include_thoughts:
                        include_thoughts = False
                    elif cur_thinking:
                        cur_thinking = "LOW" if cur_thinking == "MINIMAL" else ""
                    continue
                if e.code == 429:
                    ra = e.headers.get("Retry-After") if e.headers else None
                    is_daily, delay = _gemini_quota._QUOTA_TRACKER.record_429(
                        model, err_body, retry_after=ra
                    )
                    print(
                        f"[preprocess] LLM {model} 429 "
                        f"({'daily/0' if is_daily else f'cooldown {delay:.1f}s'})",
                        flush=True,
                    )
                    if not is_daily and attempt < max_retries and delay <= 8.0:
                        time.sleep(_gemini_quota._backoff_delay(attempt, base=max(1.0, delay), cap=8.0, min_delay=delay))
                        continue
                    break
                if e.code in (500, 502, 503, 504):
                    if attempt < max_retries:
                        wait_s = _gemini_quota._backoff_delay(attempt, base=1.0, cap=8.0)
                        time.sleep(wait_s)
                        continue
                    cd_s = _gemini_quota._QUOTA_TRACKER.record_transient_failure(model)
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
                    cd_s = _gemini_quota._QUOTA_TRACKER.record_transient_failure(model)
                    print(
                        f"[preprocess] LLM {model} timeout; cooldown {cd_s:.1f}s",
                        flush=True,
                    )
                else:
                    _gemini_quota._QUOTA_TRACKER.refund(model)
                    print(
                        f"[preprocess] LLM {model} network error: {e}",
                        flush=True,
                    )
                break
            except Exception as e:
                cd_s = _gemini_quota._QUOTA_TRACKER.record_transient_failure(model)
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
