"""Queue commands follow the track, not a stale row number; the app survives
playlist load errors."""

import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from playback_fakes import make_player, yt
import playlist_player


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.p = make_player(yt("a"), yt("b"), yt("c"))

    def titles(self):
        return [t.title for t in self.p._queue]

    def test_stale_row_index_resolves_by_key(self):
        key = yt("b").url
        self.p._queue.insert(0, yt("new"))  # refresh after the row was drawn
        self.assertTrue(self.p.move_track_to_next(1, key))
        self.assertEqual(self.titles(), ["b", "new", "a", "c"])

    def test_stale_drag_moves_the_dragged_song(self):
        self.p._queue.insert(0, yt("new"))
        self.assertTrue(self.p.move_track(1, None, yt("b").url))
        self.assertEqual(self.titles(), ["new", "a", "c", "b"])

    def test_removed_track_moves_nothing(self):
        self.assertFalse(self.p.move_track_to_next(1, "gone"))
        self.assertEqual(self.titles(), ["a", "b", "c"])


class StartupTests(unittest.TestCase):
    def test_app_stays_up_when_the_first_load_finds_nothing(self):
        steps = []
        player = SimpleNamespace(
            all_tracks=[], refresh_interval=10,
            set_spotify_available=lambda v: None,
            load_playlists=mock.Mock(side_effect=OSError("offline")),
            start_auto_refresh=lambda: steps.append("refresh"),
            start_menu_window=lambda: steps.append("window"),
            run_menu_window_event_loop=lambda: steps.append("loop"),
            close_app=lambda: steps.append("close"),
            stop_menu_window=lambda: None,
        )
        env = {"YOUTUBE_PLAYLIST_URL": "https://y", "SPOTIFY_PLAYLIST_URL": ""}
        with mock.patch.dict("os.environ", env), \
             mock.patch.object(playlist_player, "PlayerCore", lambda: player), \
             mock.patch.object(playlist_player, "print_qr_codes"), \
             mock.patch.object(playlist_player, "get_qr_lines", return_value=[]):
            playlist_player.main()
        self.assertEqual(steps, ["refresh", "window", "loop", "close"])

    def test_refresh_loop_survives_errors(self):
        p = make_player()
        p.refresh_interval = 0
        p._youtube_url = p._spotify_url = ""
        p._spotify_client_id = p._spotify_client_secret = ""
        calls = []

        def load(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                p._stop_refresh.set()
            raise OSError("offline")

        p.load_playlists = load
        thread = threading.Thread(target=p._refresh_loop, daemon=True)
        thread.start()
        thread.join(5)
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
