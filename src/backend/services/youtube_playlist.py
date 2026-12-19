"""YouTube playlist provider."""

import re
from typing import Optional

from models import Track


class YouTubePlaylist:
    """Handles YouTube playlist extraction."""

    def __init__(self, playlist_url: str):
        self.playlist_url = playlist_url
        self.videos: list[Track] = []

    def extract_playlist_id(self) -> Optional[str]:
        """Extract playlist ID from URL."""
        patterns = [
            r"list=([a-zA-Z0-9_-]+)",
            r"playlist\?list=([a-zA-Z0-9_-]+)",
        ]
        for pattern in patterns:
            match = re.search(pattern, self.playlist_url)
            if match:
                return match.group(1)
        return None

    def fetch_videos(self, quiet: bool = False, known_durations: Optional[dict] = None) -> list[Track]:
        """Fetch videos from the playlist using yt-dlp.

        Uses extract_flat so a refresh only reads playlist entries, never
        per-video pages. Durations missing from flat entries are reused
        from ``known_durations`` (url -> seconds) when available; the
        player resolves any remaining missing duration lazily at play
        time for the single track being played.
        """
        try:
            import yt_dlp

            playlist_id = self.extract_playlist_id()
            if not playlist_id:
                if not quiet:
                    print("Error: Could not extract playlist ID from URL")
                return []

            ydl_opts = {
                "quiet": True,
                "no_warnings": True,
                "skip_download": True,
                "extract_flat": True,
            }

            videos: list[Track] = []
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                result = ydl.extract_info(self.playlist_url, download=False)

                if result and "entries" in result:
                    for entry in result["entries"]:
                        if entry:
                            video_id = entry.get("id") or ""
                            if not video_id:
                                continue
                            title = entry.get("title") or "Unknown Title"
                            uploader = entry.get("uploader") or "Unknown Artist"
                            url = f"https://www.youtube.com/watch?v={video_id}"
                            duration = entry.get("duration")
                            if duration is None and known_durations:
                                duration = known_durations.get(url)

                            videos.append(
                                Track(
                                    title=title,
                                    artist=uploader,
                                    platform="youtube",
                                    url=url,
                                    duration=float(duration) if duration else None,
                                )
                            )

            self.videos = videos
            if not quiet:
                print(f"✓ Loaded {len(videos)} videos from YouTube playlist")
            return videos

        except Exception as e:
            print(f"Error fetching YouTube playlist: {e}")
            return []
