"""Remote mirror client: sync thread lifecycle, deletion safety, logging."""

import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for _path in (ROOT / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from backend.services.preprocess import PreprocessManager
from backend.services.remote_cache import (
    RemoteCacheClient,
    RemoteCacheError,
    RemoteCacheServer,
)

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


class MissingEntryTests(_MirrorCase):
    def setUp(self):
        super().setUp()
        self.entry = self.make_entry()
        self.mgr._remote = mock.Mock()

    def _listings(self, *listings):
        for listing in listings:
            self.mgr._remote.list_entries.return_value = listing
            self.assertTrue(self.mgr.refresh_remote_entries())

    def test_empty_listings_never_delete(self):
        self._listings({VID: {}}, {}, {}, {}, {}, {})
        self.assertTrue(os.path.isdir(self.entry))

    def test_deleted_only_after_three_listings_without_it(self):
        self._listings({VID: {}}, {"other": {}}, {"other": {}})
        self.assertTrue(os.path.isdir(self.entry))
        self.assertTrue(self.mgr.is_ready(VID))
        self.assertTrue(self.mgr.ensure_local(VID))
        self._listings({"other": {}})
        self.assertFalse(os.path.isdir(self.entry))

    def test_reappearing_entry_restarts_the_count(self):
        gone = {"other": {}}
        self._listings({VID: {}}, gone, gone, {VID: {}}, gone, gone)
        self.assertTrue(os.path.isdir(self.entry))

    def test_failed_listing_does_not_count(self):
        self._listings({VID: {}}, {"other": {}}, {"other": {}})
        self.mgr._remote.list_entries.side_effect = RuntimeError("down")
        self.assertFalse(self.mgr.refresh_remote_entries())
        self.assertTrue(os.path.isdir(self.entry))

    def test_local_only_entry_is_never_deleted(self):
        self._listings({"other": {}}, {"other": {}}, {"other": {}}, {"other": {}})
        self.assertTrue(os.path.isdir(self.entry))

    def test_explicit_eviction_removes_at_once(self):
        self._listings({VID: {}})
        self.mgr._remote.mark_played.return_value = {"evicted": [VID]}
        self.mgr.mark_played("another")
        self.assertFalse(os.path.isdir(self.entry))

    def test_eviction_spares_a_protected_song_until_it_has_played(self):
        self._listings({VID: {}})
        protected = {VID}
        self.mgr._protected_provider = lambda: protected
        self.mgr._remote.mark_played.return_value = {"evicted": [VID]}
        self.mgr.mark_played("another")
        self.assertTrue(os.path.isdir(self.entry))
        protected.clear()
        self._listings(*[{"other": {}}] * self.mgr._MISSING_CONFIRMATIONS)
        self.assertFalse(os.path.isdir(self.entry))


class FullMirrorLogTests(_MirrorCase):
    def test_full_cache_is_reported_once_until_room_returns(self):
        self.queue = [SimpleNamespace(
            platform="youtube", url="https://youtu.be/dQw4w9WgXcQ"
        )]
        logged = []
        self.mgr._remote = mock.Mock()
        self.mgr._remote.list_entries.return_value = {"dQw4w9WgXcQ": {}}
        self.mgr.refresh_remote_entries()
        self.mgr._remote_log = logged.append
        self.mgr.ensure_local = mock.Mock()
        # one loop pass per entry: has-room answers in order
        room = iter([False, False, False, True, False])

        class Passes:
            count = 0

            def is_set(self):
                return self.count >= 5

            def wait(self, _timeout):
                self.count += 1

        stop = Passes()
        self.mgr._remote_has_room = lambda _vid: next(room)
        self.mgr._remote_sync_loop(stop)
        self.assertEqual(sum("not prefetching" in m for m in logged), 2)


class ListingErrorTests(_MirrorCase):
    def test_server_answers_500_when_it_cannot_list(self):
        server = RemoteCacheServer(
            self.mgr, host="127.0.0.1", port=0, token="t", log=lambda *_a: None
        ).start()
        self.addCleanup(server.stop)
        client = RemoteCacheClient(f"http://127.0.0.1:{server.port}", token="t", timeout=5)
        self.assertEqual(client.list_entries(), {})
        shutil.rmtree(self.mgr.root)
        with self.assertRaisesRegex(RemoteCacheError, "HTTP 500"):
            client.list_entries()

    def test_client_rejects_malformed_listing(self):
        client = RemoteCacheClient("http://127.0.0.1:1")
        for reply in ({}, {"entries": []}, []):
            with mock.patch.object(client, "_request_json", return_value=reply):
                with self.assertRaises(RemoteCacheError):
                    client.list_entries()


if __name__ == "__main__":
    unittest.main()
