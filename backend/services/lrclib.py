"""LRCLIB lyrics provider (fallback) plus shared track-title cleanup."""

import json
import re
import time
import urllib.parse
import urllib.request
from typing import Optional

USER_AGENT = "SYTKTV/1.0 (+https://github.com/Priwinn/SYTKTV)"
_LRC_TIME = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]\s*(.*)")


def clean_track_title(title: str) -> str:
    """Strip common YouTube clutter from a track title for provider matching."""
    t = title or ""
    # Leading quality/official tags, incl. fullwidth brackets (【HD】, （高清）)
    t = re.sub(r"^\s*[\[【(（][^\]】)）]*(hd|4k|高清|官方|字幕)[^\]】)）]*[\]】)）]\s*", "", t, flags=re.I)
    # Drop trailing "(Official ...)", "[MV]", "（官方MV）" style segments
    t = re.sub(r"\s*[\(\[（【][^()\[\]（）【】]*(official|oficial|music video|videoclip|mv|lyrics?|letra|audio|visualizer|feat|ft\.?|with|en vivo|官方|高清|字幕|歌词|歌詞|完整版|音樂|音乐|視頻|视频)[^()\[\]（）【】]*[\)\]）】]\s*$", "", t, flags=re.I)
    # Drop " - Official ..." / " - 官方..." suffixes and "- <date>" style extras
    t = re.sub(r"\s*-\s+(official|官方).*$", "", t, flags=re.I)
    t = re.sub(r"\s*-\s+(feat|with|prod)\..*$", "", t, flags=re.I)
    t = re.sub(r"\s*(official\s*(mv|music video)?|官方\s*(mv|音樂|音乐|視頻|视频)?|videoclip\s+oficial|oficial)\s*$", "", t, flags=re.I)
    return t.strip() or title


def clean_artist(artist: str) -> str:
    """Strip common YouTube channel-name clutter from an artist string."""
    a = artist or ""
    a = re.sub(r"\s*-\s*topic\s*$", "", a, flags=re.I)
    a = re.sub(r"\s+(official|vevo)\s*$", "", a, flags=re.I)
    a = re.sub(r"\s*(official\s*)?(music|video)\s*$", "", a, flags=re.I)
    a = re.sub(r"\s*官方\s*$", "", a)
    return a.strip() or artist


def norm_title(s: str) -> str:
    """Unicode-aware title normalizer for match validation: NFKC-fold, drop
    everything except letters/digits (all scripts). Spaceless titles
    (Chinese/Japanese/Korean) become one comparable string."""
    import unicodedata

    return "".join(ch for ch in unicodedata.normalize("NFKC", s or "").lower() if ch.isalnum())


# Query candidates: LLM-parsed pair first when available (see
# candidate_pairs/lrclib_pairs); heuristic fallback is just the cleaned
# title (+ raw) with the channel artist. No rule-based word filtering —
# messy titles are the LLM's job.
def parse_artist_title(title: str) -> Optional[tuple[str, str]]:
    """Fast parse: split "Artist - Title" (and variants) on the first
    strong separator. Returns (artist, title) or None. Used only to
    generate an extra candidate pair — downstream validation decides."""
    t = (title or "").strip()
    if not t:
        return None
    for sep in (r"\s+-\s+", r"\s+–\s+", r"\s+—\s+", r"\s+·\s+", r"\s*\|\s*", r"\s+:\s+"):
        parts = re.split(sep, t)
        if len(parts) >= 2:
            left = parts[0].strip()
            right = " - ".join(parts[1:]).strip()
            if len(left) >= 2 and len(right) >= 2 and left != t and right != t:
                return left, right
    return None


def title_candidates(title: str) -> list[str]:
    cleaned = clean_track_title(title or "")
    out = [cleaned] if cleaned else []
    parsed = parse_artist_title(cleaned)
    if parsed and parsed[1] not in out:
        out.append(parsed[1])
    raw = (title or "").strip()
    if raw and raw not in out:
        out.append(raw)
    return out


def artist_candidates(title: str, artist: str) -> list[str]:
    out: list[str] = []
    a = clean_artist((artist or "").split(",")[0])
    if a:
        out.append(a)
    parsed = parse_artist_title(clean_track_title(title or ""))
    if parsed and parsed[0] not in out:
        out.append(parsed[0])
    return out or [""]



def candidate_pairs(title: str, artist: str, include_empty_artist: bool = False) -> list[tuple[str, str]]:
    """(title, artist) pairs to try, best-first by diagonal priority."""
    titles = title_candidates(title)
    artists = artist_candidates(title, artist)
    if include_empty_artist:
        artists.append("")
    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for total in range(len(titles) + len(artists) + 1):
        for ti, t in enumerate(titles):
            ai = total - ti
            if 0 <= ai < len(artists):
                pair = (t, artists[ai])
                if pair not in seen:
                    seen.add(pair)
                    pairs.append(pair)
    return pairs


