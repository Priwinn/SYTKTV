"""Tests for swapping UI and playing display roles."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
for _path in (SRC, ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from ui.qt.screen_roles import ScreenRolesMixin


class ScreenRoleTests(unittest.TestCase):
    def setUp(self):
        self.primary = SimpleNamespace(name="primary")
        self.secondary = SimpleNamespace(name="secondary")
        self.screens = [self.primary, self.secondary]

    def test_default_playing_primary_ui_secondary(self):
        self.assertIs(
            ScreenRolesMixin._pick_playing_screen(
                self.screens, self.primary, swapped=False
            ),
            self.primary,
        )
        self.assertIs(
            ScreenRolesMixin._pick_target_screen(
                self.screens, self.primary, swapped=False
            ),
            self.secondary,
        )

    def test_swapped_playing_secondary_ui_primary(self):
        self.assertIs(
            ScreenRolesMixin._pick_playing_screen(
                self.screens, self.primary, swapped=True
            ),
            self.secondary,
        )
        self.assertIs(
            ScreenRolesMixin._pick_target_screen(
                self.screens, self.primary, swapped=True
            ),
            self.primary,
        )

    def test_single_screen_falls_back_to_primary(self):
        screens = [self.primary]
        self.assertIs(
            ScreenRolesMixin._pick_playing_screen(
                screens, self.primary, swapped=True
            ),
            self.primary,
        )
        self.assertIs(
            ScreenRolesMixin._pick_target_screen(
                screens, self.primary, swapped=False
            ),
            self.primary,
        )


if __name__ == "__main__":
    unittest.main()
