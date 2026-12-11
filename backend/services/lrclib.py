"""LRCLIB lyrics provider (fallback) plus shared track-title cleanup."""

import json
import re
import urllib.parse
import urllib.request
from typing import Optional

USER_AGENT = "SYTKTV/1.0 (+https://github.com/Priwinn/SYTKTV)"
_LRC_TIME = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]\s*(.*)")


def clean_track_title(title: str) -> str:
    """Strip common YouTube clutter from a track title for provider matching."""
    t = title or ""
    # Drop trailing "(Official ...)", "[MV]", "(feat. ...)" style segments
    t = re.sub(r"\s*[\(\[][^()\[\]]*(official|music video|mv|lyrics?|audio|visualizer|feat|ft\.?|with)[^()\[\]]*[\)\]]\s*$", "", t, flags=re.I)
    # Drop " - Official ..." suffixes and "- <date>" style extras
    t = re.sub(r"\s*-\s+official.*$", "", t, flags=re.I)
    t = re.sub(r"\s*-\s+(feat|with|prod)\..*$", "", t, flags=re.I)
    return t.strip() or title


def clean_artist(artist: str) -> str:
    """Strip common YouTube channel-name clutter from an artist string."""
    a = artist or ""
    a = re.sub(r"\s*-\s*topic\s*$", "", a, flags=re.I)
    a = re.sub(r"\s+(official|vevo)\s*$", "", a, flags=re.I)
    a = re.sub(r"\s*(official\s*)?(music|video)\s*$", "", a, flags=re.I)
    return a.strip() or artist


def parse_lrc(text: str) -> list[tuple[float, str]]:
    """Parse synced LRC text into (seconds, line) pairs."""
    lines = []
    for raw in (text or "").splitlines():
        m = _LRC_TIME.match(raw.strip())
        if m:
            lines.append((int(m.group(1)) * 60 + float(m.group(2)), m.group(3).strip()))
    return lines


class LRCLibLyrics:
    """Fetch synced/plain lyrics from LRCLIB (no auth required)."""

    def __init__(self):
        self._disabled_for = 0.0

    def _fetch_json(self, url: str):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))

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
        title = clean_track_title(track.title or "")
        artist = clean_artist((track.artist or "").split(",")[0])
        duration = int(round(track.duration)) if track.duration else None
        base = "https://lrclib.net/api"
        try:
            params = {"track_name": title, "artist_name": artist}
            if duration:
                params["duration"] = duration
            try:
                result = self._to_lyrics(self._fetch_json(f"{base}/get?{urllib.parse.urlencode(params)}"))
                if result:
                    return result
            except Exception:
                pass
            # Fallback: search, prefer synced + closest duration
            results = self._fetch_json(f"{base}/search?{urllib.parse.urlencode(params)}")
            if isinstance(results, list) and results:
                def score(r):
                    has_synced = bool((r.get("syncedLyrics") or "").strip())
                    dur_diff = abs((r.get("duration") or 0) - duration) if duration else 0
                    return (0 if has_synced else 1, dur_diff)

                for candidate in sorted(results, key=score):
                    result = self._to_lyrics(candidate)
                    if result:
                        return result
        except Exception:
            return None
        return None
