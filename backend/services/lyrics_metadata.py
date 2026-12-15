"""Track title/artist cleanup, matching heuristics and caption selection."""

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
