"""Tests for the remote preprocess cache service and local mirror sync."""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
for _path in (SRC, ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from backend.services.preprocess import PreprocessManager
from backend.services.remote_cache import RemoteCacheClient, RemoteCacheError, RemoteCacheServer

_ENV_KEYS = (
    "SYTKTV_PREPROCESS_CACHE_DIR",
    "SYTKTV_PREPROCESS",
    "SYTKTV_REMOTE_CACHE_URL",
    "SYTKTV_REMOTE_CACHE_TOKEN",
    "SYTKTV_REMOTE_CACHE_SERVE",
    "SYTKTV_REMOTE_CACHE_TIMEOUT",
    "SYTKTV_SPOTIFY_CAPTURE",
)


def _make_entry(root, vid, meta=None, pad=b"x"):
    d = os.path.join(root, vid)
    os.makedirs(d, exist_ok=True)
    files = {
        "video.mp4": b"video-" + pad * 400,
        "vocals.wav": b"vocals-" + pad * 400,
        "instrumental.wav": b"inst-" + pad * 400,
        "meta.json": json.dumps(meta or {"video_id": vid, "processed_at": 1}).encode("utf-8"),
    }
    for name, data in files.items():
        with open(os.path.join(d, name), "wb") as fh:
            fh.write(data)
    return files


class RemoteCacheTests(unittest.TestCase):
    def setUp(self):
        self._old_env = {k: os.environ.get(k) for k in _ENV_KEYS}
        self.tmp = tempfile.mkdtemp(prefix="syt_rc_")
        self.remote_root = os.path.join(self.tmp, "remote")
        self.local_root = os.path.join(self.tmp, "local")
        os.makedirs(self.remote_root)
        os.makedirs(self.local_root)
        os.environ["SYTKTV_PREPROCESS_CACHE_DIR"] = self.remote_root
        os.environ["SYTKTV_PREPROCESS"] = "0"
        for k in ("SYTKTV_REMOTE_CACHE_URL", "SYTKTV_REMOTE_CACHE_TOKEN", "SYTKTV_REMOTE_CACHE_SERVE"):
            os.environ.pop(k, None)
        _make_entry(self.remote_root, "vid1", {"video_id": "vid1", "processed_at": 10})
        self.remote_mgr = PreprocessManager(queue_provider=lambda: [])
        self.server = RemoteCacheServer(
            self.remote_mgr, host="127.0.0.1", port=0, token="secret", log=lambda *_a: None
        ).start()

    def tearDown(self):
        try:
            self.server.stop()
        except Exception:
            pass
        try:
            self.remote_mgr.stop()
        except Exception:
            pass
        shutil.rmtree(self.tmp, ignore_errors=True)
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_client_manifest_download_auth_and_played(self):
        client = RemoteCacheClient(f"http://127.0.0.1:{self.server.port}", token="secret", timeout=5)
        self.assertTrue(client.health()["ok"])
        entries = client.list_entries()
        self.assertIn("vid1", entries)
        manifest = client.get_entry("vid1")
        names = {f["name"]: f for f in manifest["files"]}
        for req in ("video.mp4", "vocals.wav", "instrumental.wav", "meta.json"):
            self.assertIn(req, names)
            self.assertTrue(names[req].get("sha256"))
        dest = os.path.join(self.tmp, "dl", "video.mp4")
        res = client.download_file(
            "vid1", "video.mp4", dest,
            expected_size=names["video.mp4"]["size"],
            expected_sha256=names["video.mp4"]["sha256"],
        )
        self.assertEqual(res["size"], names["video.mp4"]["size"])
        self.assertTrue(os.path.isfile(dest))
        with self.assertRaises(RemoteCacheError):
            client.download_file("vid1", "video.mp4", dest + "2", expected_size=1)
        bad = RemoteCacheClient(f"http://127.0.0.1:{self.server.port}", token="wrong", timeout=5)
        with self.assertRaises(RemoteCacheError):
            bad.list_entries()
        before = self.remote_mgr._read_meta("vid1").get("last_played_at")
        resp = client.mark_played("vid1", played_at=time.time())
        self.assertTrue(resp["ok"])
        after = self.remote_mgr._read_meta("vid1").get("last_played_at")
        self.assertIsNotNone(after)
        self.assertNotEqual(before, after)

    def test_local_mirror_clear_entry_keeps_remote_and_refreshes_meta(self):
        meta_path = os.path.join(self.remote_root, "vid1", "meta.json")
        with open(meta_path, "w", encoding="utf-8") as fh:
            json.dump({
                "video_id": "vid1",
                "processed_at": 10,
                "llm": {"title": "Clean Title", "artist": "Clean Artist"},
            }, fh)
        os.environ["SYTKTV_PREPROCESS_CACHE_DIR"] = self.local_root
        os.environ["SYTKTV_PREPROCESS"] = "0"
        os.environ["SYTKTV_REMOTE_CACHE_URL"] = f"http://127.0.0.1:{self.server.port}"
        os.environ["SYTKTV_REMOTE_CACHE_TOKEN"] = "secret"
        local_mgr = PreprocessManager(queue_provider=lambda: [])
        try:
            self.assertTrue(local_mgr.is_ready("vid1"))
            self.assertNotIn("vid1", local_mgr.ready_ids())
            self.assertTrue(local_mgr.ensure_local("vid1"))
            self.assertIn("vid1", local_mgr.ready_ids())
            self.assertEqual(
                local_mgr.llm_display_meta("vid1"), ("Clean Title", "Clean Artist")
            )
            removed, failed = local_mgr.clear_entry("vid1")
            self.assertEqual((removed, failed), (1, 0))
            self.assertNotIn("vid1", local_mgr.ready_ids())
            self.assertTrue(local_mgr.is_ready("vid1"))
            self.assertFalse(os.path.exists(os.path.join(self.local_root, "vid1")))
            self.assertTrue(os.path.exists(os.path.join(self.remote_root, "vid1")))
            self.assertEqual(local_mgr.llm_display_meta("vid1"), (None, None))
            notified = []
            local_mgr._on_status_change = lambda v: notified.append(v)
            seen = {}
            orig_download = local_mgr._remote.download_file

            def _spy_download(vid, name, dest_path, **kwargs):
                if "title" not in seen:
                    seen["title"] = local_mgr.llm_display_meta(vid)
                    seen["notified"] = list(notified)
                return orig_download(vid, name, dest_path, **kwargs)

            local_mgr._remote.download_file = _spy_download
            self.assertTrue(local_mgr.ensure_local("vid1"))
            self.assertEqual(seen.get("title"), ("Clean Title", "Clean Artist"))
            self.assertIn("vid1", seen.get("notified", []))
            self.assertIn("vid1", local_mgr.ready_ids())
            self.assertEqual(
                local_mgr.llm_display_meta("vid1"), ("Clean Title", "Clean Artist")
            )
        finally:
            try:
                local_mgr.stop()
            except Exception:
                pass

    def test_played_centralizes_eviction_on_remote(self):
        # Two ~1 MB entries; the old one is evicted when over the 1 MB cap.
        pad = b"x" * 800  # each stem/video = ~320 KB -> ~1 MB per entry
        _make_entry(self.remote_root, "vid1", {"video_id": "vid1", "processed_at": 10}, pad=pad)
        _make_entry(self.remote_root, "vid2", {"video_id": "vid2", "processed_at": 1}, pad=pad)
        self.remote_mgr.cache_mb = 1
        client = RemoteCacheClient(f"http://127.0.0.1:{self.server.port}", token="secret", timeout=5)
        resp = client.mark_played("vid1", played_at=time.time())
        self.assertIn("vid2", resp["evicted"])
        self.assertFalse(os.path.exists(os.path.join(self.remote_root, "vid2")))
        self.assertTrue(os.path.exists(os.path.join(self.remote_root, "vid1")))

    def test_local_mirror_catalogues_downloads_and_reports_played(self):
        os.environ["SYTKTV_PREPROCESS_CACHE_DIR"] = self.local_root
        os.environ["SYTKTV_PREPROCESS"] = "0"
        os.environ["SYTKTV_REMOTE_CACHE_URL"] = f"http://127.0.0.1:{self.server.port}"
        os.environ["SYTKTV_REMOTE_CACHE_TOKEN"] = "secret"
        local_mgr = PreprocessManager(queue_provider=lambda: [])
        try:
            self.assertTrue(local_mgr.is_ready("vid1"))
            self.assertNotIn("vid1", local_mgr.ready_ids())
            self.assertFalse(os.path.exists(os.path.join(self.local_root, "vid1", "video.mp4")))
            self.assertTrue(local_mgr.ensure_local("vid1"))
            local_entry = os.path.join(self.local_root, "vid1")
            self.assertTrue(os.path.isfile(os.path.join(local_entry, "video.mp4")))
            self.assertTrue(os.path.isfile(os.path.join(local_entry, "vocals.wav")))
            self.assertTrue(os.path.isfile(os.path.join(local_entry, "instrumental.wav")))
            self.assertEqual(len(local_mgr.ready_ids() & {"vid1"}), 1)
            local_mgr.mark_played("vid1")
            meta = self.remote_mgr._read_meta("vid1")
            self.assertIsNotNone(meta.get("last_played_at"))
        finally:
            try:
                local_mgr.stop()
            except Exception:
                pass


class SpotifyRemoteCacheTests(unittest.TestCase):
    def setUp(self):
        self._old_env = {k: os.environ.get(k) for k in _ENV_KEYS}
        self.tmp = tempfile.mkdtemp(prefix="syt_rc_sp_")
        self.remote_root = os.path.join(self.tmp, "remote")
        self.local_root = os.path.join(self.tmp, "local")
        os.makedirs(self.remote_root)
        os.makedirs(self.local_root)
        os.environ["SYTKTV_SPOTIFY_CAPTURE"] = "0"
        for k in ("SYTKTV_REMOTE_CACHE_URL", "SYTKTV_REMOTE_CACHE_TOKEN"):
            os.environ.pop(k, None)
        d = os.path.join(self.remote_root, "sptrack1")
        os.makedirs(d)
        for name, data in {
            "raw.wav": b"raw" * 200,
            "vocals.wav": b"voc" * 200,
            "instrumental.wav": b"ins" * 200,
            "meta.json": json.dumps({"track_id": "sptrack1", "title": "Song", "processed_at": 1}).encode(),
            "video.mp4": b"vid" * 100,
        }.items():
            with open(os.path.join(d, name), "wb") as fh:
                fh.write(data)
        from backend.services.spotify_capture import SpotifyCaptureManager

        self.SpotifyCaptureManager = SpotifyCaptureManager
        self.remote_mgr = SpotifyCaptureManager(
            cache_root=self.remote_root,
            queue_provider=lambda: [],
            cache_limit_provider=lambda: 100 * 1024 * 1024,
            lyrics_manager=None,
            log_fn=lambda *_a: None,
        )
        self.server = RemoteCacheServer(
            spotify_manager=self.remote_mgr,
            host="127.0.0.1", port=0, token="secret", log=lambda *_a: None,
        ).start()

    def tearDown(self):
        for obj in (getattr(self, "server", None), getattr(self, "remote_mgr", None)):
            if obj is None:
                continue
            try:
                if hasattr(obj, "stop"):
                    obj.stop()
                else:
                    obj.shutdown()
            except Exception:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_spotify_manifest_mirror_and_played(self):
        url = f"http://127.0.0.1:{self.server.port}"
        client = RemoteCacheClient(url, token="secret", timeout=5)
        self.assertIn("spotify", client.health()["kinds"])
        entries = client.list_entries(kind="spotify")
        self.assertIn("sptrack1", entries)
        manifest = client.get_entry("sptrack1", kind="spotify")
        names = {f["name"] for f in manifest["files"]}
        self.assertTrue({"raw.wav", "vocals.wav", "instrumental.wav", "meta.json"} <= names)

        os.environ["SYTKTV_REMOTE_CACHE_URL"] = url
        os.environ["SYTKTV_REMOTE_CACHE_TOKEN"] = "secret"
        local_mgr = self.SpotifyCaptureManager(
            cache_root=self.local_root,
            queue_provider=lambda: [],
            cache_limit_provider=lambda: 100 * 1024 * 1024,
            lyrics_manager=None,
            log_fn=lambda *_a: None,
        )
        try:
            self.assertTrue(local_mgr.is_cached("sptrack1"))
            self.assertNotIn("sptrack1", local_mgr.ready_ids())
            self.assertFalse(os.path.exists(os.path.join(self.local_root, "sptrack1", "raw.wav")))
            self.assertTrue(local_mgr.ensure_local("sptrack1"))
            self.assertTrue(os.path.isfile(os.path.join(self.local_root, "sptrack1", "raw.wav")))
            self.assertTrue(local_mgr.is_cached("sptrack1"))
            local_mgr.mark_played("sptrack1")
            meta = self.remote_mgr._cache_meta("sptrack1")
            self.assertIsNotNone(meta.get("last_played_at"))
        finally:
            try:
                local_mgr.shutdown()
            except Exception:
                pass

    def test_spotify_clear_entry_removes_local_only_and_can_redownload(self):
        url = f"http://127.0.0.1:{self.server.port}"
        os.environ["SYTKTV_REMOTE_CACHE_URL"] = url
        os.environ["SYTKTV_REMOTE_CACHE_TOKEN"] = "secret"
        local_mgr = self.SpotifyCaptureManager(
            cache_root=self.local_root,
            queue_provider=lambda: [],
            cache_limit_provider=lambda: 100 * 1024 * 1024,
            lyrics_manager=None,
            log_fn=lambda *_a: None,
        )
        try:
            self.assertTrue(local_mgr.ensure_local("sptrack1"))
            self.assertIn("sptrack1", local_mgr.ready_ids())
            removed, failed = local_mgr.clear_entry("sptrack1")
            self.assertEqual((removed, failed), (1, 0))
            self.assertNotIn("sptrack1", local_mgr.ready_ids())
            self.assertTrue(local_mgr.is_cached("sptrack1"))
            self.assertFalse(os.path.exists(os.path.join(self.local_root, "sptrack1")))
            self.assertTrue(os.path.exists(os.path.join(self.remote_root, "sptrack1")))
            self.assertTrue(local_mgr.ensure_local("sptrack1"))
            self.assertIn("sptrack1", local_mgr.ready_ids())
            client = RemoteCacheClient(url, token="secret", timeout=5)
            self.assertIn("sptrack1", client.list_entries(kind="spotify"))
        finally:
            try:
                local_mgr.shutdown()
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main()
