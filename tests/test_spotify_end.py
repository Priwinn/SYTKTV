"""End-of-track decisions from Spotify polls, with a fake clock."""

import unittest

import playback_fakes  # noqa: F401  (puts src on sys.path)
from backend.playback.spotify_end import SpotifyEndTracker


def pb(progress, uri="A", playing=True, duration=200.0):
    return {
        "item": {"uri": uri, "duration_ms": int(duration * 1000)},
        "progress_ms": int(progress * 1000),
        "is_playing": playing,
    }


class TrackerTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.tracker = SpotifyEndTracker("A", 200000, token=7, clock=lambda: self.now)

    def at(self, seconds_later, payload):
        self.now += seconds_later
        return self.tracker.observe(payload)

    def test_normal_end_is_reported_once(self):
        self.assertEqual(self.at(1, pb(1)), "")
        self.assertEqual(self.at(5, pb(198.6)), "ended")
        self.assertEqual(self.at(1, pb(199.6)), "")

    def test_missed_end_with_rewind(self):
        self.at(1, pb(1))
        self.at(193, pb(194))
        self.assertEqual(self.at(8, pb(0, playing=False)), "ended")

    def test_spotify_autoplay_took_over(self):
        self.at(1, pb(1))
        self.at(193, pb(194))
        self.assertEqual(self.at(8, pb(2, uri="RADIO")), "ended")

    def test_user_pause_near_the_end_is_not_an_end(self):
        self.at(1, pb(1))
        self.at(190, pb(191))
        self.assertEqual(self.at(3, pb(193, playing=False)), "transport")
        self.assertEqual(self.at(60, pb(193, playing=False)), "")
        # ...and picking another song while paused is the user's choice
        self.assertEqual(self.at(5, pb(0, uri="OTHER")), "adopted")

    def test_user_picks_another_song_midway(self):
        self.at(1, pb(1))
        self.at(5, pb(6))
        self.assertEqual(self.at(5, pb(1, uri="OTHER")), "adopted")
        self.assertEqual(self.tracker.uri, "OTHER")
        self.assertEqual(self.at(198, pb(199, uri="OTHER")), "ended")

    def test_rate_limit_across_the_end(self):
        for payload in (pb(2, uri="RADIO"), pb(0, playing=False), None):
            self.setUp()
            self.at(1, pb(1))
            self.at(174, pb(175))  # 25s left, then 429s for a minute
            self.assertEqual(self.at(60, payload), "ended", payload)

    def test_repeat_one_restart_counts_as_end(self):
        self.at(1, pb(1))
        self.at(193, pb(194))
        self.assertEqual(self.at(8, pb(2)), "ended")

    def test_rewind_to_the_start_near_the_end_is_not_an_end(self):
        self.tracker = SpotifyEndTracker("A", 95000, clock=lambda: self.now)
        self.at(1, pb(1, duration=95))
        self.at(85, pb(86, duration=95))
        # 9s were left and only 5s passed: the song cannot have finished
        self.assertEqual(self.at(5, pb(6.2, duration=95)), "transport")

    def test_no_item_midway_is_ignored(self):
        self.at(1, pb(1))
        self.assertEqual(self.at(5, None), "")

    def test_previous_item_just_after_start_is_ignored(self):
        self.assertEqual(self.at(1, pb(30, uri="OLD")), "")
        self.assertEqual(self.tracker.uri, "A")

    def test_pause_and_seek_report_transport_but_settling_does_not(self):
        self.assertEqual(self.at(0, pb(0, playing=False)), "")
        self.assertEqual(self.at(5, pb(4)), "")  # start-up settling
        self.assertEqual(self.at(5, pb(9)), "")
        self.assertEqual(self.at(5, pb(60)), "transport")
        self.assertEqual(self.at(5, pb(65, playing=False)), "transport")
        self.assertEqual(self.at(5, pb(65, playing=False)), "")

    def test_polls_land_close_to_the_end(self):
        self.at(1, pb(1))
        self.assertEqual(self.tracker.next_interval(), 5.0)
        self.at(193, pb(194))
        self.assertAlmostEqual(self.tracker.next_interval(), 5.0)
        self.at(3, pb(197))
        self.assertAlmostEqual(self.tracker.next_interval(), 2.0)
        self.now += 1.5  # time already lost to a failed request
        self.assertAlmostEqual(self.tracker.next_interval(), 0.5)


if __name__ == "__main__":
    unittest.main()
