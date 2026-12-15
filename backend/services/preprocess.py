"""YouTube preprocess cache: download video + Demucs stems + LRCLIB subs.

Tracks are processed by a background worker strictly in current queue
order (re-read every iteration), so GUI reordering/shuffling is honored
for the next pick. Processed entries live under
``data/preprocess_cache/<video_id>/``; eviction (oldest last-played
first) runs after playback ends and after each successful preprocess
when the cache exceeds the configured size limit.

The bgutil POT server (needed for full-length YouTube downloads) is
managed here: reused if already responding on 127.0.0.1:4416, otherwise
spawned lazily from ``tools/bgutil-pot-provider/server`` via Deno and
owned by this process. On Windows the owned server is placed in a Job
Object with kill-on-close, so it cannot outlive the app even if the app
exits via ``os._exit``; ``stop()`` also terminates it explicitly.
"""

import difflib
import glob
import json
import math
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_VIDEO_ID_PATTERNS = [
    re.compile(r"[?&]v=([\w-]{6,})"),
    re.compile(r"youtu\.be/([\w-]{6,})"),
    re.compile(r"/(?:shorts|live|embed|v)/([\w-]{6,})"),
]
FAILED_RETRY_SEC = 300.0
POT_PORT = 4416


def _clean_track_title(title):
    """Port of extension cleanTrackTitle (lyrics.js)."""
    t = title or ""
    t = re.sub(r"^\s*[\[【(（][^\]】)）]*(hd|4k|高清|官方|字幕)[^\]】)）]*[\]】)）]\s*", "", t, flags=re.I)
    t = re.sub(r"\s*[\(\[（【][^()\[\]（）【】]*(official|oficial|music video|videoclip|mv|lyrics?|letra|audio|visualizer|feat|ft\.?|with|en vivo|官方|高清|字幕|歌词|歌詞|完整版|音樂|音乐|視頻|视频)[^()\[\]（）【】]*[\)\]）】]\s*$", "", t, flags=re.I)
    t = re.sub(r"\s*-\s+(official|官方).*$", "", t, flags=re.I)
    t = re.sub(r"\s*-\s+(feat|with|prod)\..*$", "", t, flags=re.I)
    t = re.sub(r"\s*(official\s*(mv|music video)?|官方\s*(mv|音樂|音乐|視頻|视频)?|videoclip\s+oficial|oficial)\s*$", "", t, flags=re.I)
    return t.strip() or title


def _clean_artist(artist):
    """Port of extension cleanArtist."""
    a = artist or ""
    a = re.sub(r"\s*-\s*topic\s*$", "", a, flags=re.I)
    a = re.sub(r"\s+(official|vevo)\s*$", "", a, flags=re.I)
    a = re.sub(r"\s*(official\s*)?(music|video)\s*$", "", a, flags=re.I)
    a = re.sub(r"\s*官方\s*$", "", a)
    return a.strip() or artist


def _norm_title(s):
    import unicodedata

    return "".join(
        ch for ch in unicodedata.normalize("NFKC", s or "").lower()
        if ch.isalpha() or ch.isdigit()
    )


def _parse_artist_title(title):
    """Port of extension parseArtistTitle: split on the first strong
    separator. Returns (artist, title) or None."""
    t = (title or "").strip()
    if not t:
        return None
    for sep in (r"\s+-\s+", r"\s+–\s+", r"\s+—\s+", r"\s+·\s+", r"\s*\|\s*", r"\s+:\s+"):
        parts = re.split(sep, t, maxsplit=1)
        if len(parts) >= 2:
            left = parts[0].strip()
            right = parts[1].strip()
            if len(left) >= 2 and len(right) >= 2 and left != t and right != t:
                return left, right
    return None


def _title_candidates(title):
    cleaned = _clean_track_title(title or "")
    out = [cleaned]
    parsed = _parse_artist_title(cleaned)
    if parsed and parsed[1] != cleaned:
        out.append(parsed[1])
    raw = (title or "").strip()
    if raw and raw != cleaned:
        out.append(raw)
    return out


def _artist_candidates(title, artist):
    out = []
    a = _clean_artist((artist or "").split(",")[0])
    if a:
        out.append(a)
    parsed = _parse_artist_title(_clean_track_title(title or ""))
    if parsed and parsed[0] and parsed[0] not in out:
        out.append(parsed[0])
    return out or [""]


def _lrclib_pairs(title, artist, llm=None):
    """Port of extension lrclibPairs (<=4 pairs, LLM first)."""
    titles = _title_candidates(title or "")
    artists = _artist_candidates(title or "", artist or "")
    a0 = artists[0] if artists else ""
    pairs, seen = [], set()

    def add(t, a):
        k = (t, a)
        if t and k not in seen:
            seen.add(k)
            pairs.append((t, a))

    if llm and llm.get("title"):
        add(llm["title"], llm.get("artist") or a0)
    parsed = _parse_artist_title(_clean_track_title(title or ""))
    if parsed:
        add(parsed[1], parsed[0])
    add(titles[0], a0)
    if len(titles) > 1:
        add(titles[1], a0)
    add(titles[0], "")
    return pairs[:4]


def _titles_mismatch(expected, actual):
    q, m = _norm_title(expected), _norm_title(actual)
    if not q or not m:
        return False
    if q in m or m in q:
        return False
    if min(len(q), len(m)) <= 3:
        return True
    qs, ms = set(q), set(m)
    return len(qs & ms) / max(len(qs), len(ms)) < 0.5


def _title_match_score(expected, actual):
    q, m = _norm_title(expected), _norm_title(actual)
    if not q or not m:
        return 0.0
    if q in m or m in q:
        return 1.0
    qs, ms = set(q), set(m)
    return len(qs & ms) / max(len(qs), len(ms))


def _lyrics_script(texts):
    """Dominant script (ja/ko/zh) of lyric lines, or None (extension port)."""
    sample = "".join((texts or [])[:30])
    kana = hangul = han = 0
    for ch in sample:
        o = ord(ch)
        if 0x3040 <= o <= 0x30FF or 0xFF66 <= o <= 0xFF9D:
            kana += 1
        elif 0xAC00 <= o <= 0xD7A3:
            hangul += 1
        elif 0x3400 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF:
            han += 1
    if kana >= 3 and kana >= hangul:
        return "ja"
    if hangul >= 3:
        return "ko"
    if han >= 3:
        return "zh"
    return None


def _lang_mismatch(detected_base, texts):
    if detected_base not in ("ko", "ja", "zh"):
        return False
    sc = _lyrics_script(texts)
    return bool(sc) and sc != detected_base


_SIMP_ONLY = set("爱国话语说谁听见时这们个为来过还进远运边达选页风云龙书长门问间关开东车马鱼鸟鸡鸭饭馆体点经观现发后里当")
_TRAD_ONLY = set("愛國話語說誰聽見時這們個為來過還進遠運邊達選頁風雲龍書長門問間關開東車馬魚鳥雞鴨飯館體點經觀現發後裡當")


def _detect_song_language(text):
    """Port of extension detectSongLanguage (script-based, title text).
    Codepoint-range checks instead of regex ranges (encoding-safe)."""
    s = text or ""

    def has(ranges):
        return any(lo <= ord(ch) <= hi for ch in s for lo, hi in ranges)

    if has([(0x3040, 0x30FF), (0xFF66, 0xFF9D)]):
        return ["ja"]
    if has([(0xAC00, 0xD7A3)]):
        return ["ko"]
    if has([(0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF)]):
        simp = sum(1 for ch in s if ch in _SIMP_ONLY)
        trad = sum(1 for ch in s if ch in _TRAD_ONLY)
        return ["zh-Hant", "zh-TW", "zh-HK", "zh"] if trad > simp else ["zh-Hans", "zh-CN", "zh", "zh-SG"]
    if has([(0x1EA0, 0x1EF9), (0x0102, 0x0103), (0x0110, 0x0111), (0x01A0, 0x01A1),
            (0x01AF, 0x01B0), (0x00E2, 0x00E2), (0x00EA, 0x00EA), (0x00F4, 0x00F4)]):
        return ["vi"]
    if has([(0x0400, 0x04FF)]):
        return ["ru", "uk", "bg", "sr"]
    if has([(0x0370, 0x03FF)]):
        return ["el"]
    if has([(0x0E00, 0x0E7F)]):
        return ["th"]
    if has([(0x0590, 0x05FF)]):
        return ["he"]
    if has([(0x0600, 0x06FF), (0x0750, 0x077F), (0xFB50, 0xFDFF), (0xFE70, 0xFEFF)]):
        return ["ar", "fa", "ur"]
    if has([(0x0900, 0x097F)]):
        return ["hi"]
    if has([(0x0980, 0x09FF)]):
        return ["bn"]
    if has([(0x0B80, 0x0BFF)]):
        return ["ta"]
    if has([(0x0C00, 0x0C7F)]):
        return ["te"]
    if has([(0x0D00, 0x0D7F)]):
        return ["ml"]
    if has([(0x1780, 0x17FF)]):
        return ["km"]
    if has([(0x0E80, 0x0EFF)]):
        return ["lo"]
    if has([(0x1000, 0x109F)]):
        return ["my"]
    return []


def _track_base(code):
    return (code or "").lower().split("-")[0]


def _track_family(code):
    c = (code or "").lower()
    if c in ("zh-hant", "zh-tw", "zh-hk", "zh-mo"):
        return "trad"
    if c in ("zh-hans", "zh-cn", "zh-sg"):
        return "simp"
    return ""


def _pick_caption_track(tracks, song_prefs, mode):
    """Port of extension pickCaptionTrack. tracks: [{languageCode, kind}]
    kind is "asr" for auto captions, else manual. mode: manual|any|asr."""
    if not tracks:
        return None
    prefs = list(song_prefs or [])
    try:
        import locale

        loc = (locale.getlocale()[0] or "").split("_")[0].lower()
        if loc and not any(_track_base(p) == loc for p in prefs):
            prefs.append(loc)
    except Exception:
        pass
    for l in ("en", "zh", "ja", "ko"):
        if not any(_track_base(p) == l for p in prefs):
            prefs.append(l)
    if mode == "manual":
        pool = [t for t in tracks if t.get("kind") != "asr"]
    elif mode == "asr":
        pool = [t for t in tracks if t.get("kind") == "asr"]
    else:
        pool = list(tracks)
    if not pool:
        return None
    best, best_score = None, -1
    for t in pool:
        code = (t.get("languageCode") or "").lower()
        score = 5 if t.get("kind") != "asr" else 0
        for i, p in enumerate(prefs):
            p = p.lower()
            s = 0
            if code == p:
                s = 3
            elif _track_base(code) == _track_base(p):
                s = 2 if _track_family(code) and _track_family(code) == _track_family(p) else 1
            if s:
                score = max(score, (len(prefs) - i) * 10 + s + (5 if t.get("kind") != "asr" else 0))
        if score > best_score:
            best_score = score
            best = t
    return best or pool[0]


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


def youtube_video_id(url):
    """Extract a YouTube video id from common URL shapes, or None."""
    if not url:
        return None
    for pat in _VIDEO_ID_PATTERNS:
        m = pat.search(url)
        if m:
            return m.group(1)
    return None


def _peak_of_mix(vocals_path, inst_path):
    """Peak amplitude of the full mix (vocals + instrumental at unity)."""
    try:
        import soundfile as sf

        voc, _sr1 = sf.read(vocals_path, always_2d=True, dtype="float32")
        inst, _sr2 = sf.read(inst_path, always_2d=True, dtype="float32")
        n = min(len(voc), len(inst))
        if n == 0:
            return None
        return float(abs(voc[:n] + inst[:n]).max())
    except Exception:
        return None


