"""Tests for LLM model priority and title/language parse transport (unittest)."""

import json
import os
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
for _path in (SRC, ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from backend.lyrics import gemini_quota as gq
from backend.services import lyrics_llm as llm
from models import Track


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self._payload).encode("utf-8")


class LlmModelTests(unittest.TestCase):
    def test_correction_chain_priority(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SYTKTV_LLM_CORRECT_MODEL", None)
            os.environ.pop("SYTKTV_LLM_CORRECT_MODELS", None)
            os.environ.pop("SYTKTV_LLM_MODEL", None)
            self.assertEqual(
                llm._llm_correction_models(),
                [
                    "gemini-helium",
                    "gemini-4-hydrogen",
                    "gemini-3.8-flash",
                    "gemini-3.6-flash",
                    "gemini-3.5-flash-lite",
                ],
            )
            self.assertEqual(
                llm._llm_correction_models(with_reference=True),
                [
                    "gemini-3.5-flash-lite",
                    "gemini-3.6-flash",
                    "gemini-3.8-flash",
                    "gemini-4-hydrogen",
                ],
            )

    def test_legacy_default_ignored(self):
        for legacy in ("gemini-3.5-flash", "gemini-4-hydrogen"):
            with mock.patch.dict(
                os.environ, {"SYTKTV_LLM_CORRECT_MODEL": legacy}
            ):
                self.assertEqual(llm._llm_correction_models()[0], "gemini-helium")

    def test_parse_uses_flash_lite_only(self):
        seen = []

        def fake_urlopen(req, timeout=None):
            seen.append(req.full_url)
            return _FakeResponse({
                "candidates": [{"content": {"parts": [
                    {"text": '{"artist":"A","title":"T","language":"en"}'}
                ]}}]
            })

        track = Track(title="x", artist="y", platform="youtube", url="", duration=1.0)
        with mock.patch.object(llm.urllib.request, "urlopen", side_effect=fake_urlopen):
            with mock.patch.dict(os.environ, {"SYTKTV_GEMINI_API_KEY": "dummy"}):
                out = llm._llm_parse(track)
        self.assertEqual(out, {"artist": "A", "title": "T", "language": "en"})
        self.assertEqual(len(seen), 1)
        self.assertIn("gemini-3.5-flash-lite:generateContent", seen[0])

    def test_correction_fallback_order(self):
        seen = []

        class OkResponse(_FakeResponse):
            pass

        def fake_urlopen(req, timeout=None):
            url = req.full_url
            seen.append(url)
            if "gemini-3.8-flash" in url:
                return OkResponse({"candidates": [{"content": {"parts": [
                    {"text": '{"lines":[]}'}
                ]}}]})
            raise urllib.error.HTTPError(url, 503, "Unavailable", None, None)

        with mock.patch.object(llm.urllib.request, "urlopen", side_effect=fake_urlopen):
            with mock.patch.dict(os.environ, {"SYTKTV_GEMINI_API_KEY": "dummy"}):
                with mock.patch.object(gq, "_QUOTA_TRACKER", gq._ModelQuotaTracker(state_path="")):
                    model, text = llm._gemini_json_generate("test")
        self.assertEqual(model, "gemini-3.8-flash")
        self.assertTrue(text)
        self.assertIn("gemini-helium", seen[0])


if __name__ == "__main__":
    unittest.main()
