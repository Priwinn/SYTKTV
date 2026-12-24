"""Live Spotify control: poller events, capture invalidation, auth, devices."""

import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from playback_fakes import finish, make_player, opened, sp, wait_idle, yt
from spotipy.exceptions import SpotifyException

from backend.player_core_desktop import RandomPlayer
from backend.playback import spotify_api


class Capture:
    def __init__(self):
        self.reasons = []

    def invalidate_active(self, reason):
        self.reasons.append(reason)
        return True

    def is_cached(self, sid):
        return False

    def get_enabled(self):
        return False

    def stop_track(self, **kwargs):
        return None


def pb(progress, uri="spotify:track:s", playing=True):
    return {"item": {"uri": uri, "duration_ms": 200000},
            "progress_ms": int(progress * 1000), "is_playing": playing}


class _Case(unittest.TestCase):
    def setUp(self):
        self.player = make_player(sp("s"), yt("y"))
        self.player._spotify_capture = Capture()
        self.addCleanup(finish, self.player)
        self.player.request_next()
        wait_idle(self.player)

    def poll(self, payload):
        p = self.player
        p._handle_spotify_playback(payload, p._spotify_tracker)
        wait_idle(p)


class PollerTests(_Case):
    def test_end_advances_once_without_invalidating(self):
        tracker = self.player._spotify_tracker
        self.poll(pb(1))
        self.player._handle_spotify_playback(pb(199), tracker)
        self.player._handle_spotify_playback(pb(199.5), tracker)
        wait_idle(self.player)
        self.assertEqual(opened(self.player), ["y"])
        self.assertEqual(self.player._spotify_capture.reasons, [])

    def test_late_poll_of_a_left_track_is_dropped(self):
        tracker = self.player._spotify_tracker
        self.player.request_next()
        wait_idle(self.player)
        self.player._handle_spotify_playback(pb(199), tracker)
        wait_idle(self.player)
        self.assertEqual(opened(self.player), ["y"])
        self.assertEqual(self.player._current_track.title, "y")

    def test_pause_in_spotify_invalidates_the_recording(self):
        self.poll(pb(1))
        self.poll(pb(1.1, playing=False))
        self.assertEqual(len(self.player._spotify_capture.reasons), 1)

    def test_capture_without_the_method_is_fine(self):
        self.player._spotify_capture = SimpleNamespace(stop_track=lambda **k: None)
        self.poll(pb(1))
        self.poll(pb(1.1, playing=False))


class Api:
    """start_playback fails with "device not found" for stale ids."""

    def __init__(self):
        self.started = []

    def devices(self):
        return {"devices": [{"id": "new", "is_active": True}]}

    def transfer_playback(self, **kwargs):
        pass

    def start_playback(self, device_id=None, **kwargs):
        if device_id != "new":
            raise SpotifyException(404, -1, "Device not found")
        self.started.append(device_id)


def bare_player():
    p = RandomPlayer.__new__(RandomPlayer)
    p._init_playback_state()
    p._spotify_api = p._spotify_oauth_manager = None
    p._spotify_auth_failed = p._spotify_auth_retried = False
    p._spotify_auth_failed_at = 0.0
    p._spotify_auth_generation = 0
    p._spotify_auth_lock = threading.Lock()
    p._spotify_device_id = "stale"
    p._spotify_client_id = p._spotify_client_secret = "x"
    p._spotify_redirect_uri = lambda: "uri"
    return p


class DeviceTests(unittest.TestCase):
    def test_stale_device_is_dropped_and_repicked(self):
        p = bare_player()
        api = p._spotify_api = Api()
        self.assertTrue(p._spotify_start_track(sp("s")))
        self.assertEqual((api.started, p._spotify_device_id), (["new"], "new"))


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.player = p = bare_player()
        self.token = {"refresh_token": "r"}
        self.manager = SimpleNamespace(
            cache_handler=SimpleNamespace(get_cached_token=lambda: self.token),
            validate_token=lambda token: token,
        )
        p._build_spotify_oauth_manager = lambda: self.manager
        self.calls = []
        self.fail = True
        self.error = RuntimeError("auth")

        def client(**kwargs):
            def current_user():
                self.calls.append(1)
                if self.fail:
                    raise self.error
            return SimpleNamespace(current_user=current_user)

        patcher = mock.patch.object(spotify_api.spotipy, "Spotify", client)
        patcher.start()
        self.addCleanup(patcher.stop)

    def cool_down(self):
        self.player._spotify_auth_failed_at = time.monotonic() - 61

    def test_one_retry_after_the_cooldown(self):
        p = self.player
        self.assertIsNone(p._get_spotify_api())
        self.assertIsNone(p._get_spotify_api())
        self.assertEqual(len(self.calls), 1)
        self.cool_down()
        self.assertIsNone(p._get_spotify_api())
        self.cool_down()
        self.assertIsNone(p._get_spotify_api())
        self.assertEqual(len(self.calls), 2)

    def test_rate_limits_and_server_errors_are_temporary(self):
        p = self.player
        for status, headers, wait in (
            (429, {"Retry-After": "30000"}, 30000), (503, None, 60),
        ):
            with self.subTest(status=status), mock.patch.object(
                spotify_api, "time", SimpleNamespace(monotonic=lambda: self.now)
            ):
                self.now = 1000.0
                self.calls.clear()
                self.fail = True
                self.error = SpotifyException(status, -1, "busy", headers=headers)
                p.reset_spotify_auth(False)
                for expected_calls in (1, 2, 3):  # more than one retry
                    self.assertIsNone(p._get_spotify_api())
                    self.now += wait - 1
                    self.assertIsNone(p._get_spotify_api())
                    self.assertEqual(len(self.calls), expected_calls)
                    self.now += 2
                self.fail = False
                self.assertIsNotNone(p._get_spotify_api())

    def test_rate_limit_keeps_the_single_login_retry(self):
        p = self.player
        p._get_spotify_api()
        self.cool_down()
        self.error = SpotifyException(429, -1, "busy", headers={"Retry-After": "0"})
        self.assertIsNone(p._get_spotify_api())
        self.fail = False
        self.assertIsNotNone(p._get_spotify_api())

    def test_retry_never_reopens_the_login_page(self):
        p = self.player
        p._get_spotify_api()
        self.token = None
        self.cool_down()
        self.assertIsNone(p._get_spotify_api())
        self.assertEqual(len(self.calls), 1)

    def test_new_credentials_reset_the_failure(self):
        p = self.player
        p._get_spotify_api()
        cleared = []
        p.reset_spotify_auth = lambda clear_token=True: (
            cleared.append(clear_token),
            RandomPlayer.reset_spotify_auth(p, False),
        )
        self.addCleanup(finish, p)
        p.set_spotify_client_secret("x")  # unchanged
        p.set_spotify_client_secret("new")
        p.set_spotify_client_id("other")
        wait_idle(p)
        self.assertEqual(cleared, [False, True])
        self.fail = False
        self.assertIsNotNone(p._get_spotify_api())


if __name__ == "__main__":
    unittest.main()
