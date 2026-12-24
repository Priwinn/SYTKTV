"""Track title/artist cleanup, matching heuristics and caption selection."""

import os
import re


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
        if ch.isalnum()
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


_LATIN_STOPWORDS = {
    "en": frozenset({
        "the", "and", "you", "to", "in", "it", "is", "of", "my", "me", "that",
        "for", "with", "your", "this", "on", "be", "we", "are", "not", "all",
        "so", "just", "know", "like", "love", "what", "when", "can", "will",
        "i'm", "you're", "don't", "it's", "we're", "can't", "won't", "i'll",
    }),
    "es": frozenset({
        "el", "la", "los", "las", "de", "que", "en", "y", "a", "un", "una",
        "por", "con", "no", "es", "me", "te", "se", "mi", "tu", "su", "para",
        "como", "pero", "más", "mas", "yo", "eso", "esta", "está", "todo",
        "si", "ya", "sin", "cuando", "donde", "soy", "eres", "quiero",
    }),
    "fr": frozenset({
        "le", "la", "les", "de", "des", "du", "un", "une", "et", "est", "je",
        "tu", "il", "elle", "nous", "vous", "ils", "que", "qui", "dans", "en",
        "pas", "ne", "pour", "sur", "avec", "mon", "ton", "son", "ma", "ta",
        "ce", "cette", "mais", "tout", "comme", "moi", "toi", "suis",
    }),
    "pt": frozenset({
        "o", "a", "os", "as", "de", "do", "da", "dos", "das", "em", "no", "na",
        "e", "que", "um", "uma", "para", "com", "não", "nao", "eu", "você",
        "voce", "meu", "minha", "seu", "sua", "por", "como", "mas", "mais",
        "se", "te", "me", "tudo", "bem", "aqui", "quando", "sou",
    }),
    "de": frozenset({
        "der", "die", "das", "und", "ich", "du", "er", "sie", "wir", "ihr",
        "ist", "sind", "nicht", "ein", "eine", "in", "zu", "mit", "auf", "für",
        "von", "mir", "mich", "dir", "dich", "mein", "dein", "wie", "wenn",
        "aber", "noch", "nur", "so", "alles", "kann", "will",
    }),
    "it": frozenset({
        "il", "lo", "la", "i", "gli", "le", "di", "che", "e", "un", "una",
        "in", "per", "con", "non", "è", "sono", "mi", "ti", "si", "mio", "mia",
        "tuo", "tua", "come", "ma", "più", "piu", "se", "tutto", "quando",
        "sei", "noi", "voi", "ora", "qui",
    }),
}

_LATIN_DIACRITICS = {
    "es": set("ñ¿¡áéíóúü"),
    "fr": set("çêèéàâîôùûëïüœ"),
    "pt": set("ãõçáéíóúâêôà"),
    "de": set("ßäöü"),
    "it": set("àèéìòóù"),
}


