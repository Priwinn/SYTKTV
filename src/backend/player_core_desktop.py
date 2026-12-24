"""Desktop-first player facade: Spotify in desktop app, YouTube in browser."""

from backend.playback.spotify_api import SpotifyApiMixin
from backend.playback.spotify_desktop import SpotifyDesktopMixin
from backend.player_core import RandomPlayer as BrowserHybridPlayer
# Looked up on this module by spotify_api._pause_spotify_compat (patch point).
from backend.services.spotify_audio import _pause_spotify_playback  # noqa: F401


class RandomPlayer(SpotifyDesktopMixin, SpotifyApiMixin, BrowserHybridPlayer):
    """Player core that launches Spotify in desktop app and YouTube in browser."""


__all__ = ["RandomPlayer"]
