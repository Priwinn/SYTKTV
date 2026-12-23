"""Tests for LLM model priority and title/language parse transport (unittest)."""

import http.client
import json
import os
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
for _path in (SRC, ROOT, ROOT / "tests"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import quota_guard  # noqa: F401  (no writes to the real quota file)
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
        """An old default that was auto-saved (no user marker) is ignored."""
        for legacy in ("gemini-3.5-flash", "gemini-4-hydrogen"):
            with mock.patch.dict(
                os.environ, {"SYTKTV_LLM_CORRECT_MODEL": legacy}
            ):
                os.environ.pop("SYTKTV_LLM_CORRECT_MODEL_USER", None)
                self.assertEqual(llm._llm_correction_models()[0], "gemini-helium")

    def test_user_typed_model_is_honoured(self):
        for typed in ("gemini-3.5-flash", "gemini-4-hydrogen"):
            with mock.patch.dict(os.environ, {
                "SYTKTV_LLM_CORRECT_MODEL": typed,
                "SYTKTV_LLM_CORRECT_MODEL_USER": "1",
            }):
                self.assertEqual(llm._llm_correction_models()[0], typed)

    def test_settings_mark_a_typed_model(self):
        from backend.core.settings import SettingsMixin

        with mock.patch.dict(os.environ, {}):
            player = SettingsMixin()
            player.set_llm_correct_model("gemini-4-hydrogen")
            self.assertEqual(os.environ["SYTKTV_LLM_CORRECT_MODEL_USER"], "1")
            self.assertEqual(llm._llm_correction_models()[0], "gemini-4-hydrogen")
            player.set_llm_correct_model("")
            self.assertEqual(os.environ["SYTKTV_LLM_CORRECT_MODEL_USER"], "")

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
                with mock.patch.object(gq, "_QUOTA_TRACKER", gq._ModelQuotaTracker(state_path="")):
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


class TranscribeRetryTests(unittest.TestCase):
    def test_timeouts_and_resets_are_retried(self):
        from backend.services import gemini_transcribe as gt

        for error in (TimeoutError("read"), ConnectionResetError("reset"),
                      http.client.IncompleteRead(b"")):
            with mock.patch.object(
                gt.urllib.request, "urlopen",
                side_effect=[error, _FakeResponse({"ok": 1})],
            ), mock.patch.object(gt, "_backoff_sleep"):
                out = gt._urlopen_json("http://x", None, {}, "GET", 1, 2)
            self.assertEqual(out, {"ok": 1})
        with mock.patch.object(gt.urllib.request, "urlopen", side_effect=TimeoutError), \
             mock.patch.object(gt, "_backoff_sleep"):
            with self.assertRaises(gt.GeminiTranscribeError):
                gt._urlopen_json("http://x", None, {}, "GET", 1, 1)


class QuotaGuardTests(unittest.TestCase):
    def test_real_quota_file_is_not_writable(self):
        with self.assertRaises(AssertionError):
            gq._ModelQuotaTracker()._save_locked()


if __name__ == "__main__":
    unittest.main()
