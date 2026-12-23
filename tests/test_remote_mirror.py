"""Remote mirror client: sync thread lifecycle, deletion safety, logging."""

import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for _path in (ROOT / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from backend.services.preprocess import PreprocessManager

VID = "vid12345678"


class _MirrorCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="syt_mirror_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        env = mock.patch.dict(os.environ, {
            "SYTKTV_PREPROCESS_CACHE_DIR": os.path.join(self.tmp, "cache"),
            "SYTKTV_PREPROCESS": "0",
            "SYTKTV_REMOTE_CACHE_URL": "",
        })
        env.start()
        self.addCleanup(env.stop)
        self.queue = []
        self.mgr = PreprocessManager(queue_provider=lambda: self.queue)

    def make_entry(self, vid=VID):
        d = os.path.join(self.mgr.root, vid)
        os.makedirs(d, exist_ok=True)
        for name in ("video.mp4", "vocals.wav", "instrumental.wav"):
            with open(os.path.join(d, name), "wb") as fh:
                fh.write(b"x")
        return d


class SyncThreadTests(_MirrorCase):
    def test_restart_while_old_loop_is_busy_leaves_one_loop(self):
        release, entered = threading.Event(), threading.Event()

        def slow_refresh(**_kw):
            entered.set()
            release.wait(10)

        self.mgr._remote = mock.Mock()
        self.mgr.refresh_remote_entries = slow_refresh
        self.mgr._start_remote_sync()
        old = self.mgr._remote_sync_thread
        self.assertTrue(entered.wait(5))
        self.mgr._stop_remote_sync()  # join times out; old loop still running
        self.mgr._start_remote_sync()
        new = self.mgr._remote_sync_thread
        self.addCleanup(self.mgr._stop_remote_sync)
        release.set()
        old.join(timeout=3)
        self.assertFalse(old.is_alive())
        self.assertTrue(new.is_alive())

    def test_listing_from_replaced_client_is_discarded(self):
        old_client = mock.Mock()

        def replaced_mid_request(**_kw):
            self.mgr._remote = mock.Mock()
            return {VID: {}}

        old_client.list_entries.side_effect = replaced_mid_request
        self.mgr._remote = old_client
        self.assertFalse(self.mgr.refresh_remote_entries())
        self.assertEqual(self.mgr._remote_entries, {})


if __name__ == "__main__":
    unittest.main()
