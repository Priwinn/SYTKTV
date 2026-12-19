"""Compatibility facade for the mpv playback backend package."""

from backend.playback.mpv.finder import find_mpv
from backend.playback.mpv.stem_engine import StemEngine
from backend.playback.mpv.sync_player import HARD_DRIFT_SEC, SyncPlayer

__all__ = ["find_mpv", "StemEngine", "SyncPlayer", "HARD_DRIFT_SEC"]
