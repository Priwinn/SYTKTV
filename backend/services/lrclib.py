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


def bracket_contents(title: str) -> list[str]:
    segs = []
    for m in re.finditer(r"[\[【(（]([^\]】)）]+)[\]】)）]", title or ""):
        s = m.group(1).strip()
        if s:
            segs.append(s)
    return segs


_METADATA_SEGMENT_RES = [r"\boriginal\b", r"\bver\.?\b", r"\bteaser\b", r"\btrailer\b", r"\bpreview\b", r"\boficial\b", r"\bvideoclip\b"]


def _is_metadata_segment(s: str) -> bool:
    """Bracket segments that are metadata ([official], [original ver.],
    [HD]) are not titles — extracting them as a core-title candidate
    produces garbage broad searches whose results can false-match."""
    low = (s or "").lower()
    if any(re.search(pat, low, flags=re.I) for pat in _METADATA_SEGMENT_RES):
        return True
    return any(re.search(pat, low, flags=re.I) for pat in _AGGRESSIVE_RES)


def title_candidates(title: str) -> list[str]:
    """Cleaned title, bracket-core (title-like segments only), head segment
    before the first bracket, no-brackets variant, then raw (deduped)."""
    cleaned = clean_track_title(title or "")
    out: list[str] = []

    def push(s: str):
        s = (s or "").strip()
        if s and s not in out:
            out.append(s)

    push(cleaned)
    core = " ".join(seg for seg in bracket_contents(cleaned) if len(seg) >= 2 and not _is_metadata_segment(seg))
    push(core)
    push(re.split(r"[\[【(（]", cleaned)[0])
    push(re.sub(r"\s+", " ", re.sub(r"[\[【(（][^\]】)）]*[\]】)）]", " ", cleaned)).strip())
    push((title or "").strip())
    return out[:4]


def artist_candidates(title: str, artist: str) -> list[str]:
    """Cleaned artist, then the title prefix (often the real artist when the
    channel is a label, e.g. '光良 Michael Wong【童话】...' on ROCK RECORDS)."""
    out: list[str] = []

    def push(s: str):
        s = (s or "").strip()
        if s and s not in out:
            out.append(s)

    push(clean_artist((artist or "").split(",")[0]))
    t = clean_track_title(title or "")
    prefix = re.split(r"[\[【(（]", t)[0]
    prefix = re.split(r"\s+-\s+", prefix)[0].strip()
    if prefix and prefix != t:
        push(prefix)
    return out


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


_AGGRESSIVE_RES = [
    r"\bofficial\s+(music\s+)?video\b", r"\bofficial\s+audio\b", r"\bofficial\b",
    r"\bmusic\s+video\b", r"\blyric\s+video\b", r"\bvisualizer\b", r"\blyrics?\b",
    r"\baudio\b", r"\bvideo\b", r"\blive\b", r"\bhd\b", r"\b4k\b", r"\b8k\b",
    r"\bperformance\b", r"\bacoustic\b", r"\bremix\b", r"\bremaster(ed)?\b",
    r"\bextended\b", r"\bexplicit\b", r"\bclean\b", r"\bradio\s+edit\b",
    r"\balbum\s+version\b", r"\bsingle\b", r"\bmv\b",
    r"\boficial\b", r"\bvideoclip\b", r"\ben\s+vivo\b", r"\bletra\b",
]


def aggressive_clean_title(title: str) -> str:
    """KM-style aggressive cleanup: strip metadata keywords anywhere in the
    title, then punctuation -> spaces."""
    t = title or ""
    for pat in _AGGRESSIVE_RES:
        t = re.sub(pat, " ", t, flags=re.I)
    t = re.sub(r"[()[\]{}<>\"'`~!@#$%^&*+=|\\/:;,._\-（）【】［］｛｝「」『』、。・：；？！]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


_NON_ENGLISH_RE = re.compile(
    r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\u0e00-\u0e7f\u0600-\u06ff\u0400-\u04ff\u0900-\u097f\u0980-\u09ff\u0a00-\u0a7f]"
)


def has_non_english(s: str) -> bool:
    return bool(_NON_ENGLISH_RE.search(s or ""))


def native_only_title(title: str) -> str:
    """KM-style native-language variant: when the title contains non-Latin
    script, drop Latin letters (keep bracket contents — they often hold the
    song title — dropping only the bracket characters)."""
    if not has_non_english(title):
        return ""
    t = re.sub(r"[a-zA-Z]", "", title or "")
    t = re.sub(r"[\[【(（]", " ", t)
    t = re.sub(r"[\]】)）]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def lrclib_pairs(title: str, artist: str) -> list[tuple[str, str]]:
    """LRCLIB pair shortlist (<=7), search-only (KM-style; /get exact-match
    almost never hits YouTube titles): cleaned pair, bracket-core variants,
    no-artist fallbacks, native-only and aggressive-clean variants. Kept
    short + spaced out because LRCLIB rate-limits bursts (429)."""
    titles = title_candidates(title)
    artists = artist_candidates(title, artist)
    a0 = artists[0] if artists else ""
    pairs: list[tuple[str, str]] = []

    def add(t: str, a: str):
        if t and (t, a) not in pairs:
            pairs.append((t, a))

    add(titles[0], a0)
    if len(titles) > 1:
        add(titles[1], a0)
        add(titles[1], "")
    add(titles[0], "")
    native = native_only_title(title)
    if native:
        add(native, a0)
    aggressive = aggressive_clean_title(title)
    if aggressive and aggressive != titles[0]:
        add(aggressive, a0)
    if native:
        add(native, "")
    return pairs[:7]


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
                        time.sleep(min(15.0, max(1.0, rl.retry_after * 1.3)))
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
                ranked.append((res, diff, titles_mismatch(title, r.get("trackName") or "")))
            accepts = [x for x in ranked if x[0]["synced"] and not x[2] and (x[1] is None or x[1] <= 10)]
            if accepts:
                accepts.sort(key=lambda x: x[1] if x[1] is not None else 10**9)
                return accepts[0][0]
            for res, diff, miss in ranked:
                # Fallback rank: synced > title match > closest duration
                # (duration alone lets wrong short clips beat the correct
                # full song on trailers/edits).
                key = (0 if res["synced"] else 1, 1 if miss else 0, diff if diff is not None else 9999)
                if best is None or key < best[0]:
                    best = (key, res)
        if not best:
            return None
        # Fallback whose title never matched any query is probably the
        # wrong song — flag it so callers can prefer the video's own ASR.
        if best[0][1] == 1:
            return {**best[1], "lowConfidence": True}
        return best[1]
