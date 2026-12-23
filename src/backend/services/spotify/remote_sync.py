"""Spotify side of the remote cache mirror."""

from __future__ import annotations

from backend.services.remote_mirror import RemoteMirrorMixin


class SpotifyRemoteCacheMixin(RemoteMirrorMixin):
    """Optional remote cache integration mixed into SpotifyCaptureManager."""

    _KIND = "spotify"
    _LABEL = "spotify "
    _REQUIRED_FILES = ("vocals.wav", "instrumental.wav", "meta.json")
    _SKIPPED_FILES = ("raw.wav",)  # still listed by older servers; unused
    _THREAD_NAME = "spotify-remote-cache-sync"

    def _init_spotify_remote_cache(self):
        self._init_mirror()

    def is_cached(self, track_id: str) -> bool:
        """Cached locally or available remotely. ready_ids() stays local-only,
        so rows only show cached once downloaded."""
        if self._is_local_cached(track_id):
            return True
        return self._remote_has(track_id)

    def _set_download_progress(self, sid, frac):
        self._set_progress(sid, "Downloading", frac)

    def _after_download(self, sid):
        with self._lock:
            self._bg_failed.pop(sid, None)
