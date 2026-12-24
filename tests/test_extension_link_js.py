"""Run the browser extension's Node tests for the app link."""

import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "node is required for browser extension JS tests")
class ExtensionLinkJsTests(unittest.TestCase):
    def _run(self, name):
        proc = subprocess.run(
            [NODE, str(ROOT / "tests" / name), str(ROOT / "extension")],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if proc.returncode != 0:
            self.fail(f"{name} failed:\n{proc.stdout}\n{proc.stderr}")

    def test_service_worker(self):
        self._run("extension_link.test.js")

    def test_content_script(self):
        self._run("extension_content_link.test.js")


if __name__ == "__main__":
    unittest.main()
