"""Session tokens, Next/ended ordering, loading and the failure policy."""

import threading
import time
import unittest
from unittest import mock

from playback_fakes import finish, make_player, opened, sp, wait_idle, yt


class _Case(unittest.TestCase):
    def player(self, *tracks):
        p = make_player(*tracks)
        self.addCleanup(finish, p)
        return p

    def gated_durations(self, player):
        """Make the duration lookup block until the gate opens."""
        gate, entered = threading.Event(), threading.Event()
        self.addCleanup(gate.set)

        def fetch(url):
            entered.set()
            gate.wait(10)
            return 100.0

        player._fetch_youtube_duration = fetch
        return gate, entered


class OrderingTests(_Case):
    def test_next_plays_the_queue_in_order_and_counts(self):
        p = self.player(yt("a"), yt("b"), yt("c"))
        p.request_next()
        wait_idle(p)
        p.request_next()
        wait_idle(p)
        self.assertEqual(opened(p), ["a", "b"])
        self.assertEqual([t.title for t in p._queue], ["c", "a", "b"])
        self.assertEqual(sorted(p.play_counts.values()), [1, 1])

    def test_stale_ended_event_is_ignored(self):
        p = self.player(yt("a"), yt("b"), yt("c"))
        p.request_next()
        wait_idle(p)
        old = p._session_token
        p.request_next()
        wait_idle(p)
        p.notify_track_ended(old)
        wait_idle(p)
        self.assertEqual(opened(p), ["a", "b"])
        p.notify_track_ended(p._session_token)
        wait_idle(p)
        self.assertEqual(opened(p), ["a", "b", "c"])

    def test_duplicate_ended_advances_once(self):
        p = self.player(yt("a"), yt("b"), yt("c"))
        p.request_next()
        wait_idle(p)
        token = p._session_token
        p.notify_track_ended(token)
        p.notify_track_ended(token)
        wait_idle(p)
        self.assertEqual(opened(p), ["a", "b"])

    def test_simultaneous_ended_and_next_advance_once(self):
        for ended_first in (True, False):
            p = self.player(yt("a"), yt("b"), yt("c"))
            p.request_next()
            wait_idle(p)
            release = threading.Event()
            p._playback_worker().submit("block", release.wait, 10)
            actions = [lambda: p.notify_track_ended(p._session_token), p.request_next]
            for action in actions if ended_first else reversed(actions):
                action()
            release.set()
            wait_idle(p)
            self.assertEqual(opened(p), ["a", "b"], f"ended_first={ended_first}")

    def test_commands_return_at_once_while_a_load_blocks(self):
        p = self.player(yt("a", duration=None), yt("b"))
        gate, entered = self.gated_durations(p)
        p.request_next()
        self.assertTrue(entered.wait(5))
        started = time.monotonic()
        p.activate_vr()
        p.deactivate_vr()
        p.notify_track_ended()
        p.request_stop()
        self.assertLess(time.monotonic() - started, 0.5)
        gate.set()
        wait_idle(p)

    def test_loading_is_shown(self):
        p = self.player(yt("a", duration=None))
        gate, entered = self.gated_durations(p)
        p.request_next()
        self.assertTrue(entered.wait(5))
        self.assertEqual(p.current_playing_info()["title"], "Loading: a")
        gate.set()
        wait_idle(p)
        self.assertEqual(p.current_playing_info()["title"], "a")


