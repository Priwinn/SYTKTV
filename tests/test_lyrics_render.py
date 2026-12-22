"""Lightweight tests for lyric line grouping and ASS output (unittest)."""

import os
import re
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

    def test_cjk_current_and_preview_lines_share_exact_spacing(self):
        line0 = {"start": 0.0, "end": 0.9, "text": "\u597d", "words": None}
        words = [
            {"text": "\u6765", "start": 1.0, "end": 1.1},
            {"text": "\u5e2e", "start": 1.1, "end": 1.2},
            {"text": "\u6211", "start": 1.2, "end": 1.4},
        ]
        target = {
            "start": 1.0,
            "end": 2.0,
            "text": "\u6765\u5e2e\u6211",
            "words": words,
        }
        events = _lines_to_ass_events(
            [line0, target], mode=2, romanize="above",
            script_family="zh", play_w=1280,
        )

        def _visible(text):
            return re.sub(r"\{[^}]*\}", "", text)

        preview = [
            _visible(e[2]) for e in events
            if (
                "KaiTi" in e[2] and "alpha&H99" in e[2]
                and e[0] == 0.0 and e[1] == 1.0
            )
        ]
        current = [
            _visible(e[2]) for e in events
            if "KaiTi" in e[2] and e[0] == 1.0 and "\\kf" in e[2]
        ]
        self.assertTrue(preview)
        self.assertTrue(current)
        self.assertEqual(current[0], preview[0])
        self.assertNotIn("  ", current[0])


if __name__ == "__main__":
    unittest.main()
