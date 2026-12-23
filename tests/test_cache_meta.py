"""meta.json updates are atomic and never replace an unreadable file."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for _path in (ROOT / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from backend.services.json_io import read_json_meta, write_json_atomic
from backend.services.preprocess import PreprocessManager
from backend.services.spotify.capture_manager import SpotifyCaptureManager


class JsonIoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="syt_meta_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.path = os.path.join(self.tmp, "meta.json")

    def test_read_distinguishes_missing_from_unreadable(self):
        self.assertEqual(read_json_meta(self.path), {})
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write('{"title": "tru')
        self.assertIsNone(read_json_meta(self.path))

    def test_write_retries_permission_error_and_leaves_no_temp(self):
        real = os.replace
        calls = []

        def flaky(src, dst):
            calls.append(src)
            if len(calls) < 3:
                raise PermissionError("in use")
            real(src, dst)

        with mock.patch("os.replace", flaky):
            write_json_atomic(self.path, {"a": 1})
        self.assertEqual(read_json_meta(self.path), {"a": 1})
        self.assertEqual(os.listdir(self.tmp), ["meta.json"])

    def test_failed_write_keeps_old_content(self):
        write_json_atomic(self.path, {"a": 1})
        with self.assertRaises(TypeError):
            write_json_atomic(self.path, {"a": object()})
        self.assertEqual(read_json_meta(self.path), {"a": 1})
        self.assertEqual(os.listdir(self.tmp), ["meta.json"])


class CorruptMetaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="syt_meta_mgr_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        env = mock.patch.dict(os.environ, {
            "SYTKTV_PREPROCESS_CACHE_DIR": os.path.join(self.tmp, "yt"),
            "SYTKTV_PREPROCESS": "0",
            "SYTKTV_SPOTIFY_CAPTURE": "0",
            "SYTKTV_REMOTE_CACHE_URL": "",
        })
        env.start()
        self.addCleanup(env.stop)

    def _entry(self, root, names):
        d = os.path.join(root, "entry1")
        os.makedirs(d)
        for name in names:
            with open(os.path.join(d, name), "wb") as fh:
                fh.write(b"x")
        with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as fh:
            fh.write('{"title": "tru')
        return os.path.join(d, "meta.json")

    def _assert_untouched(self, path):
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), '{"title": "tru')

    def test_preprocess_does_not_gut_unreadable_meta(self):
        mgr = PreprocessManager(queue_provider=lambda: [])
        meta = self._entry(mgr.root, ("video.mp4", "vocals.wav", "instrumental.wav"))
        mgr.mark_played("entry1")
        with mock.patch("backend.services.preprocess._peak_of_mix", return_value=0.5):
            self.assertEqual(mgr.track_peak("entry1"), 0.5)
        self._assert_untouched(meta)

    def test_spotify_does_not_gut_unreadable_meta(self):
        root = os.path.join(self.tmp, "sp")
        mgr = SpotifyCaptureManager(cache_root=root, log_fn=lambda *_a: None)
        self.addCleanup(mgr.shutdown)
        meta = self._entry(root, ("vocals.wav", "instrumental.wav", "raw.wav"))
        mgr.mark_played("entry1")
        self._assert_untouched(meta)


if __name__ == "__main__":
    unittest.main()