def _find_deno():
    env = os.getenv("SYTKTV_DENO_PATH", "").strip()
    if env and os.path.exists(env):
        return env
    w = shutil.which("deno")
    if w:
        return w
    for cand in glob.glob(os.path.expandvars(
            r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\DenoLand.Deno_*\deno.exe")):
        return cand
    return None


class _KillOnCloseJob:
    """Windows Job Object with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE (best effort)."""

    def __init__(self):
        self.handle = None
        try:
            import ctypes

            class BASIC_LIMIT(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTime", ctypes.c_int64),
                    ("PerJobUserTime", ctypes.c_int64),
                    ("LimitFlags", ctypes.c_ulong),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", ctypes.c_ulong),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", ctypes.c_ulong),
                    ("SchedulingClass", ctypes.c_ulong),
                ]

            k32 = ctypes.windll.kernel32
            k32.CreateJobObjectW.restype = ctypes.c_void_p
            job = k32.CreateJobObjectW(None, None)
            if not job:
                return
            info = BASIC_LIMIT()
            info.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k32.SetInformationJobObject(job, 2, ctypes.byref(info), ctypes.sizeof(info)):
                k32.CloseHandle(job)
                return
            self.handle = job
            self._k32 = k32
        except Exception:
            self.handle = None

    def assign(self, popen):
        if not self.handle:
            return False
        try:
            h = getattr(popen, "_handle", None)
            if not h:
                return False
            return bool(self._k32.AssignProcessToJobObject(self.handle, h))
        except Exception:
            return False

    def close(self):
        if self.handle:
            try:
                self._k32.CloseHandle(self.handle)
            except Exception:
                pass
            self.handle = None


class PreprocessManager:
    def __init__(self, queue_provider, on_status_change=None):
        """queue_provider() -> list of Track-like objects in current order."""
        self._queue_provider = queue_provider
        self._on_status_change = on_status_change
        self.root = os.getenv("SYTKTV_PREPROCESS_CACHE_DIR", "").strip() or os.path.join(
            _REPO_ROOT, "data", "preprocess_cache"
        )
        os.makedirs(self.root, exist_ok=True)
        try:
            self.height = int(os.getenv("SYTKTV_PREPROCESS_HEIGHT", "720") or 720)
        except ValueError:
            self.height = 720
        try:
            self.cache_mb = int(os.getenv("SYTKTV_PREPROCESS_CACHE_MB", "2048") or 2048)
        except ValueError:
            self.cache_mb = 2048
        # Separator runtime options (editable in Next Up > Preprocess):
        # parallel = run ensemble members concurrently; batch = windows per
        # model forward pass (higher = faster/more VRAM).
        self.sep_parallel = os.getenv("SYTKTV_SEP_PARALLEL", "1").strip().lower() not in (
            "0", "false", "no", "off", ""
        )
        try:
            self.sep_batch = max(1, min(16, int(os.getenv("SYTKTV_SEP_BATCH", "1") or 1)))
        except ValueError:
            self.sep_batch = 1
        self.llm_asr_correct = _llm_asr_correction_enabled()
        self._mu = threading.Lock()
        self._ready = set()
        self._failed = {}  # video_id -> epoch of last failure
        self._processing = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self._pot_proc = None
        self._pot_owned = False
        self._pot_job = None
        self._pot_log = None
        self._demucs_model = None
        self._cohere_model = None
        self._cohere_processor = None
        self._asr_lock = threading.Lock()
        self._llm_cache = {}
        self._llm_meta_cache = {}
        self._progress = None  # (video_id, stage_label, fraction 0..1)
        self._scan_ready()

    # ---------- cache bookkeeping ----------
    def _entry_dir(self, vid):
        return os.path.join(self.root, vid)

    def _scan_ready(self):
        try:
            for name in os.listdir(self.root):
                if self.is_ready(name):
                    self._ready.add(name)
        except Exception:
            pass

    def entry_paths(self, vid):
        d = self._entry_dir(vid)
        return {
            "dir": d,
            "video": os.path.join(d, "video.mp4"),
            "vocals": os.path.join(d, "vocals.wav"),
            "instrumental": os.path.join(d, "instrumental.wav"),
            "subs": os.path.join(d, "subs.ass"),
            "meta": os.path.join(d, "meta.json"),
        }

    def is_ready(self, vid):
        if not vid:
            return False
        p = self.entry_paths(vid)
        return all(
            os.path.exists(p[k]) and os.path.getsize(p[k]) > 0
            for k in ("video", "vocals", "instrumental")
        )

    def ready_ids(self):
        with self._mu:
            # cheap external-change reconciliation
            fresh = {v for v in list(self._ready) if self.is_ready(v)}
            self._ready = fresh
            return set(fresh)

    def is_processing(self, vid):
        return self._processing == vid

    def clear_entry(self, vid, protected=frozenset()):
        """Delete one cached entry (for the Next Up per-row delete).
        Returns (removed, failed)."""
        vid = str(vid or "")
        if not vid:
            return (0, 0)
        if vid in set(protected or ()) or vid == self._processing:
            return (0, 0)
        dest = self._entry_dir(vid)
        if not os.path.exists(dest):
            return (0, 0)
        removed = failed = 0
        try:
            if os.path.isdir(dest):
                shutil.rmtree(dest)
            else:
                os.remove(dest)
            removed = 1
        except Exception:
            failed = 1
        if removed:
            with self._mu:
                self._ready.discard(vid)
                self._failed.pop(vid, None)
                self._llm_meta_cache.pop(vid, None)
            self._wake.set()
        return removed, failed

    def clear_cache(self, protected=frozenset()):
        """Delete all cache entries (tracks reprocess on demand).
        Skips protected vids (e.g. currently playing), the in-flight
        staging dir, and the POT server log. Returns (removed, failed)."""
        protected = set(protected or ())
        if self._processing:
            protected.add(self._processing)
        with self._mu:
            self._ready.clear()
            self._failed.clear()
            self._llm_meta_cache.clear()
        removed = failed = 0
        try:
            names = os.listdir(self.root)
        except Exception:
            return 0, 0
        for name in names:
            if name in protected or name == "pot_server.log" or name.startswith(".tmp-"):
                continue
            path = os.path.join(self.root, name)
            try:
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
                removed += 1
            except Exception:
                failed += 1
        self._wake.set()
        return removed, failed

    # ---------- progress (for GUI overlay bar) ----------
    def progress_snapshot(self):
        """(video_id, stage_label, fraction) for the active item, or None."""
        with self._mu:
            return self._progress

    def _set_progress(self, vid, stage, frac):
        with self._mu:
            self._progress = (vid, stage, max(0.0, min(1.0, float(frac))))

    def _clear_progress(self, vid):
        with self._mu:
            if self._progress and self._progress[0] == vid:
                self._progress = None

    def _play_width(self, vid):
        """PlayResX matching the video aspect at height 720 (uniform
        subtitle scaling; mismatched PlayRes distorts glyph widths vs
        ruby positions). From meta dims, ffprobe fallback, else 1280."""
        meta = self._read_meta(vid)
        vw, vh = meta.get("width"), meta.get("video_height")
        if not (vw and vh):
            try:
                out = subprocess.run(
                    ["ffprobe", "-v", "error", "-select_streams", "v:0",
                     "-show_entries", "stream=width,height", "-of", "csv=p=0",
                     self.entry_paths(vid)["video"]],
                    capture_output=True, text=True, timeout=20,
                ).stdout.strip().splitlines()
                parts = out[0].split(",")
                vw, vh = int(parts[0]), int(parts[1])
            except Exception:
                vw = vh = None
        if vw and vh:
            return max(640, min(1920, int(round(float(vw) * 720.0 / float(vh)))))
        return 1280

    def _script_family(self, vid):
        """Song script family (ja|ko|zh|None) from meta or stored lines."""
        meta = self._read_meta(vid)
        fam = meta.get("script_family")
        if fam:
            return fam
        base = _track_base(meta.get("song_language") or "")
        if base in ("ja", "ko", "zh"):
            return base
        texts = []
        for fn, key in (("lines_lrc.json", None), ("lines_asr.json", None), ("lines_cc.json", "manual")):
            data = self._load_lines(vid, fn)
            if not data:
                continue
            seq = data.get(key) if key else data
            if seq:
                texts += [l.get("text", "") for l in seq[:40]]
        sample = "".join(texts)
        if any(0x3040 <= ord(c) <= 0x30FF or 0xFF66 <= ord(c) <= 0xFF9D for c in sample):
            return "ja"
        if any(0xAC00 <= ord(c) <= 0xD7A3 for c in sample):
            return "ko"
        if any(0x3400 <= ord(c) <= 0x9FFF or 0xF900 <= ord(c) <= 0xFAFF for c in sample):
            return "zh"
        return None

    def _load_lines(self, vid, filename):
        try:
            with open(os.path.join(self._entry_dir(vid), filename), encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    def render_play_subs(self, vid, source="auto", display_lines=1, romanize="off", scale=1.0):
        """Generate subs_play.ass for the requested source + display-lines
        mode from stored structured lines; falls back to static subtitle
        files (pick_subs) for entries without structured data."""
        if not vid:
            return None
        return _render_entry_play_subs(
            self._entry_dir(vid),
            self._read_meta(vid),
            source=source,
            display_lines=display_lines,
            romanize=romanize,
            scale=scale,
            play_w=self._play_width(vid),
            script_family=self._script_family(vid),
        )

    def pick_subs(self, vid, source="auto"):
        """Subtitle file for playback per lyrics-source selection.

        Auto order: word-synced LRCLIB (<=1s duration diff), then Cohere
        ASR, manual CC, LRCLIB, auto-captions CC, then the no-lyrics
        notice. Explicit lrc/cc/asr restrict to that family
        (cc = manual CC then auto-captions CC).
        """
        if not vid:
            return None
        return _pick_entry_subs(self._entry_dir(vid), self._read_meta(vid), source)

    def _entry_size(self, vid):
        d = self._entry_dir(vid)
        total = 0
        try:
            for fn in os.listdir(d):
                fp = os.path.join(d, fn)
                if os.path.isfile(fp):
                    total += os.path.getsize(fp)
        except Exception:
            pass
        return total

    def total_size(self):
        try:
            return sum(self._entry_size(n) for n in os.listdir(self.root))
        except Exception:
            return 0

    def _read_meta(self, vid):
        try:
            with open(self.entry_paths(vid)["meta"], encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def llm_display_meta(self, vid):
        """(title, artist) identified by the LLM parse for a YouTube video,
        or (None, None) when unavailable. Uses the in-memory parse cache
        first, then the stored entry meta so cached entries work after
        restart."""
        vid = str(vid or "")
        if not vid:
            return None, None
        with self._mu:
            if vid in self._llm_cache:
                llm = self._llm_cache[vid]
                if isinstance(llm, dict):
                    title = str(llm.get("title") or "").strip() or None
                    artist = str(llm.get("artist") or "").strip() or None
                    if title or artist:
                        return title, artist
            if vid in self._llm_meta_cache:
                return self._llm_meta_cache[vid]
        meta = self._read_meta(vid)
        llm = meta.get("llm") if isinstance(meta, dict) else None
        if isinstance(llm, dict):
            title = str(llm.get("title") or "").strip() or None
            artist = str(llm.get("artist") or "").strip() or None
        else:
            title = artist = None
        out = (title, artist)
        with self._mu:
            if len(self._llm_meta_cache) >= 500:
                self._llm_meta_cache.clear()
            self._llm_meta_cache[vid] = out
        return out

    def mark_played(self, vid):
        if not vid or not self.is_ready(vid):
            return
        meta = self._read_meta(vid)
        meta["last_played_at"] = time.time()
        try:
            with open(self.entry_paths(vid)["meta"], "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=1)
        except Exception:
            pass

    def track_peak(self, vid):
        """Cached peak amplitude for an entry (computed + stored if missing)."""
        if not vid:
            return None
        meta = self._read_meta(vid)
        peak = meta.get("peak_amplitude")
        if peak is None:
            p = self.entry_paths(vid)
            peak = _peak_of_mix(p["vocals"], p["instrumental"])
            if peak is not None:
                meta["peak_amplitude"] = peak
                try:
                    with open(p["meta"], "w", encoding="utf-8") as f:
                        json.dump(meta, f, ensure_ascii=False, indent=1)
                except Exception:
                    pass
        return float(peak) if peak is not None else None

    def mean_peak(self):
        """Mean peak amplitude across all ready cache entries (or None)."""
        peaks = []
        for vid in self.ready_ids():
            p = self.track_peak(vid)
            if p:
                peaks.append(p)
        return (sum(peaks) / len(peaks)) if peaks else None

    def enforce_limit(self, protected=()):
        """Delete oldest entries (by last played) until under the size cap."""
        limit = int(self.cache_mb or 0) * 1024 * 1024
        if limit <= 0:
            return
        protected = set(protected or ())
        try:
            names = [n for n in os.listdir(self.root) if os.path.isdir(self._entry_dir(n))]
        except Exception:
            return
        total = sum(self._entry_size(n) for n in names)

        def sort_key(vid):
            meta = self._read_meta(vid)
            return float(meta.get("last_played_at") or meta.get("processed_at") or 0)

        for vid in sorted(names, key=sort_key):
            if total <= limit:
                break
            if vid in protected or vid == self._processing:
                continue
            size = self._entry_size(vid)
            try:
                shutil.rmtree(self._entry_dir(vid), ignore_errors=True)
                print(f"[preprocess] evicted {vid} ({size/1e6:.0f}MB) over cache limit", flush=True)
            finally:
                total -= size
                with self._mu:
                    self._ready.discard(vid)

    # ---------- settings (called from GUI thread) ----------
    def set_height(self, height):
        try:
            self.height = int(height)
        except Exception:
            pass

    def set_cache_mb(self, mb, protected=()):
        try:
            self.cache_mb = max(100, int(mb))
        except Exception:
            return
        self.enforce_limit(protected=protected)

    def set_sep_parallel(self, parallel):
        self.sep_parallel = bool(parallel)

    def set_sep_batch(self, batch):
        try:
            self.sep_batch = max(1, min(16, int(batch)))
        except Exception:
            pass

    def set_llm_asr_correct(self, enabled):
        self.llm_asr_correct = bool(enabled)

    # ---------- worker ----------
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._worker_loop, daemon=True, name="preprocess-worker"
        )
        self._thread.start()
        print("[preprocess] worker started", flush=True)

    def wake(self):
        self._wake.set()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None
        self.stop_pot_server()

    def _pick_next(self, queue):
        now = time.time()
        for track in queue:
            if getattr(track, "platform", None) != "youtube":
                continue
            vid = youtube_video_id(getattr(track, "url", "") or "")
            if not vid or vid == self._processing or self.is_ready(vid):
                continue
            failed_at = self._failed.get(vid)
            if failed_at and now - failed_at < FAILED_RETRY_SEC:
                continue
            return track, vid
        return None, None

    def _worker_loop(self):
        while not self._stop.is_set():
            track = vid = None
            try:
                queue = self._queue_provider() or []
                track, vid = self._pick_next(queue)
            except Exception as e:
                print(f"[preprocess] queue snapshot failed: {e}", flush=True)
            if track is None:
                self._wake.wait(2.0)
                self._wake.clear()
                continue
            self._processing = vid
            ok = False
            try:
                self._process_track(track, vid)
                ok = True
            except Exception as e:
                self._failed[vid] = time.time()
                print(f"[preprocess] failed {vid} ({track.title}): {e}", flush=True)
            finally:
                self._processing = None
                if ok:
                    self._failed.pop(vid, None)
                    self.enforce_limit(protected={vid})
                self._notify(vid)
            # loop immediately: pick next by (possibly reordered) queue

    def _notify(self, vid):
        if self._on_status_change:
            try:
                self._on_status_change(vid)
            except Exception:
                pass

    # ---------- POT server (bgutil) ----------
    def _pot_responding(self, timeout=0.5):
        try:
            with socket.create_connection(("127.0.0.1", POT_PORT), timeout=timeout):
                return True
        except Exception:
            return False

    def _pot_server_home(self):
        env = os.getenv("SYTKTV_BGUTIL_HOME", "").strip()
        candidates = []
        if env:
            candidates.append(env)
        candidates.append(os.path.join(_REPO_ROOT, "tools", "bgutil-pot-provider", "server"))
        for cand in candidates:
            if os.path.exists(os.path.join(cand, "src", "main.ts")):
                return cand
        return None

    def ensure_pot_server(self):
        """Reuse a responding server, else spawn our own (owned, job-killed)."""
        if self._pot_responding():
            return True
        if self._pot_proc and self._pot_proc.poll() is None:
            for _ in range(30):
                if self._pot_responding():
                    return True
                time.sleep(0.5)
            return False
        deno = _find_deno()
        home = self._pot_server_home()
        node_modules = os.path.join(home, "node_modules") if home else None
        if not deno or not home or not os.path.isdir(node_modules):
            print("[preprocess] POT server unavailable (deno or bgutil server not found)", flush=True)
            return False
        try:
            self._pot_log = open(os.path.join(self.root, "pot_server.log"), "ab")
            self._pot_proc = subprocess.Popen(
                [deno, "run", "--allow-env", "--allow-net", "--allow-ffi=.", "--allow-read=.", "../src/main.ts"],
                cwd=node_modules,
                stdout=self._pot_log, stderr=self._pot_log,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
            self._pot_owned = True
            self._pot_job = _KillOnCloseJob()
            if self._pot_job.handle:
                self._pot_job.assign(self._pot_proc)
            print(f"[preprocess] POT server spawning (pid {self._pot_proc.pid})", flush=True)
        except Exception as e:
            print(f"[preprocess] POT server spawn failed: {e}", flush=True)
            return False
        for _ in range(40):
            if self._pot_responding():
                print("[preprocess] POT server ready on 4416", flush=True)
                return True
            if self._pot_proc.poll() is not None:
                break
            time.sleep(0.5)
        print("[preprocess] POT server did not come up", flush=True)
        return False

    def stop_pot_server(self):
        if self._pot_log:
            try:
                self._pot_log.close()
            except Exception:
                pass
            self._pot_log = None
        if self._pot_owned and self._pot_proc:
            try:
                self._pot_proc.terminate()
                self._pot_proc.wait(timeout=3)
            except Exception:
                try:
                    self._pot_proc.kill()
                except Exception:
                    pass
            self._pot_proc = None
        self._pot_owned = False
        if self._pot_job:
            self._pot_job.close()
            self._pot_job = None

    # ---------- per-track pipeline ----------
    def _process_track(self, track, vid):
        print(f"[preprocess] {vid}: {track.title} — {track.artist}", flush=True)
        t0 = time.time()
        self.ensure_pot_server()
        tmp = os.path.join(self.root, f".tmp-{vid}-{os.getpid()}")
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp, exist_ok=True)
        try:
            self._set_progress(vid, "Downloading", 0.02)
            self._download(track, tmp, vid)
            self._set_progress(vid, "Downloading", 0.40)
            # Extension-mirrored deterministic selection (no racing):
            # LLM parse first (when keyed), then every source is fetched;
            # the Auto choice per title is manual CC > accepted LRCLIB >
            # ASR CC > Cohere ASR > low-confidence LRCLIB > none.
            self._set_progress(vid, "Lyrics", 0.42)
            llm = self._llm_parse_cached(track) if _gemini_api_key() else None
            if llm and llm.get("language"):
                song_prefs = [llm["language"]]
            else:
                song_prefs = _detect_song_language(
                    f"{getattr(track, 'title', '') or ''} {getattr(track, 'artist', '') or ''}"
                )
            song_base = _track_base(song_prefs[0]) if song_prefs else ""
            # ASR first, then start optional LLM correction in background so
            # its API call overlaps LRCLIB + separation.
            self._set_progress(vid, "Cohere ASR", 0.42)
            raw_asr_words, asr_job = self._begin_asr(
                track, tmp, llm=llm, duration_hint=getattr(track, "duration", None),
            )
            self._set_progress(vid, "Cohere ASR", 0.46)
            self._set_progress(vid, "Lyrics", 0.48)
            lrc_result = self._make_lrc_subs(track, tmp, llm, song_base)
            self._set_progress(vid, "Separator", 0.50)
            self._make_stems(tmp)
            self._set_progress(vid, "Separator", 0.85)
            self._set_progress(vid, "Lyrics", 0.88)
            has_asr, _asr_words = self._finish_asr_subs(
                track, tmp, raw_asr_words, asr_job
            )
            self._set_progress(vid, "Lyrics", 0.92)
            has_cc, has_asrcc = self._make_cc_subs(track, tmp, song_prefs)
            self._set_progress(vid, "Lyrics", 0.98)
            if (
                lrc_result
                and lrc_result.get("kind") == "synced"
                and lrc_result.get("word_sync")
                and lrc_result.get("duration_diff") is not None
                and lrc_result["duration_diff"] <= 1.0
            ):
                selected_subs, selected_source = "subs_lrc.ass", "lrclib-word"
            elif has_asr:
                selected_subs, selected_source = "subs_asr.ass", "cohere"
            elif has_cc:
                selected_subs, selected_source = "subs_cc.ass", "cc"
            elif lrc_result and not lrc_result.get("low"):
                selected_subs, selected_source = "subs_lrc.ass", "lrclib"
            elif has_asrcc:
                selected_subs, selected_source = "subs_asrcc.ass", "cc-asr"
            elif lrc_result:
                selected_subs, selected_source = "subs_lrc.ass", "lrclib-low"
            else:
                _write_ass(
                    [(0.0, float(getattr(track, "duration", 0) or 30.0),
                      "♪ No lyrics found for this video")],
                    os.path.join(tmp, "subs_none.ass"),
                )
                selected_subs, selected_source = "subs_none.ass", "none"
            _base_lang = _track_base(song_prefs[0]) if song_prefs else ""
            _sample = ""
            if lrc_result:
                _sample += lrc_result.get("text") or ""
            if _asr_words:
                _sample += " ".join(w["text"] for w in _asr_words)
            if _base_lang in ("ja", "ko", "zh"):
                script_family = _base_lang
            elif any(0x3040 <= ord(c) <= 0x30FF or 0xFF66 <= ord(c) <= 0xFF9D for c in _sample):
                script_family = "ja"
            elif any(0xAC00 <= ord(c) <= 0xD7A3 for c in _sample):
                script_family = "ko"
            elif any(0x3400 <= ord(c) <= 0x9FFF or 0xF900 <= ord(c) <= 0xFAFF for c in _sample):
                script_family = "zh"
            else:
                script_family = None
            peak_amplitude = _peak_of_mix(
                os.path.join(tmp, "vocals.wav"), os.path.join(tmp, "instrumental.wav")
            )
            meta = {
                "video_id": vid,
                "title": getattr(track, "title", ""),
                "artist": getattr(track, "artist", ""),
                "height": self.height,
                "width": getattr(track, "_yt_width", None),
                "video_height": getattr(track, "_yt_height", None),
                "peak_amplitude": peak_amplitude,
                "duration": getattr(track, "duration", None),
                "cc_manual": bool(has_cc),
                "cc_asr": bool(has_asrcc),
                "selected_subs": selected_subs,
                "selected_source": selected_source,
                "song_language": song_prefs[0] if song_prefs else "",
                "script_family": script_family,
                "llm": llm,
                "lrclib_confidence": (
                    "low" if lrc_result and lrc_result.get("low")
                    else ("accepted" if lrc_result else None)
                ),
                "lrclib_word_sync": bool(lrc_result and lrc_result.get("word_sync")),
                "lrclib_duration_diff": (
                    round(float(lrc_result["duration_diff"]), 2)
                    if lrc_result and lrc_result.get("duration_diff") is not None else None
                ),
                "processed_at": time.time(),
                "last_played_at": None,
            }
            with open(os.path.join(tmp, "meta.json"), "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=1)
            dest = self._entry_dir(vid)
            shutil.rmtree(dest, ignore_errors=True)
            os.replace(tmp, dest)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            self._clear_progress(vid)
        with self._mu:
            self._ready.add(vid)
        print(f"[preprocess] ready {vid} in {time.time()-t0:.0f}s", flush=True)

    def _download(self, track, tmp, vid=None):
        import yt_dlp

        def _hook(d):
            if vid and d.get("status") == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate")
                if total:
                    frac = 0.05 + 0.35 * (d.get("downloaded_bytes", 0) / total)
                    self._set_progress(vid, "Downloading", frac)

        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        opts = {
            "format": (
                f"bv*[height<={self.height}]+ba/"
                f"bv*[height<={self.height}]+ba/best[height<={self.height}]"
            ),
            "merge_output_format": "mp4",
            "outtmpl": os.path.join(tmp, "video.%(ext)s"),
            "postprocessors": [{
                "key": "FFmpegVideoRemuxer",
                "preferedformat": "mp4",
            }],
            "ffmpeg_location": os.path.dirname(ffmpeg),
            "quiet": True,
            "no_warnings": True,
            "js_runtimes": (
                {"deno": {"path": _find_deno()}} if _find_deno() else {"deno": {}}
            ),
            "remote_components": {"ejs:github"},
            "progress_hooks": [_hook],
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(track.url, download=True)
        if getattr(track, "duration", None) is None and info and info.get("duration"):
            try:
                track.duration = float(info["duration"])
            except Exception:
                pass
        if info and info.get("description"):
            try:
                track._yt_description = str(info["description"])[:1500]
            except Exception:
                pass
        if info and info.get("width") and info.get("height"):
            try:
                track._yt_width = int(info["width"])
                track._yt_height = int(info["height"])
            except Exception:
                pass
        video = os.path.join(tmp, "video.mp4")
        if not (os.path.exists(video) and os.path.getsize(video) > 0):
            raise RuntimeError("download produced no video.mp4")

    def _make_stems(self, tmp):
        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        video = os.path.join(tmp, "video.mp4")
        wav = os.path.join(tmp, "audio.wav")
        subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-i", video, "-vn",
             "-ar", "44100", "-ac", "2", wav],
            check=True,
        )
        # Primary: karaoke RoFormer (lead vs instrumental+backing).
        # Fallback: Demucs 4-stem sum (existing behavior).
        try:
            from backend.services.karaoke_sep import separate_file

            separate_file(
                wav,
                os.path.join(tmp, "vocals.wav"),
                os.path.join(tmp, "instrumental.wav"),
                parallel=getattr(self, "sep_parallel", True),
                batch_size=getattr(self, "sep_batch", 1),
            )
            print("[preprocess] karaoke separation ok", flush=True)
            try:
                os.remove(wav)
            except Exception:
                pass
            return
        except Exception as e:
            print(f"[preprocess] karaoke separator failed ({e}); falling back to Demucs", flush=True)
        import torch
        import soundfile as sf
        from demucs.pretrained import get_model
        from demucs.apply import apply_model
        from backend.services.gpu_queue import gpu_slot

        try:
            from backend.services.karaoke_sep import _wait_for_live_idle

            _wait_for_live_idle()
        except Exception:
            pass
        with gpu_slot("demucs-fallback"):
            if self._demucs_model is None:
                self._demucs_model = get_model("htdemucs").eval()
            model = self._demucs_model
            device = "cuda" if torch.cuda.is_available() else "cpu"
            model = model.to(device)
            data, sr = sf.read(wav, always_2d=True)
            audio = torch.from_numpy(data.T.copy()).float()
            if audio.shape[0] == 1:
                audio = audio.repeat(2, 1)
            audio = audio[:2]
            with torch.no_grad():
                stems = apply_model(
                    model, audio[None].to(device), device=device, progress=False
                )[0].cpu()
            vi = model.sources.index("vocals")
            inst = sum(stems[i] for i in range(len(model.sources)) if i != vi)
            sf.write(os.path.join(tmp, "vocals.wav"), stems[vi].numpy().T, sr)
            sf.write(os.path.join(tmp, "instrumental.wav"), inst.numpy().T, sr)
        try:
            os.remove(wav)
        except Exception:
            pass

    def _make_lrc_subs(self, track, tmp, llm, song_base, duration_override=None):
        """LRCLIB (extension fetchLrclib port) -> subs_lrc.ass.

        Returns the result dict {kind, low} or None. Synced results map
        to timed ASS events; plain-only results become proportional cues.
        """
        try:
            result = self._fetch_lrclib(track, llm, song_base, duration_override=duration_override)
            if not result:
                return None
            duration = float(
                duration_override
                if duration_override is not None
                else (getattr(track, "duration", 0) or 0)
            )
            if result["kind"] == "synced":
                lines = _lrc_enhanced_lines(result["text"])
                if lines is None:
                    lines = [
                        {"start": s, "end": e, "text": t, "words": None}
                        for s, e, t in _lrc_to_events(result["text"], duration)
                    ]
            else:
                texts = [l.strip() for l in result["text"].splitlines() if l.strip()]
                if not texts:
                    return None
                step = (duration / len(texts)) if duration else 4.0
                lines = [
                    {"start": i * step,
                     "end": (i + 1) * step if i + 1 < len(texts) else max(duration, (i + 1) * step),
                     "text": t, "words": None}
                    for i, t in enumerate(texts)
                ]
            if not lines:
                return None
            with open(os.path.join(tmp, "lines_lrc.json"), "w", encoding="utf-8") as f:
                json.dump(lines, f, ensure_ascii=False)
            _write_ass(_lines_to_ass_events(lines, 1), os.path.join(tmp, "subs_lrc.ass"))
            return result
        except Exception as e:
            print(f"[preprocess] LRCLIB subs unavailable for {track.title}: {e}", flush=True)
            return None

    def _llm_parse_cached(self, track):
        vid = youtube_video_id(getattr(track, "url", "") or "") or (getattr(track, "title", "") or "")
        with self._mu:
            if vid in self._llm_cache:
                return self._llm_cache[vid]
        result = _llm_parse(track, getattr(track, "_yt_description", "") or "")
        with self._mu:
            if len(self._llm_cache) >= 50:
                self._llm_cache.pop(next(iter(self._llm_cache)))
            self._llm_cache[vid] = result
        return result

    def _fetch_lrclib(self, track, llm, song_base, duration_override=None):
        """Extension fetchLrclib port: candidate pairs (<=4, 350ms spaced,
        429 retry once), duration-first acceptance with title/language
        mismatch guards, best-fallback ranking with lowConfidence flag.
        Returns {kind: synced|plain, text, low} or None."""
        dur = duration_override if duration_override is not None else getattr(track, "duration", None)
        duration = round(float(dur)) if dur else None
        pairs = _lrclib_pairs(track.title or "", track.artist or "", llm)
        best = None  # (key, result_dict)
        for pi, (t_name, a_name) in enumerate(pairs):
            if pi > 0:
                time.sleep(0.35)
            params = {"track_name": t_name, "artist_name": a_name}
            if duration:
                params["duration"] = str(duration)
            results = self._lrclib_search(params)
            if not results:
                continue
            ranked = []
            for rec in results:
                res = self._lrclib_record_result(rec)
                if not res:
                    continue
                if res["kind"] == "synced":
                    texts = [t for _s, _e, t in _lrc_to_events(res["text"], 0)]
                else:
                    texts = [l.strip() for l in res["text"].splitlines() if l.strip()]
                diff = None
                if duration and rec.get("duration"):
                    try:
                        diff = abs(float(rec["duration"]) - duration)
                    except Exception:
                        diff = None
                miss = _titles_mismatch(track.title or "", rec.get("trackName") or "") or _lang_mismatch(song_base, texts)
                ranked.append({
                    "res": res, "diff": diff, "miss": miss,
                    "score": _title_match_score(track.title or "", rec.get("trackName") or ""),
                })
            accepts = [
                x for x in ranked
                if x["res"]["kind"] == "synced" and not x["miss"] and (x["diff"] is None or x["diff"] <= 10)
            ]
            accepts.sort(key=lambda x: (-x["score"], x["diff"] if x["diff"] is not None else 1e18))
            if accepts:
                out = dict(accepts[0]["res"])
                out["low"] = False
                out["duration_diff"] = accepts[0]["diff"]
                return out
            for x in ranked:
                key = (0 if x["res"]["kind"] == "synced" else 1, 1 if x["miss"] else 0,
                       -x["score"], x["diff"] if x["diff"] is not None else 9999)
                if best is None or key < best[0]:
                    out = dict(x["res"])
                    out["low"] = bool(x["miss"])
                    out["duration_diff"] = x["diff"]
                    best = (key, out)
        return best[1] if best else None

    def _lrclib_record_result(self, rec):
        synced = (rec.get("syncedLyrics") or "").strip()
        if synced and _lrc_to_events(synced, 0):
            return {
                "kind": "synced", "text": synced,
                "word_sync": bool(re.search(r"<\d+:\d+(?:\.\d+)?>", synced)),
            }
        plain = (rec.get("plainLyrics") or "").strip()
        if plain:
            return {"kind": "plain", "text": plain}
        return None

    def _lrclib_search(self, params):
        url = "https://lrclib.net/api/search?" + urllib.parse.urlencode(params)
        headers = {"User-Agent": "SYTKTV/1.0 (preprocess)", "Accept": "application/json"}
        for attempt in range(2):
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=20) as r:
                    data = json.loads(r.read().decode("utf-8"))
                return data if isinstance(data, list) else []
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt == 0:
                    ra = e.headers.get("Retry-After") if e.headers else None
                    try:
                        ra_ms = float(ra) * 1000 if ra else 1000.0
                    except Exception:
                        ra_ms = 1000.0
                    time.sleep(min(6000, max(1000, ra_ms * 1.3)) / 1000.0)
                    continue
                return []
            except Exception:
                return []
        return []

    def _make_cc_subs(self, track, tmp, song_prefs):
        """YouTube CC via yt-dlp timedtext, mirroring extension
        fetchYouTubeCC gating: manual pick must match the song-language
        prefs (base match) or it is rejected; auto-caption pick uses the
        same scoring over ASR tracks. Returns (has_manual, has_auto)."""
        has_manual = has_auto = False
        cc_collected = {}
        try:
            import yt_dlp

            deno = _find_deno()
            base = {
                "quiet": True,
                "no_warnings": True,
                "js_runtimes": {"deno": {"path": deno}} if deno else {"deno": {}},
                "remote_components": {"ejs:github"},
            }
            with yt_dlp.YoutubeDL({**base, "skip_download": True}) as ydl:
                info = ydl.extract_info(track.url, download=False)
            tracks = [
                {"languageCode": lang, "kind": "manual"}
                for lang in (info.get("subtitles") or {}).keys()
            ] + [
                {"languageCode": lang, "kind": "asr"}
                for lang in (info.get("automatic_captions") or {}).keys()
            ]
            manual_pick = _pick_caption_track(tracks, song_prefs, "manual")
            if manual_pick and song_prefs:
                bases = [_track_base(p) for p in song_prefs]
                if _track_base(manual_pick.get("languageCode")) not in bases:
                    manual_pick = None  # wrong-language manual must not preempt
            asr_pick = _pick_caption_track(tracks, song_prefs, "asr")
            for kind, pick, flag, outname in (
                ("manual", manual_pick, "writesubtitles", "subs_cc.ass"),
                ("auto", asr_pick, "writeautomaticsub", "subs_asrcc.ass"),
            ):
                if not pick:
                    continue
                lang = pick.get("languageCode")
                opts = {
                    **base,
                    "skip_download": True,
                    flag: True,
                    "subtitleslangs": [lang],
                    "subtitlesformat": "json3",
                    "outtmpl": os.path.join(tmp, f"cc_{kind}.%(ext)s"),
                }
                with yt_dlp.YoutubeDL(opts) as ydl:
                    ydl.download([track.url])
                # yt-dlp inserts the track language id before the extension;
                # auto-caption tracks may only offer vtt instead of json3.
                cands = sorted(
                    glob.glob(os.path.join(tmp, f"cc_{kind}*.json3"))
                    + glob.glob(os.path.join(tmp, f"cc_{kind}*.vtt")),
                    key=lambda p: os.path.getsize(p), reverse=True,
                )
                if not cands:
                    continue
                src = cands[0]
                if src.endswith(".json3"):
                    with open(src, encoding="utf-8") as f:
                        data = json.load(f)
                    cc_lines = _cc_to_lines(data)
                else:
                    with open(src, encoding="utf-8") as f:
                        cc_lines = _vtt_to_lines(f.read())
                if cc_lines:
                    _write_ass(_lines_to_ass_events(cc_lines, 1), os.path.join(tmp, outname))
                    cc_collected[kind] = cc_lines
                    if kind == "manual":
                        has_manual = True
                    else:
                        has_auto = True
                try:
                    os.remove(src)
                except Exception:
                    pass
            if cc_collected:
                with open(os.path.join(tmp, "lines_cc.json"), "w", encoding="utf-8") as f:
                    json.dump(cc_collected, f, ensure_ascii=False)
        except Exception as e:
            print(f"[preprocess] CC subs unavailable for {track.title}: {e}", flush=True)
        return has_manual, has_auto

    def _start_asr_correction(self, track, raw_words, llm=None, duration_hint=None):
        if not raw_words or not bool(getattr(self, "llm_asr_correct", True)):
            return None
        if not _gemini_api_key():
            return None
        return _AsrCorrectionJob(
            track, raw_words, llm=llm, duration=duration_hint
        ).start()

    def _begin_asr(self, track, tmp, audio_path=None, llm=None, duration_hint=None):
        """Run Cohere ASR (before separation) and start optional LLM
        correction on a background thread. Returns (raw_words, job)."""
        try:
            words = self._transcribe_words(track, tmp, audio_path=audio_path)
        except Exception as e:
            print(f"[preprocess] ASR subs unavailable for {track.title}: {e}", flush=True)
            return [], None
        if not words:
            return [], None
        return words, self._start_asr_correction(
            track, words, llm=llm, duration_hint=duration_hint
        )

    def _finish_asr_subs(self, track, tmp, raw_words, corr_job=None):
        """Wait for optional LLM correction and write transcript/lines/ASS."""
        try:
            if not raw_words:
                return False, []
            words = raw_words
            if corr_job is not None:
                corrected = corr_job.wait()
                if corrected:
                    try:
                        with open(os.path.join(tmp, "transcript_raw.json"), "w", encoding="utf-8") as f:
                            json.dump({"words": raw_words}, f, ensure_ascii=False)
                    except Exception:
                        pass
                    words = corrected
            with open(os.path.join(tmp, "transcript.json"), "w", encoding="utf-8") as f:
                json.dump({"words": words}, f, ensure_ascii=False)
            lines = _words_to_lines(words)
            if not lines:
                return False, words
            with open(os.path.join(tmp, "lines_asr.json"), "w", encoding="utf-8") as f:
                json.dump(lines, f, ensure_ascii=False)
            _write_ass(_lines_to_ass_events(lines, 1), os.path.join(tmp, "subs_asr.ass"))
            return True, words
        except Exception as e:
            print(f"[preprocess] ASR subs unavailable for {track.title}: {e}", flush=True)
            return False, []

    def _make_asr_subs(self, track, tmp, audio_path=None, llm=None, duration_hint=None):
        """Synchronous ASR helper kept for callers/tests: Cohere ASR +
        optional LLM correction -> transcript/lines/ASS."""
        raw_words, job = self._begin_asr(
            track, tmp, audio_path=audio_path, llm=llm, duration_hint=duration_hint
        )
        return self._finish_asr_subs(track, tmp, raw_words, job)

    def _transcribe_words(self, track, tmp, audio_path=None):
        """Whole-file Cohere Transcribe 2 with word timestamps (mixed audio).
        Uses video.mp4 by default or audio_path for audio-only entries
        (Spotify cable captures). Serialized by _asr_lock so YouTube and
        Spotify workers don't run the shared model concurrently."""
        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        wav = os.path.join(tmp, "asr.wav")
        audio_src = audio_path or os.path.join(tmp, "video.mp4")
        subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-i", audio_src,
             "-vn", "-ar", "44100", "-ac", "2", wav],
            check=True,
        )
        try:
            import torch
            from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

            os.environ.setdefault(
                "HF_HOME", os.path.join(_REPO_ROOT, "data", "hf_cache")
            )
            mid = os.getenv("SYTKTV_COHERE_MODEL", "CohereLabs/cohere-transcribe-2.0")
            from backend.services.gpu_queue import gpu_slot

            try:
                from backend.services.karaoke_sep import _wait_for_live_idle

                _wait_for_live_idle()
            except Exception:
                pass
            with self._asr_lock:
                with gpu_slot("cohere-asr"):
                    if self._cohere_model is None:
                        print(f"[preprocess] loading Cohere model {mid} (first run downloads weights)", flush=True)
                        self._cohere_processor = AutoProcessor.from_pretrained(mid)
                        self._cohere_model = AutoModelForSpeechSeq2Seq.from_pretrained(
                            mid, torch_dtype=torch.bfloat16
                        ).eval()
                    model = self._cohere_model
                    proc = self._cohere_processor
                    device = "cuda" if torch.cuda.is_available() else "cpu"
                    model = model.to(device)
                    inputs = proc.apply_transcription_request(wav, language=None).to(
                        model.device, dtype=model.dtype
                    )
                    with torch.inference_mode():
                        out = model.generate(**inputs, return_alignment_logits=True)
                    seqs = out.sequences if hasattr(out, "sequences") else out
                    texts = proc.decode(
                        seqs, skip_special_tokens=True,
                        audio_chunk_index=inputs["audio_chunk_index"],
                    )
                    aligned = proc.align_word_timestamps(
                        texts, out.alignment_logits, inputs["attention_mask"],
                        language=None, audio_chunk_index=inputs["audio_chunk_index"],
                    )
            item = aligned[0] if isinstance(aligned, list) else aligned
            words = [
                {
                    "text": c["text"],
                    "start": round(float(c["timestamp"][0]), 3),
                    "end": round(float(c["timestamp"][1]), 3),
                }
                for c in item.get("chunks", [])
                if c.get("text", "").strip()
            ]
            return words
        finally:
            try:
                os.remove(wav)
            except Exception:
                pass

    def prepare_audio_lyrics(self, track, tmp, audio_path, duration_hint=None):
        """Phase 1 of audio-only lyrics (Spotify captures): LLM metadata +
        Cohere ASR run first, then optional LLM correction starts in a
        background thread so it overlaps the caller's separation phase.
        Returns state for finish_audio_lyrics()."""
        try:
            duration = None
            for _cand in (getattr(track, "duration", None), duration_hint):
                if _cand:
                    try:
                        duration = float(_cand)
                        break
                    except Exception:
                        pass
            llm = self._llm_parse_cached(track) if _gemini_api_key() else None
            if llm and llm.get("language"):
                song_prefs = [llm["language"]]
            else:
                song_prefs = _detect_song_language(
                    f"{getattr(track, 'title', '') or ''} {getattr(track, 'artist', '') or ''}"
                )
            song_base = _track_base(song_prefs[0]) if song_prefs else ""
            raw_words, corr_job = self._begin_asr(
                track, tmp, audio_path=audio_path, llm=llm, duration_hint=duration,
            )
            return {
                "track": track,
                "tmp": tmp,
                "duration": duration,
                "llm": llm,
                "song_prefs": song_prefs,
                "song_base": song_base,
                "raw_words": raw_words,
                "correction_job": corr_job,
            }
        except Exception as e:
            print(f"[preprocess] audio lyrics prep unavailable for {track.title}: {e}", flush=True)
            return {"track": track, "tmp": tmp, "error": str(e)}

    def finish_audio_lyrics(self, state):
        """Phase 2 of audio-only lyrics: after separation, wait for optional
        LLM correction, fetch LRCLIB, select source and write lyrics assets."""
        try:
            if not state or state.get("error"):
                return {}
            track = state["track"]
            tmp = state["tmp"]
            duration = state.get("duration")
            llm = state.get("llm")
            song_prefs = state.get("song_prefs") or []
            song_base = state.get("song_base") or ""
            lrc_result = self._make_lrc_subs(
                track, tmp, llm, song_base, duration_override=duration
            )
            has_asr, asr_words = self._finish_asr_subs(
                track, tmp, state.get("raw_words") or [], state.get("correction_job")
            )
            if (
                lrc_result
                and lrc_result.get("kind") == "synced"
                and lrc_result.get("word_sync")
                and lrc_result.get("duration_diff") is not None
                and lrc_result["duration_diff"] <= 1.0
            ):
                selected_subs, selected_source = "subs_lrc.ass", "lrclib-word"
            elif has_asr:
                selected_subs, selected_source = "subs_asr.ass", "cohere"
            elif lrc_result and not lrc_result.get("low"):
                selected_subs, selected_source = "subs_lrc.ass", "lrclib"
            elif lrc_result:
                selected_subs, selected_source = "subs_lrc.ass", "lrclib-low"
            else:
                _write_ass(
                    [(0.0, float(duration or 30.0), "♪ No lyrics found for this song")],
                    os.path.join(tmp, "subs_none.ass"),
                )
                selected_subs, selected_source = "subs_none.ass", "none"
            base_lang = _track_base(song_prefs[0]) if song_prefs else ""
            sample = ""
            if lrc_result:
                sample += lrc_result.get("text") or ""
            if asr_words:
                sample += " ".join(w["text"] for w in asr_words)
            if base_lang in ("ja", "ko", "zh"):
                script_family = base_lang
            elif any(0x3040 <= ord(c) <= 0x30FF or 0xFF66 <= ord(c) <= 0xFF9D for c in sample):
                script_family = "ja"
            elif any(0xAC00 <= ord(c) <= 0xD7A3 for c in sample):
                script_family = "ko"
            elif any(0x3400 <= ord(c) <= 0x9FFF or 0xF900 <= ord(c) <= 0xFAFF for c in sample):
                script_family = "zh"
            else:
                script_family = None
            return {
                "cc_manual": False,
                "cc_asr": False,
                "selected_subs": selected_subs,
                "selected_source": selected_source,
                "song_language": song_prefs[0] if song_prefs else "",
                "script_family": script_family,
                "llm": llm,
                "lrclib_confidence": (
                    "low" if lrc_result and lrc_result.get("low")
                    else ("accepted" if lrc_result else None)
                ),
                "lrclib_word_sync": bool(lrc_result and lrc_result.get("word_sync")),
                "lrclib_duration_diff": (
                    round(float(lrc_result["duration_diff"]), 2)
                    if lrc_result and lrc_result.get("duration_diff") is not None else None
                ),
                "duration": duration,
            }
        except Exception as e:
            print(f"[preprocess] audio lyrics unavailable for {track.title}: {e}", flush=True)
            return {}

    def build_audio_lyrics(self, track, tmp, audio_path, duration_hint=None):
        """Synchronous wrapper for the two-phase audio lyrics pipeline."""
        state = self.prepare_audio_lyrics(
            track, tmp, audio_path, duration_hint=duration_hint
        )
        return self.finish_audio_lyrics(state)

