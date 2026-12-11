"""Musixmatch lyrics provider (unofficial guest-token flow).

Port of the approach used by Spicetify Lyrics Plus forks: mint a guest
usertoken from the public token.get endpoint (app_id=web-desktop-app-v1.0),
call macro.subtitles.get, and on a 401 subcall refresh the token once and
retry. Guest tokens get rate-limited if hammered, so callers must fetch
once per played track and cache; failures fall back to LRCLIB upstream.
"""

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

from backend.services.lrclib import clean_artist, clean_track_title, parse_lrc

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Cookie": "x-mxm-token-guid=",
    "Accept": "application/json",
}
_TOKEN_URL = "https://apic-desktop.musixmatch.com/ws/1.1/token.get?app_id=web-desktop-app-v1.0"
_MACRO_URL = (
    "https://apic-desktop.musixmatch.com/ws/1.1/macro.subtitles.get?format=json"
    "&namespace=lyrics_richsynched&subtitle_format=mxm&app_id=web-desktop-app-v1.0&"
)
_DISABLE_AFTER_FAILURES = 3


class MusixmatchLyrics:
    def __init__(self):
        # Optional user-supplied token (e.g. MUSIXMATCH_USERTOKEN in .env);
        # otherwise a guest token is minted via token.get.
        self._token = os.getenv("MUSIXMATCH_USERTOKEN", "").strip() or None
        self._last_mint = 0.0
        self._consecutive_failures = 0
        self._disabled_until = 0.0

    def _fetch_json(self, url: str) -> Optional[dict]:
        req = urllib.request.Request(url, headers=_HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            return None

    def _mint_token(self, force: bool = False) -> Optional[str]:
        # Non-forced calls reuse the current token; forced calls (after a
        # 401) always remint — retrying with the same token would fail
        # identically. Mint storms are bounded by _record_failure().
        if self._token and not force:
            return self._token
        self._last_mint = time.monotonic()
        data = self._fetch_json(_TOKEN_URL)
        token = (((data or {}).get("message") or {}).get("body") or {}).get("user_token")
        if token:
            self._token = token
        return token

    def _macro(self, title: str, artist: str, duration: Optional[float], token: str, spotify_id: Optional[str] = None) -> Optional[dict]:
        params = {
            "q_artist": artist,
            "q_artists": artist,
            "q_track": title,
            "usertoken": token,
            "part": "track_lyrics_translation_status",
        }
        if spotify_id:
            params["track_spotify_id"] = spotify_id
        if duration:
            params["q_duration"] = int(round(duration))
            params["f_subtitle_length"] = int(duration)
        return self._fetch_json(_MACRO_URL + urllib.parse.urlencode(params))

    @staticmethod
    def _parse_macro(data: Optional[dict], expected_title: str = "") -> tuple[str, Optional[dict]]:
        """Return (status, lyrics) where status is ok/unauthorized/restricted/miss."""
        calls = (((data or {}).get("message") or {}).get("body") or {}).get("macro_calls") or {}
        matcher = ((calls.get("matcher.track.get") or {}).get("message") or {})
        code = (matcher.get("header") or {}).get("status_code")
        if code == 401:
            return "unauthorized", None
        if code != 200:
            return "miss", None
        track = ((matcher.get("body") or {}).get("track") or {})
        # Reject fuzzy mismatches (matcher can return a different song,
        # e.g. "Mars" -> "NOKIA"); wrong lyrics are worse than none.
        import re as _re

        def _tokens(s):
            return set(_re.findall(r"[a-z0-9]+", (s or "").lower()))

        query_tokens = _tokens(expected_title)
        matched_tokens = _tokens(track.get("track_name") or "")
        if query_tokens and matched_tokens and not (query_tokens & matched_tokens):
            return "miss", None
        lyrics_body = ((calls.get("track.lyrics.get") or {}).get("message") or {}).get("body") or {}
        if track.get("restricted") or (lyrics_body.get("lyrics") or {}).get("restricted"):
            return "restricted", None
        if track.get("instrumental"):
            return "ok", {"synced": True, "lines": [(0.0, "♪ Instrumental ♪")], "source": "musixmatch"}
        if track.get("has_subtitles"):
            sub_list = (((calls.get("track.subtitles.get") or {}).get("message") or {}).get("body") or {}).get("subtitle_list") or []
            if sub_list:
                body_text = sub_list[0]["subtitle"].get("subtitle_body") or ""
                lines = []
                try:
                    raw = json.loads(body_text)
                    lines = [(float(ln["time"]["total"]), ln.get("text") or "♪") for ln in raw]
                except Exception:
                    lines = parse_lrc(body_text)  # Some tracks return LRC text instead of JSON
                if lines:
                    return "ok", {"synced": True, "lines": lines, "source": "musixmatch"}
        if track.get("has_lyrics") or track.get("has_lyrics_crowd"):
            body_text = ((lyrics_body.get("lyrics") or {}).get("lyrics_body") or "").strip()
            if body_text:
                lines = [(None, ln.strip()) for ln in body_text.splitlines() if ln.strip()]
                return "ok", {"synced": False, "lines": lines, "source": "musixmatch"}
        return "miss", None

    def fetch(self, track) -> Optional[dict]:
        """Return {'synced', 'lines', 'source': 'musixmatch'} or None."""
        if time.monotonic() < self._disabled_until:
            return None
        token = self._token or self._mint_token()
        if not token:
            self._record_failure()
            return None

        attempts = []
        cleaned_title = clean_track_title(track.title or "")
        cleaned_artist = clean_artist((track.artist or "").split(",")[0])
        attempts.append((cleaned_title, cleaned_artist))
        if (track.title, track.artist) != (cleaned_title, cleaned_artist):
            attempts.append((track.title or "", track.artist or ""))
        if track.platform == "spotify":
            attempts = attempts[:1]  # Spotify metadata is already clean

        spotify_id = track.uri if getattr(track, "platform", None) == "spotify" and getattr(track, "uri", None) else None
        for title, artist in attempts:
            status, result = self._parse_macro(self._macro(title, artist, track.duration, token, spotify_id), title)
            if status == "unauthorized":
                token = self._mint_token(force=True)
                if not token:
                    break
                status, result = self._parse_macro(self._macro(title, artist, track.duration, token, spotify_id), title)
            if status == "ok" and result:
                self._consecutive_failures = 0
                return result
            if status == "restricted":
                break

        self._record_failure()
        return None

    def _record_failure(self):
        self._consecutive_failures += 1
        if self._consecutive_failures >= _DISABLE_AFTER_FAILURES:
            self._disabled_until = time.monotonic() + 300
            self._consecutive_failures = 0
