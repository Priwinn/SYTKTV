"""requirements.txt declares what src/ imports."""

import ast
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

# import name -> distribution name, where they differ
DISTRIBUTIONS = {
    "PIL": "pillow",
    "PySide6": "pyside6-essentials",
    "dotenv": "python-dotenv",
    "opencc": "opencc-python-reimplemented",
    "rotary_embedding_torch": "rotary-embedding-torch",
    "win32gui": "pywin32",
    "win32process": "pywin32",
    "yaml": "pyyaml",
    "yt_dlp": "yt-dlp",
}
# torch: installed separately (CUDA wheel). PoPE_pytorch: optional.
UNDECLARED_ON_PURPOSE = {"torch", "PoPE_pytorch"}


def _normalize(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def _declared():
    text = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    return {
        _normalize(re.split(r"[=<>;\s]", line.strip(), maxsplit=1)[0])
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }


def _third_party_imports():
    local = {p.stem for p in SRC.iterdir()}
    found = set()
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module]
            else:
                continue
            found.update(name.split(".")[0] for name in names)
    return found - local - set(sys.stdlib_module_names)


class RequirementsTests(unittest.TestCase):
    def test_every_import_is_declared(self):
        declared = _declared()
        missing = sorted(
            name
            for name in _third_party_imports() - UNDECLARED_ON_PURPOSE
            if _normalize(DISTRIBUTIONS.get(name, name)) not in declared
        )
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
