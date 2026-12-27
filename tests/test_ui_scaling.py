"""UI scale adapts to the target screen's logical resolution."""

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
for _path in (SRC, ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from PySide6.QtCore import QRect
from PySide6.QtWidgets import QApplication

from ui.qt import theme


class _FakeScreen:
    def __init__(self, width, height):
        self._geo = QRect(0, 0, width, height)

    def availableGeometry(self):
        return self._geo


class UiScalingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._old_scale = theme.UI_SCALE

    def tearDown(self):
        theme._set_ui_scale(self._old_scale)

    def test_reference_screen_keeps_tuned_scale(self):
        self.assertAlmostEqual(theme._scale_for_geometry(2048, 1104), 1.5, places=3)

    def test_smaller_screen_shrinks_and_larger_screen_grows(self):
        small = theme._scale_for_geometry(1366, 728)
        large = theme._scale_for_geometry(2560, 1400)
        self.assertLess(small, 1.2)
        self.assertGreater(large, 1.8)
        self.assertGreater(large, small)

    def test_apply_screen_scale_updates_sizing_helpers(self):
        scale = theme.apply_ui_scale_for_screen(_FakeScreen(1366, 728))
        self.assertLess(scale, 1.2)
        self.assertEqual(theme.UI_SCALE, scale)
        self.assertEqual(theme._s(100), int(100 * scale + 0.5))
        self.assertEqual(theme._ui_scale(), scale)

    def test_widgets_use_scale_at_construction(self):
        scale = theme.apply_ui_scale_for_screen(_FakeScreen(1366, 728))
        from ui.qt.widgets.latest_additions import LatestAdditionsView
        from ui.qt.widgets.queue_view import QueueView

        view = QueueView(SimpleNamespace(player=None))
        latest = LatestAdditionsView()
        self.addCleanup(view.deleteLater)
        self.addCleanup(latest.deleteLater)
        self.assertEqual(view.ROW_H, theme._s(34))
        self.assertEqual(view.HEADER_H, theme._s(32))
        self.assertEqual(latest.ROW_H, theme._s(34))
        self.assertNotEqual(view.ROW_H, int(34 * 1.5 + 0.5))
        self.assertGreater(scale, theme._MIN_UI_SCALE)

    def test_title_fonts_name_a_chinese_font(self):
        from ui.qt.widgets.latest_additions import LatestAdditionsView
        from ui.qt.widgets.queue_view import QueueView
        from ui.qt.widgets.scrolling_line import ScrollingLine

        view = QueueView(SimpleNamespace(player=None))
        latest = LatestAdditionsView()
        line = ScrollingLine("Playing:", theme.FG)
        for widget in (view, latest, line):
            self.addCleanup(widget.deleteLater)
        for font in (view._row_font, view._row_font_bold, latest._row_font, line._font):
            self.assertEqual(font.families(), ["Segoe UI", "Microsoft YaHei UI"])
        self.assertIn('font-family: "Segoe UI", "Microsoft YaHei UI";', theme._build_qss())


if __name__ == "__main__":
    unittest.main()
