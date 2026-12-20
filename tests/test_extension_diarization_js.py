"""Run the browser extension's Node-based diarization/correction tests."""

import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "node is required for browser extension JS tests")
class ExtensionDiarizationJsTests(unittest.TestCase):
    def test_extension_diarization_and_correction(self):
        script = ROOT / "tests" / "extension_diarization.test.js"
        proc = subprocess.run(
            [NODE, str(script), str(ROOT / "extension")],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if proc.returncode != 0:
            self.fail(
                "extension JS tests failed:\n"
                + (proc.stdout or "")
                + "\n"
                + (proc.stderr or "")
            )


if __name__ == "__main__":
    unittest.main()
