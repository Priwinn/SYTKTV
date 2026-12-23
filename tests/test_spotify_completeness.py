"""Incomplete or damaged Spotify captures are thrown away, not cached."""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parent.parent
for _path in (ROOT / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from backend.services.spotify.cache import capture_length_problem
from backend.services.spotify.capture_manager import SpotifyCaptureManager
from backend.services.spotify.constants import CAPTURE_SR

# Short tracks keep the WAV fixtures small; tolerance is then the 10 s floor.
DURATION = 30.0


def write_tone(path, seconds):
    frames = int(CAPTURE_SR * seconds)
    sf.write(path, np.full((frames, 2), 0.25, dtype="float32"), CAPTURE_SR,
             subtype="FLOAT")


def fake_separate(source, vocals, instrumental, **_kwargs):
    shutil.copy(source, vocals)
    shutil.copy(source, instrumental)


class _Session:
    def __init__(self, seconds):
        self.seconds = seconds

    def stop(self):
        return {"seconds": self.seconds, "peak": 0.5}


class _SpotifyCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="syt_sp_len_")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        env = mock.patch.dict(os.environ, {
            "SYTKTV_SPOTIFY_CAPTURE": "0", "SYTKTV_REMOTE_CACHE_URL": "",
        })
        env.start()
        self.addCleanup(env.stop)
        sep = mock.patch("backend.services.karaoke_sep.separate_file", fake_separate)
        sep.start()
        self.addCleanup(sep.stop)

    def manager(self):
        mgr = SpotifyCaptureManager(cache_root=self.root, log_fn=lambda *_a: None)
        mgr._make_black_video = lambda *_a: True
        mgr._restore_spotify = lambda: None
        self.addCleanup(mgr.shutdown)
        return mgr

    def recording(self, seconds):
        tmp = tempfile.mkdtemp(prefix=".tmp-abc-", dir=self.root)
        raw = os.path.join(tmp, "raw48.wav")
        write_tone(raw, seconds)
        return tmp, raw

    def job(self, seconds, duration=DURATION, **extra):
        tmp, raw = self.recording(seconds)
        return dict(track_id="abc", title="Song", duration=duration,
                    tmpdir=tmp, raw48=raw, **extra)


class LengthRuleTests(unittest.TestCase):
    def test_tolerance_is_ten_seconds_or_seven_percent(self):
        self.assertIsNone(capture_length_problem(90, 100))
        self.assertEqual(capture_length_problem(89.9, 100), "too short")
        self.assertEqual(capture_length_problem(110.1, 100), "too long")
        self.assertIsNone(capture_length_problem(372, 400))
        self.assertEqual(capture_length_problem(371, 400), "too short")

    def test_unknown_duration_is_accepted(self):
        for duration in (None, 0, "x"):
            self.assertIsNone(capture_length_problem(5, duration))


class FinalizeLengthTests(_SpotifyCase):
    def test_skipped_foreground_track_is_dropped_without_cooldown(self):
        mgr = self.manager()
        tmp, raw = self.recording(12)
        mgr._active = dict(
            track_id="abc", title="Song", artist="", uri="", url="",
            duration=DURATION, tmpdir=tmp, raw48=raw, session=_Session(12.0),
        )
        mgr.stop_track("skip")
        self.assertEqual(mgr._jobs.unfinished_tasks, 0)
        self.assertFalse(os.path.exists(tmp))
        self.assertNotIn("abc", mgr._bg_failed)
        self.assertNotIn("abc", mgr._pending_tracks)

    def test_invalidated_capture_is_dropped_whatever_its_length(self):
        mgr = self.manager()
        self.assertFalse(mgr.invalidate_active("pause"))
        tmp, raw = self.recording(29)
        mgr._active = dict(
            track_id="abc", title="Song", artist="", uri="", url="",
            duration=DURATION, tmpdir=tmp, raw48=raw, session=_Session(29.0),
        )
        logged = []
        mgr.log = logged.append
        self.assertTrue(mgr.invalidate_active("pause"))
        mgr.stop_track("track end")
        self.assertEqual(mgr._jobs.unfinished_tasks, 0)
        self.assertFalse(os.path.exists(tmp))
        self.assertNotIn("abc", mgr._bg_failed)
        self.assertTrue(any("damaged (pause)" in line for line in logged))

    def test_cooldown_applies_to_background_rejects_only(self):
        mgr = self.manager()
        mgr._finalize_job(self.job(12))
        self.assertFalse(mgr.is_cached("abc"))
        self.assertNotIn("abc", mgr._bg_failed)
        mgr._finalize_job(self.job(12, background=True, expected_duration=DURATION))
        self.assertFalse(mgr.is_cached("abc"))
        self.assertIn("abc", mgr._bg_failed)
        self.assertEqual(os.listdir(self.root), [])

    def test_background_gives_up_after_two_length_rejects(self):
        mgr = self.manager()
        logged = []
        mgr.log = logged.append
        track = SimpleNamespace(platform="spotify", uri="spotify:track:abc", url="")
        mgr._queue_provider = lambda: [track]
        for attempt in (1, 2):
            mgr._bg_failed.clear()  # cooldown elapsed
            self.assertIs(mgr._pick_background_track(), track, attempt)
            mgr._finalize_job(
                self.job(12, background=True, expected_duration=DURATION)
            )
        mgr._bg_failed.clear()
        self.assertIsNone(mgr._pick_background_track())
        self.assertEqual(sum("again this session" in m for m in logged), 1)
        mgr.clear_entry("abc")
        self.assertIs(mgr._pick_background_track(), track)

    def test_recording_with_embedded_pause_is_rejected(self):
        mgr = self.manager()
        mgr._finalize_job(self.job(DURATION + 12))
        self.assertFalse(mgr.is_cached("abc"))
        self.assertEqual(os.listdir(self.root), [])

    def test_stitched_background_parts_are_judged_together(self):
        mgr = self.manager()
        job = self.job(14, background=True, expected_duration=DURATION)
        second = os.path.join(job["tmpdir"], "raw48_p2.wav")
        write_tone(second, 14)
        job["raw48_parts"] = [job["raw48"], second]
        mgr._finalize_job(job)
        self.assertTrue(mgr.is_cached("abc"))

    def test_complete_and_unknown_duration_recordings_are_cached(self):
        for seconds, duration in ((25, DURATION), (12, None)):
            mgr = self.manager()
            mgr._finalize_job(self.job(seconds, duration=duration))
            self.assertTrue(mgr.is_cached("abc"))
            mgr.clear_entry("abc")


