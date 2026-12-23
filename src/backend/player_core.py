"""Backend player facade.

The implementation is split by concern into mixin modules under
``backend.core`` and ``backend.playback``. This module keeps the historical
``RandomPlayer`` import path and class name for callers and UI code.
"""

from backend.core.player import PlayerCoreMixin
from backend.core.queue import QueueMixin
from backend.core.remote_settings import RemoteCacheSettingsMixin
from backend.core.settings import SettingsMixin
from backend.playback.auto_advance import AutoAdvanceMixin
from backend.playback.browser import BrowserAutomationMixin
from backend.playback.capture_controller import CaptureControllerMixin
from backend.playback.controller import PlaybackControllerMixin
from backend.playback.session import PlaybackSessionMixin
from backend.playback.mpv_backend import MpvBackendMixin
from backend.playback.vr_controller import VrControllerMixin


class RandomPlayer(
    PlayerCoreMixin,
    RemoteCacheSettingsMixin,
    SettingsMixin,
    QueueMixin,
    CaptureControllerMixin,
    MpvBackendMixin,
    BrowserAutomationMixin,
    PlaybackSessionMixin,
    PlaybackControllerMixin,
    AutoAdvanceMixin,
    VrControllerMixin,
):
    """Main player that randomly selects and plays content."""


__all__ = ["RandomPlayer"]