def _lrc_enhanced_lines(text):
    """Enhanced LRC with inline word tags (<mm:ss.xx>word) -> structured
    lines with word timings (extension parseEnhancedLrc port).
    Returns None when no word tags are present."""
    lines = []
    saw_words = False
    for raw in (text or "").splitlines():
        m = re.match(r"\[(\d+):(\d+(?:\.\d+)?)\]\s*(.*)$", raw.strip())
        if not m:
            continue
        t = int(m.group(1)) * 60 + float(m.group(2))
        rest = m.group(3) or ""
        tags = list(re.finditer(r"<(\d+):(\d+(?:\.\d+)?)>", rest))
        if not tags:
            lines.append({"start": t, "end": None, "text": rest.strip(), "words": None})
            continue
        saw_words = True
        words = []
        for idx, tm in enumerate(tags):
            wstart = int(tm.group(1)) * 60 + float(tm.group(2))
            wend = None
            if idx + 1 < len(tags):
                wend = int(tags[idx + 1].group(1)) * 60 + float(tags[idx + 1].group(2))
            seg_end = tags[idx + 1].start() if idx + 1 < len(tags) else len(rest)
            wtext = rest[tm.end():seg_end].strip()
            if wtext:
                words.append({"text": wtext, "start": wstart, "end": wend})
        lines.append({"start": t, "end": None, "text": rest, "words": words or None})
    if not saw_words:
        return None
    for i, line in enumerate(lines):
        nxt = lines[i + 1]["start"] if i + 1 < len(lines) else None
        if line.get("words"):
            if line["words"][-1]["end"] is None:
                line["words"][-1]["end"] = nxt if nxt is not None else line["words"][-1]["start"] + 1.0
            line["end"] = nxt if nxt is not None else line["words"][-1]["end"]
            line["text"] = " ".join(w["text"] for w in line["words"])
        else:
            line["end"] = nxt if nxt is not None else line["start"] + 6.0
    return lines


