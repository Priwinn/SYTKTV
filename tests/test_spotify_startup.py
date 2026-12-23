"""Tests for Spotify startup detection and unprocessed-track queue filtering."""

import os
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
for _path in (SRC, ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from models import Track
from backend.core.queue import QueueMixin
from backend.services.spotify import launcher


class _FakeCapture:
    def is_cached(self, sid):
        return sid == "done"


class SpotifyStartupTests(unittest.TestCase):
    def test_launcher_detection(self):
        ok = '"Spotify.exe","1234","Console","1","10,000 K"\r\n'
        no = "INFO: No tasks are running which match the specified criteria.\r\n"
        # Patch only the launcher's view of os.name so both branches run on
        # any OS without breaking pathlib elsewhere.
        with mock.patch.object(launcher, "os", SimpleNamespace(name="nt")):
            with mock.patch.object(
                launcher.subprocess, "run", return_value=SimpleNamespace(stdout=ok)
            ):
                self.assertTrue(launcher.is_spotify_running())
            with mock.patch.object(
                launcher.subprocess, "run", return_value=SimpleNamespace(stdout=no)
            ):
                self.assertFalse(launcher.is_spotify_running())
            with mock.patch.object(launcher.subprocess, "run", side_effect=OSError):
                self.assertFalse(launcher.is_spotify_running())
        with mock.patch.object(launcher, "os", SimpleNamespace(name="posix")):
            for code, running in ((0, True), (1, False)):
                with mock.patch.object(
                    launcher.subprocess, "run",
                    return_value=SimpleNamespace(returncode=code),
                ) as run:
                    self.assertEqual(launcher.is_spotify_running(), running)
                    self.assertEqual(run.call_args[0][0][0], "pgrep")
            with mock.patch.object(launcher.subprocess, "run", side_effect=OSError):
                self.assertFalse(launcher.is_spotify_running())

    def test_ensure_running(self):
        with mock.patch.object(launcher, "is_spotify_running", return_value=True):
            self.assertTrue(launcher.ensure_spotify_running())
        with mock.patch.object(launcher, "is_spotify_running", return_value=False), \
             mock.patch.object(launcher, "launch_spotify", return_value=False):
            self.assertFalse(launcher.ensure_spotify_running())
        with mock.patch.object(launcher, "is_spotify_running", side_effect=[False, True]), \
             mock.patch.object(launcher, "launch_spotify", return_value=True), \
             mock.patch.object(launcher.time, "sleep", return_value=None):
            self.assertTrue(launcher.wait_for_spotify_running(timeout=1.0))

    def test_unprocessed_spotify_filtered_when_unavailable(self):
        yt = Track(title="YT", artist="a", platform="youtube",
                   url="https://www.youtube.com/watch?v=yt123456789")
        done = Track(title="SP done", artist="b", platform="spotify",
                     url="https://open.spotify.com/track/done",
                     uri="spotify:track:done")
        raw = Track(title="SP raw", artist="c", platform="spotify",
                    url="https://open.spotify.com/track/raw",
                    uri="spotify:track:raw")

        class _Queue(QueueMixin):
            pass

        q = _Queue()
        q._spotify_available = False
        q._spotify_capture = _FakeCapture()
        q.youtube_tracks = [yt]
        q.spotify_tracks = [done, raw]
        q.all_tracks = [yt, done, raw]
        self.assertTrue(q._spotify_track_queueable(yt))
        self.assertTrue(q._spotify_track_queueable(done))
        self.assertFalse(q._spotify_track_queueable(raw))
        self.assertEqual(
            [t.title for t in q._queueable_tracks()], ["YT", "SP done"]
        )
        q.set_spotify_available(True)
        self.assertTrue(q._spotify_track_queueable(raw))
        self.assertEqual(
            {t.title for t in q._queueable_tracks()},
            {"YT", "SP done", "SP raw"},
        )


if __name__ == "__main__":
    unittest.main()
