"""A desktop player with fake browser, Spotify, caches and no real threads
besides the playback worker."""

import sys
import threading
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from backend.platform.console import make_output_safe
from backend.player_core_desktop import RandomPlayer
from models import Track

make_output_safe()  # the code under test prints emoji


def yt(name, duration=200.0):
    return Track(title=name, artist="x", platform="youtube",
                 url=f"https://www.youtube.com/watch?v={name:_<11}", duration=duration)


def sp(name, duration=200.0):
    return Track(title=name, artist="x", platform="spotify",
                 url=f"https://open.spotify.com/track/{name}",
                 uri=f"spotify:track:{name}", duration=duration)


def make_player(*tracks):
    p = RandomPlayer.__new__(RandomPlayer)
    p._init_playback_state()
    for name in (
        "_autoplay_timer", "_autoplay_start_time", "_autoplay_duration",
        "_autoplay_remaining", "_mpv_player", "_preprocess", "_spotify_capture",
        "_next_up_window", "_mpv_last_vid", "_mpv_last_spid", "_current_track",
        "_current_track_title", "current_platform", "_vr_live_thread",
        "_remote_cache_server", "_refresh_thread", "_vr_mix_controller",
        "_vr_last_mix",
    ):
        setattr(p, name, None)
    for name in (
        "_autoplay_paused", "_youtube_playing", "_spotify_playing",
        "_via_browser", "_vr_on", "_vr_live_active", "_vr_apps_routed",
        "_vr_global_routed",
    ):
        setattr(p, name, False)
    p._queue = list(tracks)
    p.all_tracks = list(tracks)
    p.played_tracks = []
    p.play_counts = {}
    p._playlist_lock = threading.Lock()
    p._stop_refresh = threading.Event()
    p._spotify_poll_stop = threading.Event()
    p._spotify_poll_wake = threading.Event()
    p._spotify_tracker = None
    p._save_play_counts = lambda: None
    p.update_menu_file = lambda: None
    p._sync_vr_runtime = lambda: None
    p.stop_vr_live_processing = lambda: None

    p.events = []  # what reached the outside world, in order
    p.browser_open = lambda url: p.events.append(("open", url[-11:].rstrip("_"))) or False
    p.browser_present = lambda: None
    p.browser_close = lambda title: p.events.append(("close", title)) or True
    p.browser_toggle_pause = lambda title: p.events.append(("toggle", title)) or True
    p._start_autoplay_timer = lambda seconds: None
    p._get_spotify_api = lambda: object()
    p._spotify_start_track = lambda t: p.events.append(("spotify", t.title)) or True
    p._spotify_pause = lambda: p.events.append(("pause",)) or True
    p._focus_spotify_app = lambda: None
    p._playback_sleep = lambda seconds: None
    return p


def opened(player):
    return [e[1] for e in player.events if e[0] == "open"]


def wait_idle(player):
    assert player._playback_worker().flush(10), "playback worker is stuck"


def finish(player):
    """Stop the worker thread of a test player."""
    if player._worker is not None:
        player._worker.submit("shutdown", lambda: None)
        player._worker._thread.join(5)