_LRC_RE = re.compile(r"\[(\d+):(\d{1,2})(?:\.(\d{1,3}))?\](.*)")


def _lrc_to_events(lrc_text, duration):
    events = []
    for line in lrc_text.splitlines():
        m = _LRC_RE.match(line.strip())
        if not m:
            continue
        text = m.group(4).strip()
        if not text:
            continue
        start = int(m.group(1)) * 60 + int(m.group(2))
        frac = (m.group(3) or "0").ljust(3, "0")[:3]
        start += int(frac) / 1000.0
        events.append([start, None, text])
    events.sort(key=lambda e: e[0])
    for i, ev in enumerate(events):
        if i + 1 < len(events):
            ev[1] = events[i + 1][0]
        elif duration and duration > ev[0]:
            ev[1] = min(duration, ev[0] + 6.0)
        else:
            ev[1] = ev[0] + 6.0
    return [(s, e, t) for s, e, t in events if e > s]


def _ass_time(sec):
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    cs = int(round((sec - int(sec)) * 100))
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _escape_ass_text(text):
    return (
        text.replace("\\", "/")
        .replace("{", "(")
        .replace("}", ")")
        .replace("\n", " ")
    )


_SENTENCE_END_RE = re.compile(r"[.!?\u3002\uff01\uff1f\u2026][\"'\u201d\u2019)\]]*$")