def lrclib_pairs(title: str, artist: str) -> list[tuple[str, str]]:
    """LRCLIB pair shortlist (<=3), search-only: cleaned title with/without
    artist, then raw title. Spaced out because LRCLIB rate-limits bursts."""
    titles = title_candidates(title)
    artists = artist_candidates(title, artist)
    a0 = artists[0] if artists else ""
    pairs: list[tuple[str, str]] = []

    def add(t: str, a: str):
        if t and (t, a) not in pairs:
            pairs.append((t, a))

    parsed = parse_artist_title(clean_track_title(title))
    if parsed:
        add(parsed[1], parsed[0])
    add(titles[0], a0)
    if len(titles) > 1:
        add(titles[1], a0)
    add(titles[0], "")
    return pairs[:4]


def detect_song_language(text: str) -> list[str]:
    """Script-based song-language candidates from a title (mirrors JS)."""
    s = text or ""
    if re.search(r"[\u3040-\u30ff\uff66-\uff9d]", s):
        return ["ja"]
    if re.search(r"[\uac00-\ud7a3]", s):
        return ["ko"]
    if re.search(r"[\u3400-\u9fff\uf900-\ufaff]", s):
        # Simplified/traditional refinement happens JS-side; bare zh here.
        return ["zh"]
    if re.search(r"[\u1ea0-\u1ef9\u0102\u0103\u0110\u0111\u01a0\u01a1\u01af\u01b0\u00e2\u00ea\u00f4]", s):
        return ["vi"]
    if re.search(r"[\u0400-\u04ff]", s):
        return ["ru", "uk", "bg", "sr"]
    if re.search(r"[\u0370-\u03ff]", s):
        return ["el"]
    if re.search(r"[\u0e00-\u0e7f]", s):
        return ["th"]
    if re.search(r"[\u0590-\u05ff]", s):
        return ["he"]
    if re.search(r"[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff]", s):
        return ["ar", "fa", "ur"]
    if re.search(r"[\u0900-\u097f]", s):
        return ["hi"]
    return []


def lyrics_script(lines) -> str | None:
    """Dominant script of lyric text: "ja" | "ko" | "zh" | None."""
    kana = hangul = han = 0
    sample = "".join((ln[1] or "") for ln in (lines or [])[:30])
    for ch in sample:
        c = ord(ch)
        if 0x3040 <= c <= 0x30FF or 0xFF66 <= c <= 0xFF9D:
            kana += 1
        elif 0xAC00 <= c <= 0xD7A3:
            hangul += 1
        elif 0x3400 <= c <= 0x9FFF or 0xF900 <= c <= 0xFAFF:
            han += 1
    # Require >=3 chars of evidence: tiny samples (a lone kanji line)
    # shouldn't flip the verdict.
    if kana >= 3 and kana >= hangul:
        return "ja"
    if hangul >= 3:
        return "ko"
    if han >= 3:
        return "zh"
    return None


def lang_mismatch(detected_base: str, lines) -> bool:
    if detected_base not in ("ko", "ja", "zh"):
        return False
    sc = lyrics_script(lines)
    return sc is not None and sc != detected_base


def title_match_score(expected: str, actual: str) -> float:
    """Graded similarity of a candidate track name to the ORIGINAL video
    title (1 = containment either way, else char-set overlap ratio).
    Used to tiebreak between acceptable candidates after the LLM pair
    has done the querying."""
    q = norm_title(expected)
    m = norm_title(actual)
    if not q or not m:
        return 0.0
    if q in m or m in q:
        return 1.0
    qs, ms = set(q), set(m)
    return len(qs & ms) / max(len(qs), len(ms))


def titles_mismatch(expected: str, actual: str) -> bool:
    q = norm_title(expected)
    m = norm_title(actual)
    if not q or not m:
        return False
    if q in m or m in q:
        return False
    # Short titles: character overlap is meaningless (a 2-3 char norm
    # "matches" almost anything sharing a letter) — require containment.
    if min(len(q), len(m)) <= 3:
        return True
    qs, ms = set(q), set(m)
    return len(qs & ms) / max(len(qs), len(ms)) < 0.5


def parse_lrc(text: str) -> list[tuple[float, str]]:
    """Parse synced LRC text into (seconds, line) pairs."""
    lines = []
    for raw in (text or "").splitlines():
        m = _LRC_TIME.match(raw.strip())
        if m:
            lines.append((int(m.group(1)) * 60 + float(m.group(2)), m.group(3).strip()))
    return lines


