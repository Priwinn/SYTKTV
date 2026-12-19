"""Live queue drag-reorder behavior test (offscreen Qt)."""

import os
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
for _path in (SRC, ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from ui.qt.widgets.queue_view import QueueView


class _Track:
    def __init__(self, name):
        self.title = name
        self.url = f"u:{name}"


class _FakePlayer:
    def __init__(self, names):
        self._queue = [_Track(name) for name in names]
        self._playlist_lock = threading.Lock()
        self.updates = 0
        self.moves = 0

    def move_track(self, from_idx, to_idx):
        with self._playlist_lock:
            if not (0 <= from_idx < len(self._queue)):
                return False
            item = self._queue.pop(from_idx)
            if to_idx is None:
                self._queue.append(item)
            else:
                insert_at = min(max(0, int(to_idx)), len(self._queue))
                self._queue.insert(insert_at, item)
        self.moves += 1
        return True

    def update_menu_file(self):
        self.updates += 1


def _rows(player):
    return [
        {
            "idx": i + 1,
            "track": track,
            "title": track.title,
            "artist": "artist",
            "adder": "",
            "cat": "yt_raw",
            "cached": False,
        }
        for i, track in enumerate(player._queue)
    ]


def _event(kind, x, y, button=Qt.LeftButton, buttons=Qt.LeftButton):
    return QMouseEvent(
        kind, QPointF(x, y), QPointF(x, y), button, buttons, Qt.NoModifier
    )


class QueueDragTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_row_reorders_live_while_mouse_moves(self):
        player = _FakePlayer(["A", "B", "C", "D"])
        view = QueueView(SimpleNamespace(player=player))
        view.resize(500, 320)
        view.set_rows(_rows(player), False)

        y0 = view.HEADER_H + view.ROW_H * 0.5
        y2 = view.HEADER_H + view.ROW_H * 2.5
        view.mousePressEvent(_event(QEvent.MouseButtonPress, 20, y0))
        view.mouseMoveEvent(
            _event(QEvent.MouseMove, 20, y2, Qt.NoButton, Qt.LeftButton)
        )
        # Already moved before release.
        self.assertEqual([t.title for t in player._queue], ["B", "C", "A", "D"])
        self.assertEqual([r["title"] for r in view.rows], ["B", "C", "A", "D"])
        self.assertEqual([r["idx"] for r in view.rows], [1, 2, 3, 4])

        view.mouseMoveEvent(
            _event(QEvent.MouseMove, 20, y0, Qt.NoButton, Qt.LeftButton)
        )
        self.assertEqual([t.title for t in player._queue], ["A", "B", "C", "D"])
        moves_before_release = player.moves
        view.mouseReleaseEvent(
            _event(QEvent.MouseButtonRelease, 20, y0, Qt.LeftButton, Qt.NoButton)
        )
        self.assertEqual([t.title for t in player._queue], ["A", "B", "C", "D"])
        self.assertFalse(view._dragging)
        # Release does not apply a duplicate move.
        self.assertEqual(player.moves, moves_before_release)

    def test_release_on_new_row_without_move_event_commits_once(self):
        player = _FakePlayer(["A", "B", "C"])
        view = QueueView(SimpleNamespace(player=player))
        view.resize(500, 320)
        view.set_rows(_rows(player), False)
        y0 = view.HEADER_H + view.ROW_H * 0.5
        y2 = view.HEADER_H + view.ROW_H * 2.5
        view.mousePressEvent(_event(QEvent.MouseButtonPress, 20, y0))
        view.mouseReleaseEvent(
            _event(QEvent.MouseButtonRelease, 20, y2, Qt.LeftButton, Qt.NoButton)
        )
        self.assertEqual([t.title for t in player._queue], ["B", "C", "A"])
        self.assertEqual([r["title"] for r in view.rows], ["B", "C", "A"])


if __name__ == "__main__":
    unittest.main()
