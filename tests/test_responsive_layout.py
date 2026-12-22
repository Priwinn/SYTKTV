"""Offscreen responsive portrait/landscape layout tests."""

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
for _path in (SRC, ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from PySide6.QtWidgets import QApplication

from ui.qt.menu import Menu


class _FakePlayer:
    def get_system_volume(self):
        return 0.5

    def get_vr_mix_controller(self):
        return None

    def list_vr_output_devices(self):
        return []

    def resolve_vr_output_index(self):
        return None

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


class ResponsiveLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.menu = Menu(_FakePlayer())
        self.menu._build_ui()
        self.win = self.menu.window
        self.win.setMinimumSize(100, 100)

    def tearDown(self):
        try:
            self.win.hide()
            self.win.deleteLater()
        except Exception:
            pass
        self.app.processEvents()

    def _resize(self, width, height):
        self.win.resize(width, height)
        self.app.processEvents()

    def test_landscape_splits_queue_and_latest_into_right_column(self):
        self.win.resize(1200, 900)
        self.win.show()
        self.app.processEvents()
        m = self.menu

        self.assertTrue(m._layout_landscape)
        self.assertTrue(m._right_panel.isVisible())
        self.assertGreaterEqual(m._right_layout.indexOf(m._table_card), 0)
        self.assertGreaterEqual(m._right_layout.indexOf(m._latest_card), 0)
        self.assertEqual(m._left_layout.indexOf(m._table_card), -1)
        self.assertEqual(m._left_layout.indexOf(m._latest_card), -1)
        for widget in (
            m._transport_card, m._lyrics_card, m._advanced_card,
            m._legend_widget,
        ):
            self.assertGreaterEqual(m._left_layout.indexOf(widget), 0)

        left_geo = m._left_panel.geometry()
        right_geo = m._right_panel.geometry()
        self.assertGreater(right_geo.left(), left_geo.right())
        self.assertGreater(right_geo.width(), 400)

    def test_portrait_restores_single_stacked_column(self):
        self.win.resize(1200, 900)
        self.win.show()
        self.app.processEvents()
        self.assertTrue(self.menu._layout_landscape)

        self._resize(900, 1400)
        m = self.menu

        self.assertFalse(m._layout_landscape)
        self.assertFalse(m._right_panel.isVisible())
        self.assertEqual(m._right_layout.count(), 0)
        order = [
            m._transport_card, m._lyrics_card, m._advanced_card,
            m._qr_widget, m._legend_widget, m._table_card, m._latest_card,
        ]
        indices = [m._left_layout.indexOf(widget) for widget in order]
        self.assertTrue(all(i >= 0 for i in indices))
        self.assertEqual(indices, sorted(indices))
        self.assertEqual(indices[-1], max(indices))

    def test_resize_switches_orientation_with_hysteresis(self):
        self.win.resize(1200, 900)
        self.win.show()
        self.app.processEvents()
        self.assertTrue(self.menu._layout_landscape)

        self._resize(1100, 1000)
        self.assertTrue(self.menu._layout_landscape)
        self._resize(1099, 1000)
        self.assertFalse(self.menu._layout_landscape)
        self._resize(1200, 900)
        self.assertTrue(self.menu._layout_landscape)
        # Existing card widgets are repositioned, not rebuilt.
        self.assertGreaterEqual(
            self.menu._right_layout.indexOf(self.menu._table_card), 0
        )

    def test_layout_syncs_when_window_is_shown_after_resize(self):
        self.win.resize(1200, 900)
        self.win.show()
        self.app.processEvents()
        self.assertTrue(self.menu._layout_landscape)
        self.assertTrue(self.menu._right_panel.isVisible())


if __name__ == "__main__":
    unittest.main()
