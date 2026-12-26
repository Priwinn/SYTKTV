"""Gemini ASR sample rates and the fallback for nearly empty transcripts."""

import os
import sys
import tempfile
import threading
import types
import unittest
import wave
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import backend.services.preprocess  # noqa: F401  (facade for the mixin)
from backend.services.asr_config import COHERE_MODEL_2, GEMINI_TRANSCRIBE_MODEL
from backend.services.gemini_transcribe import (
    GeminiNoWordsError,
    GeminiTranscribeError,
)
from backend.services.preprocess.asr import service
from backend.services.preprocess.asr.gemini import has_too_few_words

SONG_SECONDS = 240
FULL = [{"text": "la", "start": float(i), "end": i + 0.5} for i in range(200)]
ONE = [{"text": "Woah.", "start": 5.44, "end": 5.48}]
LOCAL = [{"text": "local", "start": float(i), "end": i + 0.5} for i in range(200)]


class GeminiFallbackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.rates = []
        self.mgr = service.AsrServiceMixin()
        self.mgr._asr_lock = threading.Lock()
        self.mgr._cohere_model = object()
        self.cohere = mock.Mock(return_value=LOCAL)
        self.mgr._transcribe_cohere = self.cohere
        env = mock.patch.dict(
            os.environ, {"SYTKTV_COHERE_MODEL": GEMINI_TRANSCRIBE_MODEL}
        )
        env.start()
        self.addCleanup(env.stop)

    def _extract(self, _audio_path, tmp, rate=48000):
        self.rates.append(rate)
        path = os.path.join(tmp, "asr.wav")
        with wave.open(path, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(1)
            wav.setframerate(100)
            wav.writeframes(bytes(100 * SONG_SECONDS))
        return path

    def _run(self, replies, downloaded=True):
        with mock.patch.object(service, "extract_asr_wav", self._extract), \
                mock.patch.object(
                    service.gemini, "transcribe_with_gemini", side_effect=replies
                ), \
                mock.patch.object(
                    service.cohere, "is_downloaded", return_value=downloaded
                ):
            try:
                return self.mgr._transcribe_words(
                    types.SimpleNamespace(title="Song"), self.tmp
                )
            finally:
                self.assertEqual(os.listdir(self.tmp), [])

    def test_full_transcript_uses_one_16khz_request(self):
        self.assertEqual(self._run([FULL]), FULL)
        self.assertEqual(self.rates, [16000])
        self.cohere.assert_not_called()

    def test_single_word_is_retried_at_48khz(self):
        self.assertEqual(self._run([ONE, FULL]), FULL)
        self.assertEqual(self.rates, [16000, 48000])
        self.cohere.assert_not_called()

    def test_no_words_is_retried_too(self):
        self.assertEqual(self._run([GeminiNoWordsError("none"), FULL]), FULL)

    def test_cohere_after_both_rates_fail_and_is_unloaded(self):
        for second in (ONE, GeminiTranscribeError("HTTP 503")):
            with self.subTest(second=second):
                self.mgr._cohere_model = object()
                self.assertEqual(self._run([ONE, second]), LOCAL)
                self.assertEqual(self.cohere.call_args.args[1], COHERE_MODEL_2)
                self.assertIsNone(self.mgr._cohere_model)

    def test_cohere_is_never_downloaded_as_a_fallback(self):
        with self.assertRaises(RuntimeError):
            self._run([ONE, ONE], downloaded=False)
        self.cohere.assert_not_called()

    def test_failed_request_does_not_fall_back(self):
        with self.assertRaises(GeminiTranscribeError):
            self._run([GeminiTranscribeError("Gemini API key not configured")])
        self.assertEqual(self.rates, [16000])
        self.cohere.assert_not_called()

    def test_selected_cohere_still_gets_48khz(self):
        with mock.patch.dict(os.environ, {"SYTKTV_COHERE_MODEL": COHERE_MODEL_2}):
            self.assertEqual(self._run([]), LOCAL)
        self.assertEqual(self.rates, [48000])

    def test_too_few_words_depends_on_length(self):
        self.assertTrue(has_too_few_words(ONE, 272))
        self.assertTrue(has_too_few_words([], 5))
        self.assertFalse(has_too_few_words(ONE, 5))
        self.assertFalse(has_too_few_words(FULL[:140], 190))


if __name__ == "__main__":
    unittest.main()
