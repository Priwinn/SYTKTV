"""LLM metadata parsing and optional ASR lyric correction."""

import difflib
import json
import math
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.request

from backend.services.lyrics_metadata import _detect_song_language
from backend.services.lyrics_render import _words_to_lines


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


_LLM_ASR_CORRECT_PROMPT = """You know many songs' official lyrics. Correct this noisy ASR transcript of the song below using your knowledge of this song's actual lyrics together with the transcript context and timestamps.

Song: {title}
Artist: {artist}
Language: {language}
Duration: {duration} seconds

Noisy ASR transcript lines (JSON):
{input_json}

Instructions:
- Fix misheard words, homophones, wrong characters, wrong spacing, and dropped/extra words using the song's actual lyrics. The ASR may also have missed repeated lines in choruses; restore them only when you are confident they belong at that point in the recording.
- Be conservative: only change lyrics when you are confident from the song's real lyrics or the surrounding context. Preserve the input wording when it is already correct or when you are unsure; do not invent or paraphrase lyrics.
- Keep the song's original language and script. Do not translate or romanize. For Chinese lyrics, always output Simplified Chinese characters (简体中文), even if the input/ASR text contains Traditional characters; never output Traditional Chinese. Preserve official contractions, colloquial forms, and loanwords, and use natural Korean spacing.
- Output each line with start/end timestamps in seconds, anchored to the input timestamps and adjusted monotonically when lines are split, merged, or restored, so lines cover when their words are sung.
- Return ONLY valid JSON of the form:
{{"lines": [{{"start": 12.34, "end": 15.67, "text": "corrected lyric line"}}, ...]}}
"""


def _llm_correction_models(with_reference=False):
    out = []
    defaults = (
        "gemini-3.5-flash",
        "gemini-3.5-flash-lite",
        "gemma-4-26b-a4b-it",
    )
    for m in (
        os.getenv("SYTKTV_LLM_CORRECT_MODEL", ""),
        os.getenv("SYTKTV_LLM_MODEL", ""),
    ) + defaults:
        m = _sanitize_api_key(m)
        if m and m not in out:
            out.append(m)
    return out