class RawRecordingTests(_SpotifyCase):
    def test_raw_wav_is_kept_until_lyrics_finish_then_removed(self):
        seen = {}

        class Lyrics:
            def prepare_audio_lyrics(self, _track, _tmp, audio_path, **_kw):
                return audio_path

            def finish_audio_lyrics(self, audio_path):
                seen["raw_present"] = os.path.isfile(audio_path)
                return {}

        mgr = self.manager()
        mgr._lyrics_manager = Lyrics()
        mgr._finalize_job(self.job(25))
        self.assertTrue(seen["raw_present"])
        self.assertTrue(mgr.is_cached("abc"))
        self.assertFalse(os.path.exists(mgr.cache_entry_paths("abc")["raw"]))

    def test_new_client_skips_raw_wav_from_an_older_server(self):
        mgr = self.manager()
        files = [
            {"name": n, "size": 1}
            for n in ("raw.wav", "vocals.wav", "instrumental.wav", "meta.json")
        ]
        fetched = []

        def download(_sid, name, dest, **_kw):
            fetched.append(name)
            with open(dest, "wb") as fh:
                fh.write(b"x")
            return {"size": 1}

        mgr._remote = mock.Mock()
        mgr._remote.list_entries.return_value = {"abc": {"files": files}}
        mgr._remote.get_entry.return_value = {"files": files}
        mgr._remote.download_file.side_effect = download
        self.assertTrue(mgr.ensure_local("abc"))
        self.assertEqual(fetched, ["vocals.wav", "instrumental.wav", "meta.json"])


class ClearCacheTests(_SpotifyCase):
    def test_clear_cache_keeps_the_playing_track(self):
        mgr = self.manager()
        for name in ("playing", "old"):
            os.makedirs(mgr.cache_dir(name))
        mgr._protected_provider = lambda: {"playing"}
        self.assertEqual(mgr.clear_cache(), (1, 0))
        self.assertEqual(os.listdir(self.root), ["playing"])


class DamagedRemoteEntryTests(_SpotifyCase):
    def listing(self, seconds):
        return {"meta": {
            "source": "spotify_cable_capture",
            "duration": 215, "trimmed_seconds": seconds,
        }}

    def test_damaged_listing_is_neither_played_nor_downloaded(self):
        mgr = self.manager()
        mgr._remote = mock.Mock()
        mgr._remote.list_entries.return_value = {
            "bad": self.listing(12), "good": self.listing(214),
        }
        mgr.refresh_remote_entries()
        self.assertFalse(mgr.is_cached("bad"))
        self.assertTrue(mgr.is_cached("good"))
        self.assertFalse(mgr.ensure_local("bad"))
        mgr._remote.get_entry.assert_not_called()

    def test_ignored_listing_does_not_delete_a_local_copy(self):
        mgr = self.manager()
        local = mgr.cache_dir("abc")
        os.makedirs(local)
        mgr._remote = mock.Mock()
        other = {"other": self.listing(214)}
        for reply in (
            {"abc": self.listing(214)}, other, other,  # two misses
            *[{"abc": self.listing(12), **other}] * 4,  # listed but damaged
        ):
            mgr._remote.list_entries.return_value = reply
            mgr.refresh_remote_entries()
        self.assertTrue(os.path.isdir(local))


class StartupScanTests(_SpotifyCase):
    def entry(self, name, **meta):
        d = os.path.join(self.root, name)
        os.makedirs(d)
        for fn in ("raw.wav", "vocals.wav", "instrumental.wav"):
            with open(os.path.join(d, fn), "wb") as fh:
                fh.write(b"x")
        meta.setdefault("source", "spotify_cable_capture")
        with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as fh:
            json.dump(meta, fh)

    def test_damaged_captures_are_removed_at_startup(self):
        self.entry("short", duration=215, trimmed_seconds=12)
        self.entry("long", duration=215, trimmed_seconds=300)
        self.entry("good", duration=215, trimmed_seconds=210)
        self.entry("unknown", duration=None, trimmed_seconds=12)
        self.entry("foreign", duration=215, trimmed_seconds=12, source="import")
        mgr = self.manager()
        self.assertEqual(mgr.ready_ids(), {"good", "unknown", "foreign"})
        for name in ("good", "unknown", "foreign"):
            self.assertFalse(os.path.exists(mgr.cache_entry_paths(name)["raw"]))


if __name__ == "__main__":
    unittest.main()