def _is_cjk_char(ch):
    return _char_script(ch) != "arial"


def _is_nospace_char(ch):
    """Script chars written without inter-word spaces (Japanese kanji/
    kana, Chinese han). Hangul is NOT here: Korean keeps eojeol spaces,
    so word separators must be preserved for ko."""
    return _char_script(ch) in ("kana", "han")


def _join_cjk_words(words, family):
    """Join word texts for display: no separator between CJK boundary
    chars for ja/zh (ASR fragments rejoin into continuous script);
    spaces elsewhere. Returns (text, [(start,end)] orig ranges)."""
    parts, ranges, pos = [], [], 0
    for i, w in enumerate(words):
        if i > 0:
            prev = words[i - 1]["text"]
            cur = w["text"]
            sep = ""
            if family in ("ja", "zh") and prev and cur and _is_nospace_char(prev[-1]) and _is_nospace_char(cur[0]):
                sep = ""
            else:
                sep = " "
            parts.append(sep)
            pos += len(sep)
        ranges.append((pos, pos + len(w["text"])))
        parts.append(w["text"])
        pos += len(w["text"])
    return "".join(parts), ranges


# No-space scripts only (han + kana). Hangul deliberately excluded:
# Korean text keeps its word spaces and must never be de-spaced.
_CJK_RANGE = "[\u3400-\u9fff\u3040-\u30ff\uf900-\ufaff]"


def _despace_cjk_text(text):
    return re.sub(r"(?<=" + _CJK_RANGE + r") (?=" + _CJK_RANGE + r")", "", text or "")


def _words_to_lines(words):
    """Group ASR words into structured lines {start,end,text,words}.
    Lines break on pauses, duration/length caps, and sentence-ending
    punctuation (periods/question/exclamation mark ends a line)."""
    grouped = []
    cur = []
    for w in words:
        if cur:
            gap = w["start"] - cur[-1]["end"]
            dur = w["end"] - cur[0]["start"]
            chars = sum(len(x["text"]) + 1 for x in cur)
            if gap > 0.7 or dur > 6.5 or chars > 48:
                grouped.append(cur)
                cur = []
        cur.append(w)
        if _SENTENCE_END_RE.search((w["text"] or "").strip()):
            grouped.append(cur)
            cur = []
    if cur:
        grouped.append(cur)
    out = []
    for li, line in enumerate(grouped):
        start = float(line[0]["start"])
        end = float(line[-1]["end"])
        if li + 1 < len(grouped):
            nxt = float(grouped[li + 1][0]["start"])
            end = min(end + 0.5, nxt) if nxt > end else end + 0.3
        else:
            end = end + 0.5
        _all = "".join(w["text"] for w in line)
        if any(_char_script(c) == "kana" for c in _all):
            _fam = "ja"
        elif any(_char_script(c) == "malgun" for c in _all):
            _fam = "ko"
        elif any(_char_script(c) == "han" for c in _all):
            _fam = "zh"
        else:
            _fam = None
        out.append({
            "start": start,
            "end": max(end, start + 0.5),
            "text": _join_cjk_words(line, _fam)[0],
            "words": [
                {"text": w["text"], "start": float(w["start"]), "end": float(w["end"])}
                for w in line
            ],
        })
    return out


_ASS_BASE_MARGIN_V = 80
_ASS_LINE_H = 88
_RUBY_FS = 30
_RUBY_FS_ZH = _RUBY_FS - 6  # Chinese pinyin ruby renders 6pt smaller than romaji (24 vs 30)
_LATIN_SIZE_OFFSET = -4  # pt vs CJK at same scale (Latin-script lines a bit smaller)


def _contains_cjk(text):
    for ch in text or "":
        o = ord(ch)
        if (0x3040 <= o <= 0x30FF or 0xAC00 <= o <= 0xD7A3
                or 0x3400 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF
                or 0x20000 <= o <= 0x2A6DF):
            return True
    return False
_ASS_PLAY_X = 640
_ASS_PLAY_Y = 720