class _RateLimited(Exception):
    """LRCLIB 429 with its Retry-After hint (seconds)."""

    def __init__(self, retry_after: float):
        super().__init__(f"LRCLIB rate limited, retry after {retry_after}s")
        self.retry_after = retry_after


class LRCLibLyrics:
    """Fetch synced/plain lyrics from LRCLIB (no auth required)."""

    def __init__(self):
        self._disabled_for = 0.0

    def _fetch_json(self, url: str):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429:
                try:
                    retry_after = float(e.headers.get("Retry-After")) if e.headers else 1.0
                except (TypeError, ValueError):
                    retry_after = 1.0
                raise _RateLimited(retry_after) from e
            raise

    @staticmethod
    def _to_lyrics(data: dict) -> Optional[dict]:
        if not data or data.get("instrumental"):
            if data and data.get("instrumental"):
                return {"synced": True, "lines": [(0.0, "♪ Instrumental ♪")], "source": "lrclib"}
            return None
        synced = parse_lrc(data.get("syncedLyrics") or "")
        if synced:
            return {"synced": True, "lines": synced, "source": "lrclib"}
        plain = (data.get("plainLyrics") or "").strip()
        if plain:
            return {"synced": False, "lines": [(None, ln.strip()) for ln in plain.splitlines() if ln.strip()], "source": "lrclib"}
        return None

    def fetch(self, track) -> Optional[dict]:
        """Return {'synced': bool, 'lines': [(sec|None, text)], 'source': 'lrclib'} or None."""
        duration = int(round(track.duration)) if track.duration else None
        base = "https://lrclib.net/api"
        # Search-only (KM-style), trying (title, artist) candidate pairs in
        # priority order, spaced 0.35s apart (LRCLIB guidance: sequential
        # requests with 200-500ms gaps). Acceptance is duration-first: a
        # synced result whose duration is within 10s of the track (and
        # whose title matches) is accepted immediately; otherwise the best
        # candidate seen so far (synced > title match > closest duration)
        # is kept as a fallback while remaining pairs are tried. On 429,
        # honor Retry-After (+30% jitter, capped) and retry the pair once.
        best = None  # (key, result)
        _det = detect_song_language((track.title or "") + " " + (track.artist or ""))
        song_base = _det[0].split("-")[0] if _det else ""
        for pi, (title, artist) in enumerate(lrclib_pairs(track.title or "", track.artist or "")):
            if pi > 0:
                time.sleep(0.35)
            params = {"track_name": title, "artist_name": artist}
            if duration:
                params["duration"] = duration
            results = None
            for attempt in range(2):
                try:
                    results = self._fetch_json(f"{base}/search?{urllib.parse.urlencode(params)}")
                    break
                except _RateLimited as rl:
                    if attempt == 0:
                        time.sleep(min(6.0, max(1.0, rl.retry_after * 1.3)))
                        continue
                    results = None
                except Exception:
                    results = None
                    break
            if not isinstance(results, list) or not results:
                continue
            ranked = []
            for r in results:
                res = self._to_lyrics(r)
                if not res:
                    continue
                diff = abs((r.get("duration") or 0) - duration) if (duration and r.get("duration")) else None
                # Wrong-language versions (e.g. Japanese release of a Korean
                # song) count as mismatches even when title/duration fit.
                # Validate against the ORIGINAL title, not the query variant.
                miss = titles_mismatch(track.title or "", r.get("trackName") or "") or lang_mismatch(song_base, res["lines"])
                score = title_match_score(track.title or "", r.get("trackName") or "")
                ranked.append((res, diff, miss, score))
            accepts = [x for x in ranked if x[0]["synced"] and not x[2] and (x[1] is None or x[1] <= 10)]
            if accepts:
                # Tiebreak on original-title similarity first, then duration.
                accepts.sort(key=lambda x: (-x[3], x[1] if x[1] is not None else 10**9))
                return accepts[0][0]
            for res, diff, miss, score in ranked:
                # Fallback rank: synced > title match > original-title
                # score > closest duration (duration alone lets wrong
                # short clips beat the correct full song on trailers).
                key = (0 if res["synced"] else 1, 1 if miss else 0, -score, diff if diff is not None else 9999)
                if best is None or key < best[0]:
                    best = (key, res)
        if not best:
            return None
        # Fallback whose title never matched any query is probably the
        # wrong song — flag it so callers can prefer the video's own ASR.
        if best[0][1] == 1:
            return {**best[1], "lowConfidence": True}
        return best[1]
