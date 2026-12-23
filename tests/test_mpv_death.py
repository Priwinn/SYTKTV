"""A dead mpv ends the track exactly once; stop() never does."""

import threading
import unittest

from playback_fakes import finish, make_player, opened, wait_idle, yt
from backend.playback.mpv import sync_player


class Mpv:
    def __init__(self):
        self._alive = True

    def poll_event(self):
        return None

    def get(self, prop):
        if not self._alive:
            raise RuntimeError("mpv pipe not alive")
        return {"time-pos": 1.0, "pause": False}.get(prop)

    def set(self, *args):
        self.get("pause")

    def command(self, *args, **kwargs):
        self.get("pause")

    def close(self):
        pass


class Engine:
    playing, eof, rate, stopped = True, False, 1.0, 0

    def time(self):
        return 1.0

    def seek(self, t):
        pass

    def stop(self):
        self.stopped += 1


class MpvDeathTests(unittest.TestCase):
    def start(self, on_eof, proc=None):
        player = sync_player.SyncPlayer(None, "v", "a", "b", on_eof=on_eof)
        player.mpv, player.engine, player.proc = Mpv(), Engine(), proc
        player._desired_playing = True
        thread = threading.Thread(target=player._sync_loop, daemon=True)
        thread.start()
        self.addCleanup(player._stop.set)
        return player, thread

    def assert_dies_once(self, player, thread, engine, calls):
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(calls, [True])
        self.assertTrue(player.died)
        self.assertFalse(engine.playing)
        self.assertEqual(engine.stopped, 1)

    def test_dead_pipe(self):
        calls = []
        player, thread = self.start(lambda: calls.append(True))
        engine = player.engine
        player.mpv._alive = False
        self.assert_dies_once(player, thread, engine, calls)

    def test_exited_process_even_while_paused(self):
        calls = []
        exit_code = []

        class Proc:
            def poll(self):
                return exit_code[0] if exit_code else None

        player, thread = self.start(lambda: calls.append(True), Proc())
        player._desired_playing = False
        engine = player.engine
        exit_code.append(0)
        self.assert_dies_once(player, thread, engine, calls)

    def test_stop_does_not_report_an_end(self):
        calls = []
        player, thread = self.start(lambda: calls.append(True))
        player.stop()
        thread.join(5)
        player._notify_eof()
        self.assertEqual(calls, [])


class EarlyDeathTests(unittest.TestCase):
    def test_repeated_instant_deaths_stop_the_queue(self):
        p = make_player(*[yt(f"t{i}") for i in range(8)])
        self.addCleanup(finish, p)
        p.request_next()
        wait_idle(p)
        for _ in range(6):
            p.notify_track_ended(p._session_token, player_died=True)
            wait_idle(p)
        self.assertEqual(len(opened(p)), 5)
        self.assertIsNone(p._current_track)


if __name__ == "__main__":
    unittest.main()