def _karaoke_current_text(line):
    """Full-size karaoke text for the current-line segment."""
    words = line.get("words") or []
    start = float(line["start"])
    end = float(line["end"])
    if words:
        first_start = float(words[0]["start"])
        parts = []
        if first_start - start > 0.01:
            parts.append("{\\kf%d} " % max(1, int(round((first_start - start) * 100))))
        prev_end = first_start
        for wi, w in enumerate(words):
            dur_cs = max(1, int(round((float(w["end"]) - prev_end) * 100)))
            if wi > 0:
                sep = w.get("sep")
                if sep is None:
                    prev_t = words[wi - 1]["text"]
                    cur_t = w["text"]
                    sep = "" if (prev_t and cur_t and _is_nospace_char(prev_t[-1]) and _is_nospace_char(cur_t[0])) else " "
                parts.append(sep)
            parts.append("{\\kf%d}%s" % (dur_cs, _escape_ass_text(w["text"])))
            prev_end = float(w["end"])
        return "".join(parts)
    return "{\\kf%d}%s" % (
        max(1, int(round((end - start) * 100))), _escape_ass_text(line["text"]))


_pil_fonts = {}

# Rendered-advance factors measured against mpv/libass: CJK fonts render
# at ~0.75-0.77x their nominal advance (libass line-metric scaling),
# Arial at 1.0x. Per-script measurement fonts match the \fn pinning.
_FONT_FILES = {
    "malgun": (r"C:\Windows\Fonts\malgunbd.ttf", r"C:\Windows\Fonts\malgun.ttf"),
    "han": (r"C:\Windows\Fonts\simkai.ttf", r"C:\Windows\Fonts\msyhbd.ttc"),
    "kana": (r"C:\Windows\Fonts\YuGothB.ttc", r"C:\Windows\Fonts\YuGothR.ttc"),
    "arial": ("arial.ttf", r"C:\Windows\Fonts\arial.ttf"),
}
_FONT_FACTOR = {"malgun": 0.75, "han": 0.98, "kana": 0.77, "arial": 1.0}
_FONT_FAMILY = {"malgun": "Malgun Gothic", "han": "KaiTi", "kana": "Yu Gothic", "arial": "Arial"}

# Downloaded brush-calligraphy fonts (data/preprocess_models/fonts/) only
# resolvable by mpv once copied into C:\Windows\Fonts (mpv's embedded
# fontconfig ignores per-user dirs and FONTCONFIG_FILE). When present
# there they take precedence per script class.
_BRUSH_FONTS = {
    "han": ("MaShanZheng-Regular.ttf", "Ma Shan Zheng", 0.76),
    "kana": ("YujiSyuku-Regular.ttf", "Yuji Syuku", 0.76),
    "malgun": ("NanumBrushScript-Regular.ttf", "Nanum Brush Script", 0.75),
}
_font_spec_cache = {}


def _font_spec(cls):
    """(family, measurement files, render factor) for a script class,
    preferring installed brush-calligraphy fonts when available."""
    if cls in _font_spec_cache:
        return _font_spec_cache[cls]
    spec = (_FONT_FAMILY[cls], _FONT_FILES[cls], _FONT_FACTOR[cls])
    brush = _BRUSH_FONTS.get(cls)
    if brush:
        fname, family, factor = brush
        if os.path.exists(os.path.join(r"C:\Windows\Fonts", fname)):
            local = os.path.join(
                _REPO_ROOT, "data", "preprocess_models", "fonts", fname
            )
            files = (local, os.path.join(r"C:\Windows\Fonts", fname))
            spec = (family, files, factor)
    _font_spec_cache[cls] = spec
    return spec


def _char_script(ch):
    o = ord(ch)
    if 0xAC00 <= o <= 0xD7A3:
        return "malgun"
    if 0x3040 <= o <= 0x30FF or 0xFF66 <= o <= 0xFF9D:
        return "kana"
    if 0x3400 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF or 0x20000 <= o <= 0x2A6DF:
        return "han"
    return "arial"


def _line_font_key(text, family=None):
    """Font key for a line (event \\fn pinning). With a known song script
    family the whole track uses one CJK font (ja -> Yu Gothic for han and
    kana alike, ko -> Malgun, zh -> KaiTi for han); without one, fall
    back to the line's dominant script."""
    if family == "ja":
        return "kana"
    if family == "ko":
        return "malgun"
    if family == "zh":
        for ch in text or "":
            if _char_script(ch) == "han":
                return "han"
        for ch in text or "":
            if _char_script(ch) == "kana":
                return "kana"
        return "arial"
    counts = {}
    for ch in text or "":
        k = _char_script(ch)
        if k != "arial":
            counts[k] = counts.get(k, 0) + 1
    if not counts:
        return "arial"
    return max(counts.items(), key=lambda kv: kv[1])[0]


def _pil_font(script, size):
    key = (script, size)
    if key not in _pil_fonts:
        font = None
        try:
            from PIL import ImageFont

            for cand in _font_spec(script)[1]:
                try:
                    font = ImageFont.truetype(cand, size)
                    break
                except Exception:
                    continue
        except Exception:
            font = None
        _pil_fonts[key] = font
    return _pil_fonts[key]


def _text_width(s, size=52, cjk=None, script=None):
    """Rendered width (PlayRes px) of a string at font size, measured with
    the same per-script fonts mpv/libass renders (with empirical CJK
    scale factors). script forces one font ("yu"/"malgun"/"arial");
    cjk=True/False is the legacy forced-Yu/Arial shorthand."""
    if script is None and cjk is not None:
        script = "han" if cjk else "arial"
    if script is not None:
        font = _pil_font(script, size)
        if font is not None:
            try:
                return float(font.getlength(s)) * _font_spec(script)[2]
            except Exception:
                pass
    else:
        total = 0.0
        run, run_script = "", None
        ok = True
        for ch in s:
            k = _char_script(ch)
            if run and k != run_script:
                font = _pil_font(run_script, size)
                if font is None:
                    ok = False
                    break
                total += float(font.getlength(run)) * _font_spec(run_script)[2]
                run = ""
            run += ch
            run_script = k
        if ok and run:
            font = _pil_font(run_script, size)
            if font is not None:
                total += float(font.getlength(run)) * _font_spec(run_script)[2]
                return total
    import unicodedata

    scale = size / 52.0
    w = 0.0
    for ch in s:
        if ch == " ":
            w += 14.0
        elif unicodedata.east_asian_width(ch) in ("W", "F"):
            w += 52.0
        else:
            w += 27.0
    return w * scale


_THIN_SPACE = "\u2009"


def _expand_text_for_ruby_korean(text, groups, font_key="malgun", ruby_key=None, ruby_fs=None, word_ranges=None):
    """Korean ruby expansion: never insert spaces inside words. Instead,
    put the spaces needed to accommodate wider romanizations into the
    spaces between words (regular spaces measured in the pinned font).
    Returns (expanded_text, [(start, len, reading)] in expanded text,
    char_pos mapping each original char index to its expanded index)."""
    text = text or ""
    space_w = _text_width(" ", 52, script=font_key) or 15.0
    word_ranges = [(ws, we) for ws, we in (word_ranges or []) if we > ws]
    gaps = []
    for m in re.finditer(r"[ \t]+", text):
        gs, ge = m.start(), m.end()
        if gs <= 0 or ge >= len(text):
            continue
        # When word timings are available, only spaces between words count;
        # never widen whitespace inside a timed word.
        if any(ws < ge and we > gs for ws, we in word_ranges):
            continue
        gaps.append((gs, ge))
    gap_add = [0] * len(gaps)
    if gaps:
        for _base, reading, cs, clen in groups:
            if not reading or clen <= 0:
                continue
            seg = text[cs:cs + clen]
            extra = (
                _text_width(reading, ruby_fs or _RUBY_FS, script=ruby_key or font_key)
                - _text_width(seg, 52, script=font_key)
            ) * 0.92
            if extra <= 0:
                continue
            n = int(round(extra / space_w))
            if n <= 0:
                continue
            prev_i = next_i = None
            for gi, (gs, ge) in enumerate(gaps):
                if ge <= cs:
                    prev_i = gi
                elif gs >= cs + clen:
                    next_i = gi
                    break
            if prev_i is not None and gaps[prev_i][1] > cs:
                prev_i = None
            if next_i is not None and gaps[next_i][0] < cs + clen:
                next_i = None
            if prev_i is not None and next_i is not None:
                before = n // 2
                gap_add[prev_i] += before
                gap_add[next_i] += n - before
            elif prev_i is not None:
                gap_add[prev_i] += n
            elif next_i is not None:
                gap_add[next_i] += n
    add_before = {}
    for gi, (_gs, ge) in enumerate(gaps):
        if gap_add[gi] > 0:
            add_before[ge] = add_before.get(ge, 0) + gap_add[gi]
    out = []
    char_pos = [0] * len(text)
    out_len = 0
    for ci, ch in enumerate(text):
        add = add_before.get(ci, 0)
        if add:
            out.append(" " * add)
            out_len += add
        char_pos[ci] = out_len
        out.append(ch)
        out_len += 1
    exp_text = "".join(out)
    spans = []
    for _base, reading, cs, clen in groups:
        if not reading or clen <= 0:
            continue
        spans.append((char_pos[cs], clen, reading))
    return exp_text, spans, char_pos


def _expand_text_for_ruby(text, groups, font_key="han", ruby_key=None, ruby_fs=None):
    """Widen original-script groups with regular spaces (measured in the
    pinned line font — hair/thin spaces have wildly font-dependent
    advances) so each group is (within a small tolerance) as wide as
    its fixed-size romanization. Per-gap counts are divided across
    gaps so total expansion tracks the deficit. Returns
    (expanded_text, [(start, len, reading)] with spans in expanded text)."""
    space_w = _text_width(" ", 52, script=font_key) or 15.0
    parts, spans = [], []
    ins_before = [0] * (len(text) + 1)
    pos = 0
    out_len = 0
    for _base, reading, cs, clen in groups:
        if not reading:
            continue
        head = text[pos:cs]
        parts.append(head)
        out_len += len(head)
        seg = text[cs:cs + clen]
        extra = (_text_width(reading, ruby_fs or _RUBY_FS, script=ruby_key or font_key) - _text_width(seg, 52, script=font_key)) * 0.92
        if extra <= 0 or clen == 0:
            spans.append((out_len, clen, reading))
            parts.append(seg)
            out_len += clen
        elif clen > 1:
            n = int(round(extra / ((clen - 1) * space_w)))
            if n > 0:
                for k in range(1, clen):
                    ins_before[cs + k] += n
            exp = (" " * n).join(list(seg)) if n > 0 else seg
            spans.append((out_len, len(exp), reading))
            parts.append(exp)
            out_len += len(exp)
        else:
            n = int(round(extra / space_w))
            before = n // 2
            ins_before[cs] += before
            ins_before[cs + 1] += n - before
            exp = " " * before + seg + " " * (n - before)
            spans.append((out_len, len(exp), reading))
            parts.append(exp)
            out_len += len(exp)
        pos = cs + clen
    parts.append(text[pos:])
    return "".join(parts), spans, ins_before


_NUMERAL_KANJI = "零一二三四五六七八九十百千万"


def _fix_split_counter_groups(groups, text, prev_text=None, next_text=None):
    """Fix people-counter readings split across ASR lines (…を二 | 人を…):
    the trailing numeral group takes the whole counter reading
    (futari) and the leading 人 group on the next line drops its
    reading (would otherwise read 'ni' + 'nin')."""
    if not text:
        return groups
    try:
        from backend.services.romanization import romanize_groups as _rg
    except Exception:
        return groups
    prev_is_split = False
    if prev_text and text.startswith("人"):
        for _b, _r, _s, _l in _rg(prev_text, "ja"):
            if (
                _r and _s + _l == len(prev_text) and _r.endswith("ni")
                and _b and all(c in _NUMERAL_KANJI for c in _b)
            ):
                prev_is_split = True
                break
    out = []
    for base, reading, start, length in groups:
        if reading and prev_is_split and start == 0 and base.startswith("人"):
            suffix = base[1:]
            if suffix:
                srom = reading[3:] if reading.startswith("nin") else reading
                if suffix == "を" and srom == "wo":
                    srom = "o"
                elif suffix == "は" and srom == "ha":
                    srom = "wa"
                elif suffix == "へ" and srom == "he":
                    srom = "e"
                out.append((suffix, srom or None, 1, len(suffix)))
            continue
        if (
            reading and next_text and next_text.startswith("人")
            and start + length == len(text) and reading.endswith("ni")
            and base and all(c in _NUMERAL_KANJI for c in base)
        ):
            _r = "".join(_rr or _bb for _bb, _rr, _s2, _l2 in _rg(base + "人", "ja"))
            if _r:
                reading = _r
        out.append((base, reading, start, length))
    return out