def _sanitize_api_key(k):
    v = str(k or "").strip()
    while len(v) >= 2 and ((v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'"))):
        v = v[1:-1].strip()
    return v


def _gemini_api_key():
    return _sanitize_api_key(
        os.getenv("SYTKTV_GEMINI_API_KEY", "") or os.getenv("GEMINI_API_KEY", "")
    )


_LLM_CORRECT_API_LOCK = threading.Lock()


def _llm_asr_correction_enabled():
    return os.getenv("SYTKTV_LLM_ASR_CORRECT", "1").strip().lower() not in (
        "0", "false", "no", "off", ""
    )


def _gemini_json_generate(prompt, models=None, max_output_tokens=16384, timeout=90):
    """Call the Gemini generateContent API with a JSON response and return
    (model, response_text) or (None, None). Retries transient HTTP errors and
    falls back through the model chain."""
    key = _gemini_api_key()
    if not key:
        return None, None
    chain = []
    for m in (models or _llm_correction_models(False)):
        m = _sanitize_api_key(m)
        if m and m not in chain:
            chain.append(m)
    for model in chain:
        tokens = max_output_tokens
        for attempt in range(2):
            try:
                body = json.dumps({
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {
                        "temperature": 0,
                        "maxOutputTokens": int(tokens),
                        "responseMimeType": "application/json",
                    },
                }).encode("utf-8")
                req = urllib.request.Request(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    data=body,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": key,
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    data = json.loads(r.read().decode("utf-8"))
                cand = (data.get("candidates") or [{}])[0]
                parts = (cand.get("content") or {}).get("parts") or []
                text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                if cand.get("finishReason") == "MAX_TOKENS" and attempt == 0 and tokens < 32768:
                    tokens = min(32768, tokens * 2)
                    continue
                if text.strip():
                    return model, text
                break
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503, 504) and attempt == 0:
                    time.sleep(1.5)
                    continue
                break
            except Exception:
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
    keys = []
    pinyin_cache = {}
    for tok in tokens:
        has_han = any(
            0x3400 <= ord(c) <= 0x9FFF or 0xF900 <= ord(c) <= 0xFAFF
            for c in tok
        )
        if lang_base == "zh" and has_han:
            if tok not in pinyin_cache:
                try:
                    from backend.services.romanization import romanize_groups

                    out = ""
                    for base, reading, _s, _l in romanize_groups(tok, "zh"):
                        if reading:
                            out += _asr_strip_tone(reading).replace(" ", "")
                        else:
                            out += _asr_norm_token(base)
                    pinyin_cache[tok] = out or _asr_norm_token(tok)
                except Exception:
                    pinyin_cache[tok] = _asr_norm_token(tok)
            keys.append(pinyin_cache[tok])
        else:
            keys.append(_asr_norm_token(tok))
    return keys


def _asr_map_corrected_words(corrected_lines, orig_words, duration, language):
    """Map LLM-corrected lyric lines onto Cohere word timestamps.

    Matched words keep Cohere's original word start/end times; inserted /
    changed token runs are interpolated from adjacent matched timings and
    the LLM-adjusted line timing window. Returns a monotonic word-timed
    list [{text, start, end}] for lines_asr.json / synthetic karaoke."""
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
    if not tokens:
        return []
    orig_texts = [str(w.get("text") or "") for w in (orig_words or [])]
    corr_keys = _asr_align_keys(tokens, lang_base)
    orig_keys = _asr_align_keys(orig_texts, lang_base)

    mapping = [None] * len(tokens)
    sm = difflib.SequenceMatcher(None, corr_keys, orig_keys, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                mapping[i1 + k] = j1 + k
        elif tag == "replace" and (i2 - i1) == (j2 - j1):
            for k in range(i2 - i1):
                mapping[i1 + k] = j1 + k

    times = [None] * len(tokens)
    for i, oi in enumerate(mapping):
        if oi is None or oi >= len(orig_words):
            continue
        w = orig_words[oi]
        try:
            st = float(w.get("start", 0.0))
            en = float(w.get("end", st))
        except Exception:
            continue
        if not (math.isfinite(st) and math.isfinite(en)):
            continue
        if en < st:
            st, en = en, st
        times[i] = [st, en]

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

    # Estimate how long an inserted token should last from matched tokens
    # (per-character duration for CJK, scaled by length for words). This
    # prevents a newly added leading syllable (e.g. 童 before 话) from
    # inheriting the entire line window and overlapping every word.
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
            # Whole line inserted/restored: use LLM line window when valid.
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
            seg_end = i  # exclusive
            k_count = seg_end - seg_start
            ideal = _seg_ideal(seg_start, seg_end)
            prev_i = (
                seg_start - 1
                if seg_start > a and times[seg_start - 1] is not None else None
            )
            next_i = (
                seg_end
                if seg_end < b and times[seg_end] is not None else None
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
                    # Leading insertion: end right at the next matched token.
                    left, right = gap_r - span, gap_r
                else:
                    left, right = gap_l, gap_l + span
                _distribute(seg_start, seg_end, left, right)
                continue
            # No usable gap (matched tokens touch): borrow a short slice
            # from an adjacent matched token instead of spanning the line.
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
    return words


def _llm_correct_asr_words(track, words, llm=None, duration=None, enabled=None):
    """Ask the LLM to correct Cohere ASR lyrics using its song knowledge and
    transcript context (metadata + timestamped lines; no LRCLIB reference),
    then map corrected text back onto word-level timestamps. Returns
    corrected word list or None (caller keeps raw Cohere words)."""
    if enabled is None:
        enabled = _llm_asr_correction_enabled()
    if not words or not enabled:
        return None
    title = str((llm or {}).get("title") or getattr(track, "title", "") or "")
    artist = str((llm or {}).get("artist") or getattr(track, "artist", "") or "")
    language = str((llm or {}).get("language") or "")
    if not language:
        prefs = _detect_song_language(f"{title} {artist}")
        language = prefs[0] if prefs else ""
    lines = _words_to_lines(words)
    if not lines:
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
            "start": round(float(line.get("start", 0.0)), 2),
            "end": round(float(line.get("end", 0.0)), 2),
            "text": str(line.get("text") or ""),
        }
        for line in lines
    ]
    prompt = _LLM_ASR_CORRECT_PROMPT.format(
        title=title,
        artist=artist,
        language=language or "unknown",
        duration=(round(dur, 2) if dur else "unknown"),
        input_json=json.dumps(inp, ensure_ascii=False),
    )
    # Serialize correction API calls (YouTube and Spotify workers share
    # this process): concurrent calls risk rate limits/429 fallbacks.
    with _LLM_CORRECT_API_LOCK:
        model, text = _gemini_json_generate(
            prompt, models=_llm_correction_models()
        )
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
        if not ltext:
            continue
        corrected_lines.append({
            "start": line.get("start", 0.0),
            "end": line.get("end", 0.0),
            "text": ltext,
        })
    if not corrected_lines:
        return None
    corrected = _asr_map_corrected_words(corrected_lines, words, dur, language)
    if not corrected:
        return None
    # Guard against wildly unrelated/truncated responses.
    if len(corrected) < max(1, int(len(words) * 0.25)) or len(corrected) > max(20, len(words) * 4):
        print(
            f"[preprocess] LLM ASR correction rejected for '{title}': "
            f"token count {len(corrected)} vs Cohere {len(words)}",
            flush=True,
        )
        return None
    print(
        f"[preprocess] LLM ASR corrected '{title}': "
        f"{len(words)} -> {len(corrected)} words ({model})",
        flush=True,
    )
    return corrected


class _AsrCorrectionJob:
    """Run optional LLM ASR correction on a background thread so its API
    call overlaps separation."""

    def __init__(self, track, raw_words, llm=None, duration=None):
        self.track = track
        self.raw_words = raw_words
        self.llm = llm
        self.duration = duration
        self.result = None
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
            self.result = _llm_correct_asr_words(
                self.track,
                self.raw_words,
                llm=self.llm,
                duration=self.duration,
                enabled=True,
            )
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
    key = _gemini_api_key()
    if not key:
        return None
    duration = getattr(track, "duration", None)
    prompt = (
        _LLM_PARSE_PROMPT
        + "\n\nVideo title: " + str(getattr(track, "title", "") or "")[:300]
        + "\nChannel: " + str(getattr(track, "artist", "") or "")[:200]
        + "\nDescription: " + str(description or "")[:1500]
        + "\nDuration seconds: " + (str(duration) if duration else "unknown")
    )
    primary = _sanitize_api_key(os.getenv("SYTKTV_LLM_MODEL", ""))
    chain = []
    for m in (primary, "gemini-3.5-flash-lite", "gemma-4-26b-a4b-it"):
        if m and m not in chain:
            chain.append(m)
    for model in chain:
        try:
            body = json.dumps({
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0, "maxOutputTokens": 1024},
            }).encode("utf-8")
            req = urllib.request.Request(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                data=body,
                headers={"Content-Type": "application/json", "x-goog-api-key": key},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8) as r:
                data = json.loads(r.read().decode("utf-8"))
            parts = (
                data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
            )
            text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
            m = re.search(r"\{[\s\S]*\}", text)
            if not m:
                continue
            parsed = json.loads(m.group(0))
            title = str(parsed.get("title") or "").strip()
            if not title:
                continue
            lang_raw = str(parsed.get("language") or "").strip().lower()
            result = {
                "artist": str(parsed.get("artist") or "").strip(),
                "title": title,
                "language": lang_raw if re.fullmatch(r"[a-z]{2,3}(-[a-z0-9]+)?", lang_raw) else "",
            }
            print(f"[preprocess] LLM parse: {result}", flush=True)
            return result
        except Exception:
            continue
    return None
