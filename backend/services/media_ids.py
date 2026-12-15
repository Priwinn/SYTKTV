"""Media identifier parsing helpers shared across backend and UI modules."""

from __future__ import annotations

import re
from typing import Optional

_VIDEO_ID_PATTERNS = [
    re.compile(r"[?&]v=([\w-]{6,})"),
    re.compile(r"youtu\.be/([\w-]{6,})"),
    re.compile(r"/(?:shorts|live|embed|v)/([\w-]{6,})"),
]


def youtube_video_id(url):
    """Extract a YouTube video id from common URL shapes, or None."""
    if not url:
        return None
    for pat in _VIDEO_ID_PATTERNS:
        m = pat.search(url)
        if m:
            return m.group(1)
    return None


def spotify_track_id(track_or_uri: str | None) -> Optional[str]:
    """Extract a Spotify track id from a URI or open.spotify.com URL."""
    text = str(track_or_uri or "").strip()
    if not text:
        return None
    m = re.search(r"spotify:track:([A-Za-z0-9]+)", text)
    if m:
        return m.group(1)
    m = re.search(r"open\.spotify\.com/(?:intl-[^/]+/)?track/([A-Za-z0-9]+)", text)
    if m:
        return m.group(1)
    m = re.search(r"/track/([A-Za-z0-9]+)", text)
    if m:
        return m.group(1)
    return None
