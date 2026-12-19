"""Lightweight tests for lyric line grouping and ASS output (unittest)."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
for _path in (SRC, ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from backend.services.lyrics_render import (
    _lines_to_ass_events,
    _words_to_lines,
    _write_ass,
)


class LyricsRenderTests(unittest.TestCase):
    def test_words_to_lines_and_ass(self):
        words = [
            {"text": "Hello", "start": 0.0, "end": 0.5},
            {"text": "world", "start": 0.5, "end": 1.0},
            {"text": "Again", "start": 2.0, "end": 2.8},
        ]
        lines = _words_to_lines(words)
        self.assertTrue(lines)
        self.assertIn("Hello", lines[0]["text"])
        events = _lines_to_ass_events(lines, 1)
        self.assertTrue(events)
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "out.ass")
            _write_ass(events, out)
            with open(out, encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn("[Script Info]", text)
            self.assertIn("Dialogue:", text)


if __name__ == "__main__":
    unittest.main()