class SkipWhileLoadingTests(_Case):
    def test_next_during_load_cancels_it(self):
        p = self.player(yt("a", duration=None), yt("b"), yt("c"))
        gate, entered = self.gated_durations(p)
        p.request_next()
        self.assertTrue(entered.wait(5))
        p.request_next()
        wait_idle(p)  # did not need the gate: the load was abandoned
        self.assertEqual(opened(p), ["b"])
        self.assertEqual(list(p.play_counts), [p._current_track.url])

    def test_current_song_keeps_playing_while_the_next_loads(self):
        p = self.player(yt("a"), yt("b", duration=None), yt("c"))
        p.request_next()
        wait_idle(p)
        gate, entered = self.gated_durations(p)
        token = p._session_token
        p.request_next()
        self.assertTrue(entered.wait(5))
        self.assertEqual((p._session_token, p._current_track.title), (token, "a"))
        gate.set()
        wait_idle(p)
        self.assertEqual(p._current_track.title, "b")

    def test_each_queued_press_skips_one_even_alone_in_its_tier(self):
        p = self.player(yt("a"), yt("b"), yt("c"), yt("d"))
        p.play_counts = {t.url: 1 for t in p._queue[1:]}
        release = threading.Event()
        p._playback_worker().submit("block", release.wait, 10)
        p.request_next()
        p.request_next()
        release.set()
        wait_idle(p)
        self.assertEqual(opened(p), ["b"])
        self.assertNotIn(yt("a").url, p.play_counts)


class FailureTests(_Case):
    def test_spotify_failure_moves_on_without_counting(self):
        p = self.player(sp("one"), sp("two"), yt("y"))
        p._spotify_start_track = lambda t: t.title == "two"
        p.request_next()
        wait_idle(p)
        self.assertEqual(p._current_track.title, "two")
        self.assertEqual(list(p.play_counts), ["spotify:track:two"])
        self.assertEqual(p._queue[0].title, "y")

    def test_gives_up_after_five_failures(self):
        p = self.player(*[sp(f"s{i}") for i in range(8)])
        tried = []
        p._spotify_start_track = lambda t: tried.append(t.title) and False
        p.request_next()
        wait_idle(p)
        self.assertEqual(len(tried), 5)
        self.assertEqual(len(set(tried)), 5)
        self.assertFalse(p._spotify_playing)
        self.assertIn("Stopped", p.current_playing_info()["title"])

    def test_gives_up_after_one_full_pass_of_a_short_queue(self):
        p = self.player(sp("one"), sp("two"))
        tried = []
        p._spotify_start_track = lambda t: tried.append(t.title) and False
        p.request_next()
        wait_idle(p)
        self.assertEqual(tried, ["one", "two"])

    def test_explicit_play_failure_falls_through_to_the_queue(self):
        p = self.player(sp("bad"), yt("y"))
        p._spotify_start_track = lambda t: False
        p.request_play(p._queue[0])
        wait_idle(p)
        self.assertEqual(opened(p), ["y"])

    def test_pause_failure_still_advances_and_keeps_trying(self):
        p = self.player(sp("s"), yt("y"))
        p.request_next()
        wait_idle(p)
        attempts = []
        p._spotify_pause = lambda: attempts.append(1) and False
        p.notify_track_ended(p._session_token)
        wait_idle(p)
        self.assertEqual(opened(p), ["y"])
        self.assertEqual(len(attempts), 2)
        self.assertEqual(p._spotify_pause_retries, 3)
        p._spotify_pause = lambda: True
        p._dispatch("pause-retry", p._cmd_retry_spotify_pause)
        wait_idle(p)
        self.assertEqual(p._spotify_pause_retries, 0)

    def test_failed_live_start_pauses_the_previous_spotify_song(self):
        p = self.player(sp("good"), sp("bad"))
        p.request_next()
        wait_idle(p)
        p._spotify_start_track = lambda t: False
        p.request_next()
        wait_idle(p)
        self.assertIn(("pause",), p.events)