def _detect_latin_language(text):
    """Detect dominant Latin-script language via stopwords + diacritics.

    Returns (lang_or_None, top_hits, total_latin_words, density).
    High density + hits distinguishes genuine English/Spanish/etc. lyrics
    from romanized Korean/Japanese/Chinese text.
    """
    raw = (text or "").lower()
    words = [
        w.strip(".,!?;:\"()[]{}<>-–—")
        for w in raw.split()
    ]
    latin_words = [
        w for w in words
        if len(w) >= 1 and any("a" <= c <= "z" or "\u00c0" <= c <= "\u024f" for c in w)
    ]
    total = len(latin_words)
    if total < 4:
        return None, 0, total, 0.0

    scores = {}
    for lang, sw in _LATIN_STOPWORDS.items():
        hits = sum(1 for w in latin_words if w in sw)
        diac_chars = _LATIN_DIACRITICS.get(lang)
        if diac_chars:
            diac_hits = sum(1 for ch in raw if ch in diac_chars)
            if hits >= 2:
                hits += min(4, diac_hits // 2)
        scores[lang] = hits

    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    top_lang, top_hits = ranked[0]
    second_hits = ranked[1][1] if len(ranked) > 1 else 0
    density = top_hits / float(max(1, total))
    if top_hits >= 4 and top_hits >= max(second_hits * 1.5, second_hits + 2) and density >= 0.12:
        return top_lang, top_hits, total, density
    return None, top_hits, total, density


_EN_DISTINCT_WORDS = frozenset({
    "the", "and", "you", "your", "this", "that", "with", "for", "what", "when",
    "just", "know", "like", "love", "are", "not", "they", "have", "from",
    "i'm", "you're", "don't", "it's", "we're", "can't", "won't", "i'll",
})


def _detect_lrc_languages(lrc_text):
    """Detect (primary_prefs, has_english, script_family) directly from LRC text."""
    text = lrc_text or ""
    kana = hangul = han = latin = 0
    for ch in text:
        o = ord(ch)
        if 0x3040 <= o <= 0x30FF or 0xFF66 <= o <= 0xFF9D:
            kana += 1
        elif 0xAC00 <= o <= 0xD7A3:
            hangul += 1
        elif 0x3400 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF:
            han += 1
        elif ("A" <= ch <= "Z") or ("a" <= ch <= "z") or (0x00C0 <= o <= 0x024F):
            latin += 1
    total_alpha = max(1, kana + hangul + han + latin)

    clean_words = [
        w.strip(".,!?;:\"()[]{}'")
        for w in text.lower().split()
    ]
    en_distinct_hits = sum(1 for w in clean_words if w in _EN_DISTINCT_WORDS)
    ascii_words = sum(1 for w in re.findall(r"[A-Za-z]{2,}", text))
    has_en_nonlatin = ascii_words >= 3 or en_distinct_hits >= 2
    has_en_latin = en_distinct_hits >= 3

    if kana >= 3 and (kana >= hangul or kana / total_alpha >= 0.05):
        return (["ja", "en"] if has_en_nonlatin else ["ja"]), has_en_nonlatin, "ja"
    if hangul >= 5 and (hangul / total_alpha >= 0.08 or hangul >= 15):
        return (["ko", "en"] if has_en_nonlatin else ["ko"]), has_en_nonlatin, "ko"
    if han >= 5 and (han / total_alpha >= 0.08 or han >= 15):
        zh_prefs = _detect_song_language(text)
        if not zh_prefs or _track_base(zh_prefs[0]) != "zh":
            zh_prefs = ["zh"]
        if has_en_nonlatin and "en" not in zh_prefs:
            zh_prefs = list(zh_prefs) + ["en"]
        return zh_prefs, has_en_nonlatin, "zh"

    non_latin = _detect_song_language(text)
    if non_latin:
        base = _track_base(non_latin[0])
        if base not in ("ja", "ko", "zh"):
            prefs = list(non_latin)
            if has_en_nonlatin and "en" not in prefs:
                prefs.append("en")
            return prefs, has_en_nonlatin, base

    lat_lang, _hits, _tot, _dens = _detect_latin_language(text)
    if lat_lang:
        prefs = [lat_lang]
        if lat_lang != "en" and has_en_latin:
            prefs.append("en")
        return prefs, (lat_lang == "en" or has_en_latin), None
    return [], has_en_nonlatin, None


def _reconcile_lrc_song_prefs(lrc_text, song_prefs, llm_lang=None):
    """Reconcile LRC-detected language(s) with LLM/title metadata + safeguards.

    Returns ``(resolved_prefs, lrc_usable)``:
    - If LRC has clear native non-Latin lyrics (e.g. Hangul/Kana/Han) while
      LLM/title guessed English/empty (common on K-pop with English titles),
      LRC overrides to the true sung language.
    - If LLM/title says non-Latin (e.g. ko/ja/zh) and LRC is 100% Latin with
      low stopword density (romanized CJK or bad match), keep LLM language and
      mark ``lrc_usable=False`` so romanized text isn't fed to Gemini.
    - If LLM/title says non-Latin but LRC is high-confidence natural English/
      Spanish/etc. (e.g. all-English single by a K-pop group), trust LRC.
    """
    prefs = list(song_prefs or [])
    cur_base = _track_base(llm_lang or (prefs[0] if prefs else ""))
    if not (lrc_text or "").strip():
        return prefs, False

    lrc_prefs, _has_en, lrc_script = _detect_lrc_languages(lrc_text)
    lrc_base = _track_base(lrc_prefs[0]) if lrc_prefs else ""

    if lrc_script:
        # LRC has clear non-Latin script (ko/ja/zh/ru/th/...).
        if not cur_base or cur_base == "en":
            return lrc_prefs, True
        if cur_base == lrc_base:
            return lrc_prefs, True
        # Conflicting non-Latin scripts (e.g. LLM=ja vs LRC=zh): distrust LRC.
        if cur_base in ("ko", "ja", "zh") and lrc_base in ("ko", "ja", "zh"):
            return prefs, False
        return lrc_prefs, True

    # LRC is Latin-script (lrc_script is None).
    lat_lang, lat_hits, _tot, lat_dens = _detect_latin_language(lrc_text)
    if cur_base and cur_base not in ("en", "es", "fr", "pt", "de", "it", ""):
        # Metadata expected non-Latin (e.g. ko/ja/zh), but LRC is all-Latin.
        if lat_lang and lat_hits >= 6 and lat_dens >= 0.15:
            # High-confidence genuine Latin lyrics (e.g. English single by K-pop group).
            return lrc_prefs or [lat_lang], True
        # Likely romanized lyrics or wrong translation -> keep metadata lang & reject LRC.
        return prefs, False

    if lat_lang:
        return lrc_prefs or [lat_lang], True
    return prefs, True


def _track_family(code):
    c = (code or "").lower()
    if c in ("zh-hant", "zh-tw", "zh-hk", "zh-mo"):
        return "trad"
    if c in ("zh-hans", "zh-cn", "zh-sg"):
        return "simp"
    return ""


def _system_language():
    """Two-letter UI language of this machine ("" when unknown), the
    counterpart of navigator.language in the extension."""
    try:
        if os.name == "nt":
            # locale.getlocale() reports names like "English_United States".
            import ctypes

            buf = ctypes.create_unicode_buffer(85)
            ctypes.windll.kernel32.GetUserDefaultLocaleName(buf, len(buf))
            name = buf.value
        else:
            import locale

            name = locale.getlocale()[0] or ""
        code = re.split(r"[-_.]", name)[0].lower()
        return code if len(code) in (2, 3) else ""
    except Exception:
        return ""


def _pick_caption_track(tracks, song_prefs, mode):
    """Port of extension pickCaptionTrack. tracks: [{languageCode, kind}]
    kind is "asr" for auto captions, else manual. mode: manual|any|asr."""
    if not tracks:
        return None
    prefs = list(song_prefs or [])
    loc = _system_language()
    if loc and not any(_track_base(p) == loc for p in prefs):
        prefs.append(loc)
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
