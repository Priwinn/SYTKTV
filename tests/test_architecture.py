"""Architecture guardrail tests (stdlib unittest)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
for _path in (SRC, ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from scripts.check_architecture import check_file_sizes, check_layer_boundaries


class ArchitectureTests(unittest.TestCase):
    def test_hard_line_cap(self):
        failures, _warnings = check_file_sizes(soft_fatal=False)
        self.assertEqual(failures, [], "\n".join(failures))

    def test_preferred_500_cap(self):
        failures, _warnings = check_file_sizes(soft_fatal=True)
        self.assertEqual(failures, [], "\n".join(failures))

    def test_layer_boundaries(self):
        failures = check_layer_boundaries()
        self.assertEqual(failures, [], "\n".join(failures))


if __name__ == "__main__":
    unittest.main()