class LeaveTests(_Case):
    def test_skipped_cached_track_is_marked_played(self):
        class Cache:
            def __init__(self):
                self.marked = []

            def mark_played(self, vid):
                self.marked.append(vid)

            def enforce_limit(self, protected=None):
                pass

            def is_ready(self, vid):
                return False

        p = self.player(yt("y"))
        p._preprocess = Cache()
        p._mpv_last_vid = "old"
        p._mpv_player = type("P", (), {"stop": lambda self: None})()
        p.request_next()
        wait_idle(p)
        self.assertEqual(p._preprocess.marked, ["old"])

    def test_stop_closes_the_tab(self):
        p = self.player(yt("y"))
        p.request_next()
        wait_idle(p)
        p.request_stop(wait_after=False)
        wait_idle(p)
        self.assertIn(("close", "y"), p.events)
        self.assertIsNone(p.current_playing_info())


class BridgeTests(_Case):
    def test_extension_ended_report_advances_once(self):
        p = self.player(yt("aaaaaa"), yt("bbbbbb"), yt("cccccc"))
        p.request_next()
        wait_idle(p)
        vid = p._current_track.url.split("v=")[1]
        release = threading.Event()
        p._playback_worker().submit("block", release.wait, 10)
        for _ in range(2):
            self.assertTrue(p.handle_external_position(vid, 199.0, 200, False, True))
        release.set()
        wait_idle(p)
        self.assertEqual(opened(p), ["aaaaaa", "bbbbbb"])
        self.assertFalse(p.handle_external_position(vid, 1.0, 200, False, True))


class ShutdownTests(_Case):
    def test_shutdown_is_idempotent_and_restores_routing(self):
        p = self.player(yt("y"))
        restored = []
        p._restore_app_routing = lambda: restored.append(1)
        p.save_ui_config = lambda: restored.append("saved")
        p.request_next()
        wait_idle(p)
        p.close_app()
        p.close_app()
        p.shutdown()
        self.assertEqual(restored, ["saved", 1])
        self.assertIn(("close", "y"), p.events)
        p.request_next()
        self.assertEqual(opened(p), ["y"])

    def test_background_capture_is_held_before_the_song_is_left(self):
        p = self.player(yt("y"))
        p.request_next()
        wait_idle(p)
        calls = []
        p._spotify_capture = mock.Mock()
        p._spotify_capture.suspend_background = lambda reason: calls.append("hold")
        p._spotify_capture.stop_track = lambda **kw: calls.append("leave")
        p._spotify_capture.shutdown = lambda: calls.append("shutdown")
        p.shutdown()
        self.assertEqual(calls, ["hold", "leave", "shutdown"])

    def test_background_capture_is_held_before_a_live_song_starts_with_vr_on(self):
        for started in (True, False):
            with self.subTest(started=started):
                p = self.player(sp("s"))
                p._vr_on = True
                calls = []
                capture = p._spotify_capture = mock.Mock()
                capture.is_cached.return_value = False
                capture.suspend_background = lambda reason: calls.append("hold")
                capture.resume_background = lambda reason: calls.append("release")
                p._spotify_start_track = lambda t: calls.append("start") or started
                if not started:
                    del p._sync_vr_runtime  # the real one releases the hold
                p.request_next()
                wait_idle(p)
                self.assertEqual(calls[:2], ["hold", "start"])
                self.assertEqual("release" in calls, not started)

    def test_shutdown_interrupts_a_load(self):
        p = self.player(yt("y", duration=None))
        gate, entered = self.gated_durations(p)
        p.request_next()
        self.assertTrue(entered.wait(5))
        started = time.monotonic()
        p.shutdown(timeout=5)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(opened(p), [])

    def test_shutdown_returns_when_a_command_hangs(self):
        p = self.player(yt("y"))
        restored = []
        p._spotify_capture = mock.Mock()
        p._spotify_capture._restore_spotify = lambda: restored.append("capture")
        p._restore_app_routing = lambda: restored.append("vr")
        release, entered = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        p._playback_worker().submit("hang", lambda: (entered.set(), release.wait(30)))
        self.assertTrue(entered.wait(5))
        started = time.monotonic()
        p.shutdown(timeout=0.2)
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(restored, ["capture", "vr"])


if __name__ == "__main__":
    unittest.main()