def _expand_line_for_ruby(line, family=None, prev_text=None, next_text=None):
    """Apply ruby-driven spacing expansion to a structured line.
    Returns (display_line, [(start, len, reading, t_start, t_end)]) with
    spans in display text and each span's sung-time window (word times
    for word-timed lines; char-proportional for plain lines)."""
    from backend.services.romanization import romanize_groups

    mode = family if family in ("ja", "zh") else None
    words = line.get("words") or []
    if family == "ko":
        if words:
            display_text, ranges = _join_cjk_words(words, "ko")
            groups = romanize_groups(display_text, None)
            fk = _line_font_key(display_text, family)
            exp_text, espans, char_pos = _expand_text_for_ruby_korean(
                display_text, groups, fk,
                ruby_key=("kana" if fk == "han" else None),
                ruby_fs=_RUBY_FS, word_ranges=ranges)
            new_words = []
            for wi, ((ws, we), w) in enumerate(zip(ranges, words)):
                if we > ws and ws < len(char_pos):
                    wtext = exp_text[char_pos[ws]:char_pos[we - 1] + 1]
                else:
                    wtext = ""
                nw = {"text": wtext, "start": w["start"], "end": w["end"]}
                if wi > 0:
                    pws, pwe = ranges[wi - 1]
                    prev_end = (
                        char_pos[pwe - 1] + 1
                        if pwe > pws and pwe - 1 < len(char_pos) else 0
                    )
                    cur_start = char_pos[ws] if ws < len(char_pos) else len(exp_text)
                    if cur_start >= prev_end:
                        nw["sep"] = exp_text[prev_end:cur_start]
                new_words.append(nw)
            spans = []
            orig_groups = [(cs, clen) for _b, r, cs, clen in groups if r and clen > 0]
            total_chars = max(1, len(display_text))
            ls, le = float(line["start"]), float(line["end"])
            for (s, l, r), (ocs, oclen) in zip(espans, orig_groups):
                overlaps = [
                    words[k] for k, (ws, we) in enumerate(ranges)
                    if ws < ocs + oclen and we > ocs
                ]
                if overlaps:
                    ts, te = float(overlaps[0]["start"]), float(overlaps[-1]["end"])
                else:
                    ts = ls + (ocs / total_chars) * (le - ls)
                    te = ls + ((ocs + oclen) / total_chars) * (le - ls)
                spans.append((s, l, r, ts, te))
            return {
                "start": line["start"], "end": line["end"], "text": exp_text,
                "words": new_words,
            }, spans
        display_text = line["text"]
        groups = romanize_groups(display_text, None)
        fk = _line_font_key(display_text, family)
        exp_text, espans, _char_pos = _expand_text_for_ruby_korean(
            display_text, groups, fk,
            ruby_key=("kana" if fk == "han" else None),
            ruby_fs=_RUBY_FS)
        spans = []
        orig_groups = [(cs, clen) for _b, r, cs, clen in groups if r and clen > 0]
        total_chars = max(1, len(display_text))
        ls, le = float(line["start"]), float(line["end"])
        for (s, l, r), (ocs, oclen) in zip(espans, orig_groups):
            ts = ls + (ocs / total_chars) * (le - ls)
            te = ls + ((ocs + oclen) / total_chars) * (le - ls)
            spans.append((s, l, r, ts, te))
        return {
            "start": line["start"], "end": line["end"], "text": exp_text, "words": None,
        }, spans
    if family in ("ja", "zh"):
        # Unified full-text grouping: ASR fragments rejoin into continuous
        # script so compounds (e.g. 美しく) romanize as whole words.
        if words:
            display_text, ranges = _join_cjk_words(words, family)
        else:
            display_text = _despace_cjk_text(line["text"])
            ranges = []
        groups = romanize_groups(display_text, mode)
        if family == "ja":
            groups = _fix_split_counter_groups(groups, display_text, prev_text, next_text)
        fk = _line_font_key(display_text, family)
        exp_text, espans, ins = _expand_text_for_ruby(
            display_text, groups, fk, ruby_key=("kana" if fk == "han" else None),
            ruby_fs=(_RUBY_FS_ZH if family == "zh" else _RUBY_FS))
        pref = [0]
        for _v in ins:
            pref.append(pref[-1] + _v)

        def _exp_idx(orig_pos):
            return orig_pos + pref[orig_pos]

        new_words = [
            {"text": exp_text[_exp_idx(ws):_exp_idx(we)], "start": w["start"], "end": w["end"]}
            for (ws, we), w in zip(ranges, words)
        ]
        spans = []
        orig_groups = [(cs, clen) for _b, r, cs, clen in groups if r]
        total_chars = max(1, len(display_text))
        ls, le = float(line["start"]), float(line["end"])
        for (s, l, r), (ocs, oclen) in zip(espans, orig_groups):
            overlaps = [words[k] for k, (ws, we) in enumerate(ranges) if ws < ocs + oclen and we > ocs]
            if overlaps:
                ts, te = float(overlaps[0]["start"]), float(overlaps[-1]["end"])
            else:
                ts = ls + (ocs / total_chars) * (le - ls)
                te = ls + ((ocs + oclen) / total_chars) * (le - ls)
            spans.append((s, l, r, ts, te))
        return {
            "start": line["start"], "end": line["end"], "text": exp_text,
            "words": new_words or None,
        }, spans
    if words:
        new_words, spans, offset = [], [], 0
        for w in words:
            _fk = _line_font_key(w["text"], family)
            exp_text, wspans, _ins = _expand_text_for_ruby(
                w["text"], romanize_groups(w["text"], mode), _fk,
                ruby_key=("kana" if _fk == "han" else None),
                ruby_fs=(_RUBY_FS_ZH if family == "zh" else _RUBY_FS))
            for s, l, r in wspans:
                spans.append((offset + s, l, r, float(w["start"]), float(w["end"])))
            new_words.append({"text": exp_text, "start": w["start"], "end": w["end"]})
            offset += len(exp_text) + 1
        return {
            "start": line["start"], "end": line["end"],
            "text": " ".join(w["text"] for w in new_words), "words": new_words,
        }, spans
    groups = romanize_groups(line["text"], mode)
    _fk = _line_font_key(line["text"], family)
    exp_text, espans, _ins = _expand_text_for_ruby(
        line["text"], groups, _fk, ruby_key=("kana" if _fk == "han" else None),
        ruby_fs=(_RUBY_FS_ZH if family == "zh" else _RUBY_FS))
    spans = []
    orig_groups = [(cs, clen) for _b, r, cs, clen in groups if r]
    total_chars = max(1, len(line["text"]))
    ls, le = float(line["start"]), float(line["end"])
    for (s, l, r), (ocs, oclen) in zip(espans, orig_groups):
        ts = ls + (ocs / total_chars) * (le - ls)
        te = ls + ((ocs + oclen) / total_chars) * (le - ls)
        spans.append((s, l, r, ts, te))
    return {
        "start": line["start"], "end": line["end"], "text": exp_text, "words": None,
    }, spans


def _romanize_text(text, mode=None, prev_text=None, next_text=None):
    """Replace each romanization group span with its reading (original
    kept where no reading) — the romanization-only display text."""
    from backend.services.romanization import romanize_groups

    groups = romanize_groups(text, mode)
    if mode == "ja":
        groups = _fix_split_counter_groups(groups, text, prev_text, next_text)
    if not groups:
        return text
    out, pos = [], 0
    for base, reading, start, length in groups:
        out.append(text[pos:start])
        out.append(reading if reading else base)
        pos = start + length
    out.append(text[pos:])
    return "".join(out)


def _romanized_line(line, family=None, prev_text=None, next_text=None):
    mode = family if family in ("ja", "zh") else None
    words = line.get("words") or []
    if words and family == "ja":
        # ASR fragments (美|しく) romanize wrongly per-fragment; when
        # full-text grouping disagrees with per-word readings, use the
        # full-text reading for the whole line (correct text over
        # per-word karaoke highlight for fragmented ASR lines).
        _full_text, _ = _join_cjk_words(words, "ja")
        _full_rom = _romanize_text(_full_text, "ja")
        _full_rom_ctx = _romanize_text(_full_text, "ja", prev_text, next_text)
        _per_word = "".join(_romanize_text(w["text"], "ja") for w in words)
        if (
            _full_rom_ctx != _full_rom
            or re.sub(r"\s+", "", _per_word) != re.sub(r"\s+", "", _full_rom)
        ):
            return {
                "start": line["start"], "end": line["end"],
                "text": _full_rom_ctx, "words": None,
            }
    if words:
        new_words = [
            {"text": _romanize_text(w["text"], mode), "start": w["start"], "end": w["end"]}
            for w in words
        ]
        return {
            "start": line["start"], "end": line["end"],
            "text": " ".join(w["text"] for w in new_words), "words": new_words,
        }
    return {
        "start": line["start"], "end": line["end"],
        "text": _romanize_text(line["text"], mode, prev_text, next_text), "words": None,
    }


