"""Desktop-first player facade: Spotify in desktop app, YouTube in browser."""

from backend.playback.spotify_api import SpotifyApiMixin
from backend.playback.spotify_desktop import SpotifyDesktopMixin
from backend.player_core import RandomPlayer as BrowserHybridPlayer
from backend.services.media_ids import spotify_track_id
from backend.services.spotify_audio import (
    _pause_spotify_playback,
    _start_spotify_uri,
)
from models import Track


class RandomPlayer(SpotifyDesktopMixin, SpotifyApiMixin, BrowserHybridPlayer):
    """Player core that launches Spotify in desktop app and YouTube in browser."""


__all__ = ["RandomPlayer"]
