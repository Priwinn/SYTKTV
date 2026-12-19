"""Smoke test for romanization package public API."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
for _path in (SRC, ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from backend.services.romanization import romanize_groups


class RomanizationTests(unittest.TestCase):
    def test_hangul_and_chinese(self):
        groups = romanize_groups("안녕", "ko")
        self.assertTrue(groups)
        self.assertTrue(any(g[1] for g in groups))
        groups_zh = romanize_groups("你好", "zh")
        self.assertTrue(groups_zh)


if __name__ == "__main__":
    unittest.main()