def _lines_to_ass_events(lines, mode=1, romanize="off", scale=1.0, play_w=1280, script_family=None):
    """Structured lines -> ASS events honoring extension display modes.

    Lines are ordered by time (prev top, current middle, next bottom).
    Slot Y positions are dynamic per line: each slot clears the visual
    footprint (wrapped rows + ruby headroom) of the line below it, so
    wrapping Latin lines and CJK+ruby lines don't collide. When the
    current line leaves (at the next line's start) the whole stack
    animates up one slot over 350ms: next -> current (growing to full
    size), current -> prev (mode 3, shrinking/fading). Non-main
    segments are smaller and semi-transparent.
    Events: (start, end, text, karaoke, margin_v).
    """
    events = []
    n = len(lines)
    play_x = int(play_w) // 2
    avail_w = max(200, int(play_w) - 80)
    fs_main = max(10, int(round(52 * scale)))
    ruby_fs = max(10, int(round((_RUBY_FS_ZH if script_family == "zh" else _RUBY_FS) * scale)))
    ruby_dy = int(round(56 * scale))
    y_bottom = _ASS_PLAY_Y - _ASS_BASE_MARGIN_V
    slot_gap = max(6, int(round(10 * scale)))
    # Slot Y positions are dynamic (below, after line_fs): fixed pitch
    # assumed every line is one row, so wrapped Latin lines grew up
    # into the slot above and CJK ruby collided with the line above.
    shift_ms = 350
    if script_family in ("ja", "zh"):
        # De-space CJK fragments (legacy ASR entries) so display and
        # romanization grouping see continuous script.
        _norm = []
        for _l in lines:
            if _l.get("words"):
                _txt, _rg = _join_cjk_words(_l["words"], script_family)
                _norm.append({**_l, "text": _txt})
            else:
                _norm.append({**_l, "text": _despace_cjk_text(_l["text"])})
        lines = _norm
    if romanize == "only":
        _ctx_texts = [(_l.get("words") and _join_cjk_words(_l["words"], script_family)[0]) or _l.get("text", "") for _l in lines]
        lines = [
            _romanized_line(
                l, script_family,
                prev_text=_ctx_texts[_i - 1] if _i > 0 else None,
                next_text=_ctx_texts[_i + 1] if _i + 1 < len(lines) else None,
            )
            for _i, l in enumerate(lines)
        ]
    ruby_per_line = None
    if romanize == "above":
        # Fixed-size ruby (26pt); the original script widens (thin spaces)
        # to fit the reading instead of shrinking the reading to fit.
        ruby_per_line = []
        expanded = []
        for _i, l in enumerate(lines):
            nl, spans = _expand_line_for_ruby(
                l, script_family,
                prev_text=lines[_i - 1]["text"] if _i > 0 else None,
                next_text=lines[_i + 1]["text"] if _i + 1 < len(lines) else None,
            )
            expanded.append(nl)
            ruby_per_line.append(spans)
        lines = expanded

    # Per-line font size: CJK lines shrink-to-fit so they render on one
    # visual line (ruby positions are computed from unwrapped widths).
    # Latin lines are NOT adaptive (no shrink; they wrap naturally) and
    # carry a fixed size offset vs CJK at the same scale.
    line_fs = []
    for _l in lines:
        if _contains_cjk(_l["text"]):
            _tw = _text_width(_l["text"], fs_main, script=_line_font_key(_l["text"], script_family))
            if _tw > avail_w:
                line_fs.append(max(14, int(fs_main * avail_w / _tw)))
            else:
                line_fs.append(fs_main)
        else:
            line_fs.append(max(10, fs_main + int(round(_LATIN_SIZE_OFFSET * scale))))

    def _estimate_rows(text, lfs, fk):
        tw = _text_width(text, lfs, script=fk)
        if tw <= avail_w:
            return 1
        if _contains_cjk(text):
            return max(1, int(math.ceil(tw / avail_w)))
        space_w = _text_width(" ", lfs, script=fk) or lfs * 0.3
        rows, cur = 1, 0.0
        for word in text.split(" "):
            if not word:
                continue
            ww = _text_width(word, lfs, script=fk)
            if ww > avail_w:
                if cur > 0:
                    rows += 1
                    cur = 0.0
                extra = int(ww // avail_w)
                rows += extra
                cur = ww - extra * avail_w
            elif cur == 0.0:
                cur = ww
            elif cur + space_w + ww <= avail_w:
                cur += space_w + ww
            else:
                rows += 1
                cur = ww
        return rows

    # Per-line footprint: visual height from its bottom baseline up
    # through wrapped rows, plus ruby headroom when romanization is
    # above (ruby bottom sits lfs+10 above the baseline). The current
    # slot must clear the preview line's footprint below it; the
    # retained slot must clear the current line's footprint.
    _ruby_h = int(round(ruby_fs * 1.2))
    footprints = []
    for _i, _l in enumerate(lines):
        _fk = _line_font_key(_l["text"], script_family)
        _rows = _estimate_rows(_l["text"], line_fs[_i], _fk)
        _main_h = _rows * int(round(line_fs[_i] * 1.25))
        _extra = 0
        if ruby_per_line and ruby_per_line[_i]:
            _extra = max(0, (line_fs[_i] + 10) + _ruby_h - _main_h)
        footprints.append(_main_h + _extra)
    mid_y = [y_bottom] * n
    top_y = [y_bottom] * n
    if mode >= 2:
        for _i in range(n - 1):
            mid_y[_i] = y_bottom - footprints[_i + 1] - slot_gap
        if mode >= 3:
            for _i in range(n - 1):
                top_y[_i] = mid_y[_i + 1] - footprints[_i + 1] - slot_gap

    def _ruby_events(i, seg_start, seg_end, y_from, y_to, moving, kind):
        if not ruby_per_line or not ruby_per_line[i]:
            return []
        text = lines[i]["text"]
        lfs = line_fs[i]
        dy = lfs + 10
        fk = _line_font_key(text, script_family)
        fam = _font_spec(fk)[0]
        if script_family == "zh":
            fam = "Yu Gothic"  # pinyin in the previous sans, Han stays KaiTi
        total_w = _text_width(text, lfs, script=fk)
        out = []
        for cs, clen, reading, ts, te in ruby_per_line[i]:
            pw = _text_width(text[:cs], lfs, script=fk)
            seg_text = text[cs:cs + clen]
            # Per-character events when the reading splits into as many
            # syllables as original-script characters (Chinese pinyin):
            # each syllable centers over its own character.
            syllables = reading.split(" ")
            char_positions = [j for j, ch in enumerate(seg_text) if ch != " "]
            subs = []  # (cx, reading, ts, te)
            if len(syllables) == len(char_positions) and len(syllables) > 1:
                widths = [_text_width(ch, lfs, script=fk) for ch in seg_text]
                run_x = 0.0
                x_starts = []
                for wch in widths:
                    x_starts.append(run_x)
                    run_x += wch
                ns = len(syllables)
                for si, j in enumerate(char_positions):
                    cx = int(round(play_x - total_w / 2 + pw + x_starts[j] + widths[j] / 2))
                    sts = ts + (te - ts) * si / ns
                    ste = ts + (te - ts) * (si + 1) / ns
                    subs.append((cx, syllables[si], sts, ste))
            else:
                gw = _text_width(seg_text, lfs, script=fk)
                cx = int(round(play_x - total_w / 2 + pw + gw / 2))
                subs.append((cx, reading, ts, te))
            for cx, sub_reading, sts, ste in subs:
                if moving:
                    tag = "\\move(%d,%d,%d,%d,0,%d)" % (cx, y_from - dy, cx, y_to - dy, shift_ms)
                else:
                    tag = "\\pos(%d,%d)" % (cx, y_from - dy)
                esc = _escape_ass_text(sub_reading)
                if kind == "current":
                    lead = max(0, int(round((sts - seg_start) * 100)))
                    dur = max(1, int(round((ste - sts) * 100)))
                    body_txt = ("{\\kf%d} " % lead if lead > 1 else "") + "{\\kf%d}%s" % (dur, esc)
                    txt = "{%s\\fn%s\\fs%d\\alpha&H26&}%s" % (tag, fam, ruby_fs, body_txt)
                elif kind == "retained":
                    txt = "{%s\\fn%s\\fs%d\\1c&H00FFA95A\\alpha&H99&}%s" % (tag, fam, ruby_fs, esc)
                else:  # preview
                    txt = "{%s\\fn%s\\fs%d\\1c&H00FFFFFF\\alpha&H99&}%s" % (tag, fam, ruby_fs, esc)
                out.append((seg_start, seg_end, txt, True, 0))
        return out

    for i, line in enumerate(lines):
        start = float(line["start"])
        end = float(line["end"])
        body = _escape_ass_text(line["text"])
        fname = _font_spec(_line_font_key(line["text"], script_family))[0]
        if romanize == "only" and script_family == "zh":
            fname = "Yu Gothic"  # romanized display text in the previous sans
        # Preview segment: static in the bottom (next) slot during the
        # previous line (mode >= 2). Absolute \pos, no margins — wrapped
        # lines anchor-grow cleanly from the slot baseline.
        if mode >= 2 and i > 0:
            ps = float(lines[i - 1]["start"])
            if ps < start - 0.05:
                text = "{\\pos(%d,%d)\\fn%s\\fs%d\\1c&H00FFFFFF\\alpha&H99&}%s" % (
                    play_x, y_bottom, fname, line_fs[i], body)
                events.append((ps, start, text, True, 0))
                events.extend(_ruby_events(i, ps, start, y_bottom, y_bottom, False, "preview"))
        # Current segment: held through the gap until the next line
        # starts (capped +4s for word-timed lines, mirroring the
        # extension's display-window blanking); scrolls up from the
        # bottom slot over the first 350ms (mode >= 2, not first line).
        seg_end = float(lines[i + 1]["start"]) if i + 1 < n else end
        if line.get("words"):
            seg_end = min(seg_end, end + 4.0)
        seg_end = max(seg_end, end, start + 0.5)
        cur_text = _karaoke_current_text(line)
        if mode >= 2 and i > 0:
            move = "\\move(%d,%d,%d,%d,0,%d)" % (
                play_x, y_bottom, play_x, mid_y[i], shift_ms)
            cur_text = "{%s\\fn%s\\fs%d}%s" % (move, fname, line_fs[i], cur_text)
        else:
            cur_text = "{\\pos(%d,%d)\\fn%s\\fs%d}%s" % (play_x, mid_y[i], fname, line_fs[i], cur_text)
        events.append((start, seg_end, cur_text, True, 0))
        if mode >= 2 and i > 0:
            events.extend(_ruby_events(i, start, seg_end, y_bottom, mid_y[i], True, "current"))
        else:
            events.extend(_ruby_events(i, start, seg_end, mid_y[i], mid_y[i], False, "current"))
        # Retained segment: from the next line's start, scrolls from the
        # current slot to the top slot over 350ms, then sits faded until
        # the following line starts (mode >= 3).
        if mode >= 3 and i + 1 < n:
            rs = float(lines[i + 1]["start"])
            re_ = float(lines[i + 2]["start"]) if i + 2 < n else float(lines[i + 1]["end"])
            if re_ > rs + 0.05:
                move = "\\move(%d,%d,%d,%d,0,%d)" % (
                    play_x, mid_y[i], play_x, top_y[i], shift_ms)
                text = "{%s\\fn%s\\fs%d\\1c&H00FFA95A\\alpha&H99&}%s" % (move, fname, line_fs[i], body)
                events.append((rs, re_, text, True, 0))
                events.extend(_ruby_events(i, rs, re_, mid_y[i], top_y[i], True, "retained"))
    events.sort(key=lambda e: e[0])
    return events


def _words_to_karaoke_events(words):
    """Legacy helper: ASR words -> mode-1 karaoke ASS events."""
    return _lines_to_ass_events(_words_to_lines(words), 1)


_CC_LANG_PREFERENCE = ["en", "es", "zh-Hans", "zh-Hant", "zh", "ko", "ja", "pt", "de", "fr", "it", "nl", "ar", "ru"]

def _cc_to_lines(data):
    """YouTube json3 captions -> structured lines (one per caption event,
    per-segment word timings with absolute times)."""
    lines = []
    for ev in data.get("events", []) or []:
        segs = ev.get("segs") or []
        words = []
        ev_start = float(ev.get("tStartMs", 0)) / 1000.0
        for seg in segs:
            text = (seg.get("utf8") or "").strip()
            if not text:
                continue
            ws = ev_start + float(seg.get("tStartMs", 0) or 0) / 1000.0
            dur_ms = float(seg.get("dDurationMs", 0) or 0)
            words.append({
                "text": text, "start": ws,
                "end": ws + dur_ms / 1000.0 if dur_ms else ws + 0.3,
            })
        if not words:
            continue
        ev_dur = ev.get("dDurationMs")
        if ev_dur:
            end = ev_start + float(ev_dur) / 1000.0
        else:
            end = max(w["end"] for w in words)
        lines.append({
            "start": words[0]["start"],
            "end": max(end, words[-1]["end"]),
            "text": " ".join(w["text"] for w in words),
            "words": words,
        })
    return lines


def _cc_to_karaoke_events(data):
    """Legacy helper: json3 -> mode-1 karaoke ASS events."""
    return _lines_to_ass_events(_cc_to_lines(data), 1)


_VTT_TIMING_RE = re.compile(
    r"(\d+):(\d{2}):(\d{2})\.(\d{3})\s+-->\s+(\d+):(\d{2}):(\d{2})\.(\d{3})"
)


def _vtt_to_lines(text):
    return [
        {"start": s, "end": e, "text": t, "words": None}
        for s, e, t in _vtt_to_events(text)
    ]


def _vtt_to_events(text):
    """WebVTT cues -> plain ASS events (cue-level timing, no karaoke)."""
    events = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = _VTT_TIMING_RE.match(lines[i].strip())
        if not m:
            i += 1
            continue

        def _t(g):
            return int(g[0]) * 3600 + int(g[1]) * 60 + int(g[2]) + int(g[3]) / 1000.0

        start = _t(m.groups()[:4])
        end = _t(m.groups()[4:])
        i += 1
        buf = []
        while i < len(lines) and lines[i].strip():
            buf.append(lines[i].strip())
            i += 1
        clean = re.sub(r"<[^>]+>", "", " ".join(buf)).strip()
        if clean:
            events.append((start, max(end, start + 0.5), clean))
    return events


def _write_ass(events, path, fontsize=52, play_res_x=1280):
    header = (
        "[Script Info]\nTitle: SYTKTV\nScriptType: v4.00+\n"
        f"PlayResX: {int(play_res_x)}\nPlayResY: 720\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, "
        "SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, "
        "MarginV, Encoding\n"
        f"Style: Default,Arial,{int(fontsize)},&H00FFA95A,&H00FFFFFF,&H00000000,&H64000000,"
        "-1,0,0,0,100,100,0,0,1,3,1,2,20,20,80,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, "
        "MarginR, MarginV, Effect, Text\n"
    )
    lines = [header]
    for ev in events:
        start, end, text = ev[0], ev[1], ev[2]
        karaoke = len(ev) > 3 and ev[3]
        margin_v = int(ev[4]) if len(ev) > 4 else 0
        clean = text if karaoke else _escape_ass_text(text)
        lines.append(
            f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Default,,0,0,{margin_v},,{clean}\n"
        )
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(lines)


def _load_entry_lines(entry_dir, filename):
    try:
        with open(os.path.join(entry_dir, filename), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _pick_entry_subs(entry_dir, meta, source="auto"):
    """Subtitle file for playback per lyrics-source selection (shared by
    YouTube preprocess cache and Spotify capture cache). Auto order:
    word-synced LRCLIB (<=1s), Cohere ASR, manual CC, LRCLIB, auto CC,
    no-lyrics notice. Explicit lrc/cc/asr restrict to that family."""
    base = os.path.join(entry_dir, "subs.ass").replace("subs.ass", "")
    lrc = base + "subs_lrc.ass"
    legacy = os.path.join(entry_dir, "subs.ass")
    cc_man = base + "subs_cc.ass"
    cc_auto = base + "subs_asrcc.ass"
    asr = base + "subs_asr.ass"
    notice = base + "subs_none.ass"

    def _has(f):
        return bool(f) and os.path.exists(f) and os.path.getsize(f) > 0

    if source == "lrc":
        return lrc if _has(lrc) else (legacy if _has(legacy) else None)
    if source == "cc":
        return cc_man if _has(cc_man) else (cc_auto if _has(cc_auto) else None)
    if source == "asr":
        return asr if _has(asr) else None
    meta = meta or {}
    if (
        meta.get("lrclib_word_sync")
        and meta.get("lrclib_duration_diff") is not None
        and meta["lrclib_duration_diff"] <= 1.0
        and _has(lrc)
    ):
        return lrc
    for cand in (asr, cc_man, lrc, legacy, cc_auto, notice):
        if _has(cand):
            return cand
    return None


def _render_entry_play_subs(
    entry_dir, meta, source="auto", display_lines=1, romanize="off",
    scale=1.0, play_w=1280, script_family=None,
):
    """Generate subs_play.ass for an entry directory from structured lines;
    falls back to static subtitle files via _pick_entry_subs."""
    families = []
    if source == "lrc":
        families = [("lines_lrc.json", None)]
    elif source == "cc":
        families = [("lines_cc.json", "manual"), ("lines_cc.json", "auto")]
    elif source == "asr":
        families = [("lines_asr.json", None)]
    else:
        meta = meta or {}
        if (
            meta.get("lrclib_word_sync")
            and meta.get("lrclib_duration_diff") is not None
            and meta["lrclib_duration_diff"] <= 1.0
        ):
            families.append(("lines_lrc.json", None))
        for fam in (("lines_asr.json", None), ("lines_cc.json", "manual"),
                    ("lines_lrc.json", None), ("lines_cc.json", "auto")):
            if fam not in families:
                families.append(fam)
    for filename, subkey in families:
        data = _load_entry_lines(entry_dir, filename)
        if data is None:
            continue
        lines = data.get(subkey) if subkey else data
        if lines:
            out = os.path.join(entry_dir, "subs_play.ass")
            _write_ass(
                _lines_to_ass_events(
                    lines, display_lines, romanize, scale,
                    play_w=play_w, script_family=script_family,
                ),
                out,
                fontsize=max(10, int(round(52 * scale))),
                play_res_x=play_w,
            )
            return out
    return _pick_entry_subs(entry_dir, meta, source)
