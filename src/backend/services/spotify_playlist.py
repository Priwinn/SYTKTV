"""Spotify playlist provider."""

import re
import time
from typing import Optional

from backend.services.spotify_http import (
    EtagSession, retry_after_seconds, spotify_session,
)
from models import Track


class _UnusablePage(Exception):
    """A playlist response without the tracks it should have."""


class _NotModified(Exception):
    """Spotify answered 304: the page is the same as in the last load."""


PAGE_SIZE = 100  # the most Spotify returns per request; its quota counts requests


def _not_served(error: Exception) -> bool:
    """Whether the other endpoint may still work. Rate limits, auth and
    network errors would hit both."""
    return (
        isinstance(error, _UnusablePage)
        or getattr(error, "http_status", None) in (403, 404)
    )


class SpotifyPlaylist:
    """Handles Spotify playlist extraction."""

    def __init__(self, playlist_url: str, client_id: str, client_secret: str):
        self.playlist_url = playlist_url
        self.client_id = client_id
        self.client_secret = client_secret
        self.tracks: list[Track] = []
        # Cache mapping Spotify user id -> display name (to avoid repeated API calls)
        self._user_display_cache: dict[str, str] = {}
        # Reused across refreshes so client-credentials tokens aren't
        # requested on every poll; reset on error in fetch_tracks.
        self._client = None
        self._http = EtagSession()  # the session self._client uses
        # Which playlist endpoint last worked: "items" or "tracks".
        self._endpoint = "items"
        # Rate limited: no requests before this time.monotonic() value.
        self._retry_at = 0.0
        # Last page of the last complete load: its ETag, and its URL unless it
        # was the first page. Every page holds the playlist's length, and a
        # song added or removed earlier shifts the last one.
        self._last_etag: Optional[str] = None
        self._last_url: Optional[str] = None

    def extract_playlist_id(self) -> Optional[str]:
        """Extract playlist ID from URL."""
        patterns = [
            r"playlist/([a-zA-Z0-9]+)",
            r"playlist:([a-zA-Z0-9]+)",
        ]
        for pattern in patterns:
            match = re.search(pattern, self.playlist_url)
            if match:
                return match.group(1)
        return None

    def _if_changed(self, etag: Optional[str], request, *args, **kwargs):
        """Run one request; raise _NotModified if ``etag`` still matches."""
        self._http.if_none_match = etag
        try:
            result = request(*args, **kwargs)
        finally:
            self._http.if_none_match = None
        if etag and self._http.not_modified:
            raise _NotModified
        return result

    def _request_page(self, sp, playlist_id: str, endpoint: str,
                      etag: Optional[str] = None):
        """First page from one endpoint; raise if it holds no track list."""
        if endpoint == "items":
            page = self._if_changed(
                etag, sp.playlist_items,
                playlist_id, additional_types=("track",), limit=PAGE_SIZE,
            )
        else:
            # The older endpoint, which spotipy >= 2.26 no longer exposes.
            page = self._if_changed(
                etag, sp._get,
                f"playlists/{playlist_id}/tracks",
                limit=PAGE_SIZE,
                additional_types="track",
            )
        items = page.get("items") if isinstance(page, dict) else None
        if not isinstance(items, list):
            raise _UnusablePage(f"/{endpoint} returned no track list")
        total = page.get("total")
        if not items and total != 0:
            raise _UnusablePage(
                f"/{endpoint} returned no tracks (total={total})"
            )
        return page

    def _first_page(self, sp, playlist_id: str, etag: Optional[str] = None):
        """First page from the remembered endpoint, else from the other one.

        Spotify does not say clearly which of /items and /tracks serves a
        client-credentials app for a given playlist, so try both.
        """
        endpoint = self._endpoint
        other = "tracks" if endpoint == "items" else "items"
        try:
            return self._request_page(sp, playlist_id, endpoint, etag)
        except Exception as first:
            if not _not_served(first):
                raise
            try:
                page = self._request_page(sp, playlist_id, other)
            except Exception as second:
                raise RuntimeError(
                    f"{first} (also tried /{other}: {second})"
                ) from first
        self._endpoint = other
        print(f"[spotify] /{endpoint} failed for this playlist; using /{other}")
        return page

    def _page_changed(self, sp, playlist_id: str, url: Optional[str],
                      etag: str) -> bool:
        """Ask for one loaded page again (no ``url``: the first page)."""
        try:
            if url:
                self._if_changed(etag, sp.next, {"next": url})
            else:
                self._request_page(sp, playlist_id, self._endpoint, etag)
        except _NotModified:
            return False
        except Exception as error:
            if not _not_served(error):
                raise
        return True

    def _changed_first_page(self, sp, playlist_id: str):
        """First page, or _NotModified after one request for the last page."""
        if not (self._last_etag and self._last_url):
            return self._first_page(sp, playlist_id, self._last_etag)
        if not self._page_changed(
            sp, playlist_id, self._last_url, self._last_etag
        ):
            raise _NotModified
        return self._first_page(sp, playlist_id)

    def _loaded_in_one_state(self, sp, playlist_id: str, pages) -> bool:
        """Whether no edit came between the requests of a load. Such an edit
        can leave an earlier page out of date while the last one is current."""
        return all(etag for _, etag in pages) and not any(
            self._page_changed(sp, playlist_id, url, etag)
            for url, etag in pages[:-1]
        )

    def fetch_tracks(self, quiet: bool = False) -> list[Track]:
        """Fetch tracks from the playlist using Spotipy."""
        if time.monotonic() < self._retry_at:
            return []
        try:
            playlist_id = self.extract_playlist_id()
            if not playlist_id:
                if not quiet:
                    print("Error: Could not extract playlist ID from Spotify URL")
                return []

            if self._client is None:
                self._http = spotify_session(session=EtagSession())
                import spotipy
                from spotipy.oauth2 import SpotifyClientCredentials

                auth_manager = SpotifyClientCredentials(
                    client_id=self.client_id,
                    client_secret=self.client_secret,
                )
                self._client = spotipy.Spotify(
                    auth_manager=auth_manager, requests_session=self._http
                )
            sp = self._client

            try:
                results = self._changed_first_page(sp, playlist_id)
            except _NotModified:
                return list(self.tracks)
            pages = [(None, self._http.etag)]  # (URL, ETag) of each page

            tracks: list[Track] = []
            failed_users: set[str] = set()  # look each user up once per refresh

            while results:
                for item in results["items"]:
                    # Spotify's /items endpoint (spotipy >= 2.26) names the
                    # entry "item"; the older /tracks endpoint used "track".
                    track = item.get("track") or item.get("item")
                    if track:
                        artists = ", ".join([a["name"] for a in track.get("artists", [])])
                        # Spotify API gives 'added_by' and 'added_at' on the playlist item.
                        added_by = item.get("added_by") or {}
                        added_by_id = added_by.get("id") if isinstance(added_by, dict) else None
                        added_at = item.get("added_at")
                        added_by_name = None
                        # Try to resolve display name via Spotify API (cached).
                        if added_by_id:
                            try:
                                if added_by_id in self._user_display_cache:
                                    added_by_name = self._user_display_cache[added_by_id]
                                elif added_by_id in failed_users:
                                    added_by_name = added_by_id
                                else:
                                    user = sp.user(added_by_id)
                                    name = user.get("display_name") if isinstance(user, dict) else None
                                    added_by_name = name or added_by_id
                                    self._user_display_cache[added_by_id] = added_by_name
                            except Exception:
                                failed_users.add(added_by_id)
                                added_by_name = added_by_id
                        track_id = track.get("id", "")

                        tracks.append(
                            Track(
                                title=track.get("name", "Unknown Title"),
                                artist=artists or "Unknown Artist",
                                platform="spotify",
                                url=track.get("external_urls", {}).get("spotify", ""),
                                uri=f"spotify:track:{track_id}",
                                duration=(track.get("duration_ms") / 1000.0)
                                if track.get("duration_ms")
                                else None,
                                added_by_id=added_by_id,
                                added_by_name=added_by_name,
                                added_at=added_at,
                            )
                        )

                if results["next"]:
                    url = results["next"]
                    results = sp.next(results)
                    pages.append((url, self._http.etag))
                else:
                    results = None

            last_url, last_etag = pages[-1]
            if not self._loaded_in_one_state(sp, playlist_id, pages):
                last_etag = None  # the next refresh loads it all again
            self.tracks = tracks
            self._last_url, self._last_etag = last_url, last_etag
            if not quiet:
                print(f"✓ Loaded {len(tracks)} tracks from Spotify playlist")
            return tracks

        except Exception as e:
            if getattr(e, "http_status", None) == 429:
                wait = retry_after_seconds(e, default=60.0)
                self._retry_at = time.monotonic() + wait
                print(
                    "[spotify] rate limited: the playlist is not refreshed for "
                    f"{max(1, round(wait / 60))} min ({e})"
                )
                return []
            self._client = None  # Force re-auth on next refresh
            print(f"Error fetching Spotify playlist: {e}")
            return []
