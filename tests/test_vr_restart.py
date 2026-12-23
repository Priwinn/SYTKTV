"""VR restart while the previous live harness is still loading."""

import threading
import time
import unittest

from playback_fakes import finish, make_player, wait_idle
from backend.playback.vr_controller import VrControllerMixin


class Harness:
    def __init__(self):
        self.stop_event = threading.Event()
        self.ran = threading.Event()
        self.separator = None

    def run(self, duration, verbose_interval):
        self.ran.set()
        self.stop_event.wait(10)


class VrRestartTests(unittest.TestCase):
    def setUp(self):
        p = self.player = make_player()
        self.addCleanup(finish, p)
        del p.stop_vr_live_processing
        p._vr_live_lock = threading.Lock()
        p._vr_live_harness = p._vr_live_cancel = None
        p._vr_start_pending = False
        p._unload_live_separator = lambda name="bs": None
        self.loaded = threading.Event()
        self.addCleanup(self.loaded.set)
        self.builds = []

        def build():
            harness = Harness()
            self.builds.append(harness)
            if len(self.builds) == 1:
                self.loaded.wait(10)  # slow model load
            return harness

        p._build_vr_live_harness = build
        self.addCleanup(lambda: VrControllerMixin.stop_vr_live_processing(p))

    def wait_for(self, predicate):
        deadline = time.monotonic() + 5
        while not predicate():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)

    def test_start_after_a_timed_out_stop_happens_when_the_old_run_exits(self):
        p = self.player
        p._vr_live_active = True
        p.start_vr_live_processing()
        self.wait_for(lambda: self.builds)
        old = p._vr_live_thread
        old.join = lambda timeout=None: None  # do not spend the 2s timeout
        p.stop_vr_live_processing()
        p.start_vr_live_processing()
        self.assertEqual(len(self.builds), 1)
        self.loaded.set()
        self.wait_for(lambda: len(self.builds) == 2 and self.builds[1].ran.is_set())
        self.assertFalse(self.builds[0].ran.is_set())

    def test_stop_cancels_the_pending_start(self):
        p = self.player
        p._vr_live_active = True
        p.start_vr_live_processing()
        self.wait_for(lambda: self.builds)
        old = p._vr_live_thread
        real_join = old.join
        old.join = lambda timeout=None: None
        p.stop_vr_live_processing()
        p.start_vr_live_processing()
        p.stop_vr_live_processing()
        self.loaded.set()
        real_join(5)
        wait_idle(p)
        self.assertEqual(len(self.builds), 1)


if __name__ == "__main__":
    unittest.main()
