"""Tests for repairing collapsed Gemini ASR timing using the LRC reference."""

import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
for _path in (SRC, ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from backend.lyrics.asr_repair import repair_collapsed_asr_timing
from backend.lyrics.correction import _llm_correct_asr_words
from backend.services.gemini_transcribe import _has_collapsed_timing


def _collapsed_fixture():
    ref = [
        {"start": 10.0, "end": 20.0, "text": "\u7b2c\u4e00\u53e5\u6b4c\u8bcd\u554a"},
        {"start": 20.0, "end": 25.0, "text": "\u7b2c\u4e8c\u53e5\u6b4c\u8bcd\u554a\u554a"},
        {"start": 25.0, "end": 30.0, "text": "\u7b2c\u4e09\u53e5\u6b4c\u8bcd\u554a\u554a"},
        {"start": 30.0, "end": 35.0, "text": "\u4e0b\u4e00\u53e5\u5f00\u59cb"},
    ]
    words = [
        {"text": "\u7b2c", "start": 11.0, "end": 11.5},
        {"text": "\u4e00", "start": 11.5, "end": 12.0},
    ]
    block = (
        "\u7b2c\u4e8c\u53e5\u6b4c\u8bcd\u554a\u554a"
        "\u7b2c\u4e09\u53e5\u6b4c\u8bcd\u554a\u554a"
    )
    for ch in block:
        idx = len(words)
        words.append({
            "text": ch,
            "start": 20.5 + idx * 0.04,
            "end": 20.5 + (idx + 1) * 0.04,
        })
    words.append({"text": "\u4e0b", "start": 31.0, "end": 31.5})
    return ref, words


class AsrRepairTests(unittest.TestCase):
    def test_repair_collapsed_block_from_reference(self):
        ref, words = _collapsed_fixture()
        self.assertTrue(_has_collapsed_timing(words))
        repaired = repair_collapsed_asr_timing(words, ref)
        self.assertIsNotNone(repaired)
        self.assertFalse(_has_collapsed_timing(repaired))
        starts = [w["start"] for w in repaired if w["text"] in (
            "\u4e8c", "\u4e09"
        )]
        self.assertGreaterEqual(min(starts), 20.9)
        self.assertLessEqual(max(starts), 31.1)
        self.assertIsNone(repair_collapsed_asr_timing(words, None))

    def test_llm_correction_repairs_collapsed_timing_from_lrc_reference(self):
        ref, words = _collapsed_fixture()
        captured = {}

        def fake_generate(prompt, **kwargs):
            captured["prompt"] = prompt
            lines = prompt.splitlines()
            marker = next(
                i for i, ln in enumerate(lines)
                if ln.startswith("Noisy ASR transcript lines")
            )
            inp = json.loads(lines[marker + 1])
            out = [
                {"source_ids": [item["id"]], "text": item["text"]}
                for item in inp
            ]
            return "fake-model", json.dumps({"lines": out})

        track = types.SimpleNamespace(
            title="Song", artist="Artist", duration=35.0
        )
        with tempfile.TemporaryDirectory() as tmp:
            with open(
                os.path.join(tmp, "lines_lrc.json"), "w", encoding="utf-8"
            ) as fh:
                json.dump(ref, fh, ensure_ascii=False)
            with mock.patch(
                "backend.lyrics.gemini_client._gemini_json_generate",
                side_effect=fake_generate,
            ):
                result = _llm_correct_asr_words(
                    track,
                    words,
                    enabled=True,
                    use_lrc=True,
                    lrc_text="\n".join(item["text"] for item in ref),
                    use_audio=False,
                    models=["fake-model"],
                    tmp_dir=tmp,
                    language_override="zh",
                )
        self.assertIsNotNone(result)
        corrected_words, structured_lines = result
        self.assertFalse(_has_collapsed_timing(corrected_words))
        self.assertTrue(structured_lines)
        block_times = [
            w["start"] for w in corrected_words
            if w.get("text") in ("\u4e8c", "\u4e09")
        ]
        self.assertTrue(block_times)
        self.assertGreaterEqual(min(block_times), 20.9)
        self.assertLessEqual(max(block_times), 31.1)


if __name__ == "__main__":
    unittest.main()
