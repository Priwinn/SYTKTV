"""Unit tests for pure config/domain helpers (stdlib unittest)."""

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
for _path in (SRC, ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from models import Track
from backend.services.cohere_config import (
    ASR_MODEL_DEFAULT,
    COHERE_MODEL_2,
    COHERE_MODEL_NANO,
    GEMINI_TRANSCRIBE_MODEL,
    cohere_model_label,
    normalize_cohere_model,
)
from backend.services.separator_config import (
    SEP_PRESET_BEST3,
    SEP_PRESET_BEST2,
    SEP_PRESET_SINGLE,
    normalize_separator_preset,
    separator_preset_weights,
)
from ui.window_utils import _latest_queue_tracks


class ConfigTests(unittest.TestCase):
    def test_asr_models(self):
        self.assertEqual(normalize_cohere_model(""), ASR_MODEL_DEFAULT)
        self.assertEqual(normalize_cohere_model("Cohere 2"), COHERE_MODEL_2)
        self.assertEqual(normalize_cohere_model("Cohere 2 Nano"), COHERE_MODEL_NANO)
        self.assertEqual(
            normalize_cohere_model("Gemini Transcribe 1"),
            GEMINI_TRANSCRIBE_MODEL,
        )
        self.assertEqual(cohere_model_label(GEMINI_TRANSCRIBE_MODEL), "Gemini Transcribe 1")

    def test_separator_presets(self):
        self.assertEqual(normalize_separator_preset("best3"), SEP_PRESET_BEST3)
        self.assertEqual(normalize_separator_preset("2-model (best)"), SEP_PRESET_BEST2)
        self.assertEqual(normalize_separator_preset("Single (best)"), SEP_PRESET_SINGLE)
        weights = dict(separator_preset_weights(SEP_PRESET_BEST3))
        self.assertAlmostEqual(sum(weights.values()), 1.0)
        self.assertEqual(weights["anvuew"], 0.625)

    def test_latest_queue_tracks_uses_added_order(self):
        tracks = []
        for i, seq in enumerate([1, 4, 2, 3]):
            t = Track(title=f"t{i}", artist="a", platform="youtube", url=f"u{i}")
            t.queue_added_seq = seq
            tracks.append(t)
        latest = _latest_queue_tracks(tracks, 3)
        self.assertEqual([t.title for t in latest], ["t1", "t3", "t2"])


if __name__ == "__main__":
    unittest.main()
