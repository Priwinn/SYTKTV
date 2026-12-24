"""PlaybackWorker ordering, coalescing and interruptible waits."""

import sys
import threading
import time
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from backend.playback.worker import PlaybackWorker, Superseded


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.worker = PlaybackWorker()
        self.gate = threading.Event()
        self.addCleanup(self.gate.set)
        self.addCleanup(self.worker.submit, "shutdown", lambda: None)

    def _block(self):
        started = threading.Event()
        self.worker.submit("block", lambda: (started.set(), self.gate.wait(5)))
        self.assertTrue(started.wait(5))

    def test_runs_in_order_and_survives_exceptions(self):
        seen = []
        self.worker.submit("a", seen.append, 1)
        self.worker.submit("b", lambda: 1 / 0)
        self.worker.submit("c", seen.append, 2)
        self.assertTrue(self.worker.flush())
        self.assertEqual(seen, [1, 2])

    def test_next_coalesces_and_replaces_ended(self):
        seen = []
        self._block()
        self.worker.submit("ended", seen.append, "ended")
        self.worker.submit("next", lambda n: seen.append(("next", n)), 1)
        self.worker.submit("next", lambda n: seen.append(("next", n)), 1)
        self.assertIsNone(self.worker.submit("ended", seen.append, "ended"))
        self.gate.set()
        self.assertTrue(self.worker.flush())
        self.assertEqual(seen, [("next", 2)])

    def test_newer_command_interrupts_wait_call(self):
        seen = []
        entered = threading.Event()

        def load():
            entered.set()
            self.gate.wait(5)
            return "late"

        def run():
            try:
                seen.append(self.worker.wait_call(load))
            except Superseded:
                seen.append("superseded")
                raise

        self.worker.submit("next", run)
        self.assertTrue(entered.wait(5))
        self.worker.submit("stop", seen.append, "stop")
        self.assertTrue(self.worker.flush())
        self.assertEqual(seen, ["superseded", "stop"])

    def test_abandoned_call_is_joined_not_repeated(self):
        calls = []
        entered = threading.Event()
        results = []

        def load():
            calls.append(1)
            entered.set()
            self.gate.wait(5)
            return "ok"

        def run():
            results.append(self.worker.wait_call(load, key="k"))

        self.worker.submit("next", run)
        self.assertTrue(entered.wait(5))
        second = threading.Event()
        self.worker.submit("play", lambda: (second.set(), run()))
        self.assertTrue(second.wait(5))
        time.sleep(0.05)  # let it join the pending call before it completes
        self.gate.set()
        self.assertTrue(self.worker.flush())
        self.assertEqual(results[-1], "ok")
        self.assertEqual(len(calls), 1)

    def test_sleep_is_interruptible(self):
        seen = []
        started = threading.Event()

        def nap():
            started.set()
            try:
                self.worker.sleep(30)
            except Superseded:
                seen.append("woken")

        self.worker.submit("next", nap)
        self.assertTrue(started.wait(5))
        self.worker.submit("next", lambda n: None, 1)
        self.assertTrue(self.worker.flush())
        self.assertEqual(seen, ["woken"])

    def test_shutdown_discards_queue_and_closes(self):
        seen = []
        self._block()
        self.worker.submit("a", seen.append, "a")
        self.worker.submit("shutdown", seen.append, "bye")
        self.assertIsNone(self.worker.submit("a", seen.append, "after"))
        self.gate.set()
        self.worker._thread.join(5)
        self.assertEqual(seen, ["bye"])


if __name__ == "__main__":
    unittest.main()
