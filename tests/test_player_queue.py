"""Tests for player queue command methods and domain contracts (unittest)."""

import sys
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
for _path in (SRC, ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from backend.domain.models import Track, TranscriptLine, WordTimestamp
from backend.player_core import RandomPlayer


def _track(name):
    return Track(title=name, artist="artist", platform="youtube", url=f"u:{name}")


class QueueCommandTests(unittest.TestCase):
    def setUp(self):
        p = RandomPlayer.__new__(RandomPlayer)
        p._queue = [_track("a"), _track("b"), _track("c"), _track("d")]
        p._playlist_lock = threading.Lock()
        p.update_menu_file = lambda: None
        self.p = p

    def test_move_track(self):
        self.assertTrue(self.p.move_track(0, 2))
        self.assertEqual([t.title for t in self.p._queue], ["b", "c", "a", "d"])
        self.assertTrue(self.p.move_track(1, None))
        self.assertEqual([t.title for t in self.p._queue], ["b", "a", "d", "c"])
        self.assertFalse(self.p.move_track(99, 0))

    def test_move_track_to_next(self):
        self.assertTrue(self.p.move_track_to_next(2))
        self.assertEqual([t.title for t in self.p._queue], ["c", "a", "b", "d"])
        self.assertFalse(self.p.move_track_to_next(99))

    def test_domain_typed_dicts(self):
        word: WordTimestamp = {"text": "hi", "start": 0.0, "end": 0.2}
        line: TranscriptLine = {"start": 0.0, "end": 0.2, "text": "hi", "words": [word]}
        self.assertEqual(line["words"][0]["text"], "hi")


if __name__ == "__main__":
    unittest.main()
