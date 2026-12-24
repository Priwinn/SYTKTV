"""Printing never fails when Windows gives redirected output the ANSI code page."""

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from backend.platform.console import make_output_safe

CODE = """
import sys
from backend.platform.console import make_output_safe
make_output_safe()
print("\\u25b6 \\u6b4c")
print("\\U0001f3b6", file=sys.stderr)
"""


class RedirectedOutputTests(unittest.TestCase):
    def test_emoji_and_chinese_in_an_ansi_pipe(self):
        env = {**os.environ, "PYTHONPATH": str(SRC),
               "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}
        proc = subprocess.run([sys.executable, "-c", CODE], env=env, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.decode("utf-8").strip(), "\u25b6 \u6b4c")
        self.assertEqual(proc.stderr.decode("utf-8").strip(), "\U0001f3b6")

    def test_no_console_at_all(self):
        with mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
            make_output_safe()


if __name__ == "__main__":
    unittest.main()
