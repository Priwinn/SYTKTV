"""LRCLIB instrumental / word-sync handling in the preprocess pipeline."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
for _path in (SRC, ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from backend.services import preprocess  # noqa: F401  (the pipeline's facade)
from backend.services.preprocess.lyrics_pipeline import LyricsPipelineMixin


class LrclibSubsTests(unittest.TestCase):
    def _make(self, record, song_base="zh"):
        track = SimpleNamespace(title="Song", artist="A", duration=120.0)
        pipeline = LyricsPipelineMixin()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            pipeline, "_lrclib_search", return_value=[record]
        ), mock.patch("time.sleep"):
            result = pipeline._make_lrc_subs(track, tmp, None, song_base)
            with open(os.path.join(tmp, "lines_lrc.json"), encoding="utf-8") as fh:
                lines = json.load(fh)
            reference = pipeline._lrc_reference_text(result, tmp)
        return result, lines, reference

    def test_instrumental_is_one_line_and_never_a_reference(self):
        result, lines, reference = self._make(
            {"trackName": "Song", "duration": 120, "instrumental": True}
        )
        self.assertEqual(
            [(l["start"], l["end"], l["text"]) for l in lines],
            [(0.0, 120.0, "\u266a Instrumental \u266a")],
        )
        self.assertFalse(result["word_sync"])
        self.assertIsNone(reference)

    def test_word_synced_lyricsfile_is_used(self):
        result, lines, reference = self._make({
            "trackName": "Song", "duration": 120, "hasWordSync": True,
            "syncedLyrics": "[00:01.00]line only",
            "lyricsfile": "lines:\n- text: a b\n  start_ms: 1000\n  words:\n"
                          "  - text: a\n    start_ms: 1000\n"
                          "  - text: b\n    start_ms: 2000\n",
        }, song_base="en")
        self.assertTrue(result["word_sync"])
        self.assertEqual([w["text"] for w in lines[0]["words"]], ["a", "b"])
        self.assertEqual(reference, "a b")


if __name__ == "__main__":
    unittest.main()
