"""Diarization pipeline tests: Gemini labels, correction mapping, ASS rendering."""

import json
import os
import re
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

from backend.lyrics.asr_alignment import _pregroup_asr_words
from backend.lyrics.asr_line_mapping import _asr_map_corrected_lines
from backend.lyrics.correction import _llm_correct_asr_words
from backend.lyrics.correction_prompt import (
    _LLM_ASR_CORRECT_PROMPT,
    _LLM_ASR_RESPONSE_SCHEMA,
)
from backend.lyrics.render.ass import _lines_to_ass_events
from backend.lyrics.render.lines import _words_to_lines
from backend.lyrics.render.ruby import _expand_line_for_ruby, _romanized_line
from backend.lyrics.render.speakers import (
    build_speaker_themes,
    speaker_karaoke_override,
)
from backend.services.gemini_transcribe import (
    _has_collapsed_timing,
    _parse_words,
    transcribe_words,
)


class GeminiDiarizationTests(unittest.TestCase):
    def test_parse_words_keeps_speaker_labels(self):
        data = {
            "candidates": [{
                "content": {
                    "parts": [
                        {
                            "text": "Hello world",
                            "audioTranscription": {
                                "speakerLabel": "spk:0",
                                "words": [
                                    {"word": "Hello", "startOffset": "1.0s", "endOffset": "1.5s"},
                                    {"word": "world", "startOffset": "1.5s", "endOffset": "2.0s"},
                                ],
                            },
                        },
                        {
                            "text": "Hi",
                            "audioTranscription": {
                                "speakerLabel": "spk:1",
                                "words": [
                                    {"word": "Hi", "startOffset": "0.5s", "endOffset": "0.8s"},
                                ],
                            },
                        },
                    ]
                }
            }]
        }
        words = _parse_words(data)
        self.assertEqual(
            words,
            [
                {"text": "Hi", "start": 0.5, "end": 0.8, "speaker": "spk:1"},
                {"text": "Hello", "start": 1.0, "end": 1.5, "speaker": "spk:0"},
                {"text": "world", "start": 1.5, "end": 2.0, "speaker": "spk:0"},
            ],
        )

    def test_collapsed_timing_detector(self):
        collapsed = [
            {"text": f"w{i}", "start": i * 0.05, "end": i * 0.05 + 0.04}
            for i in range(12)
        ]
        normal = [
            {"text": f"w{i}", "start": i * 0.3, "end": i * 0.3 + 0.2}
            for i in range(12)
        ]
        self.assertTrue(_has_collapsed_timing(collapsed))
        self.assertFalse(_has_collapsed_timing(normal))
        self.assertFalse(_has_collapsed_timing(collapsed[:5]))

    def test_asr_wav_extraction_defaults_to_48khz(self):
        from backend.services.preprocess.asr.base import extract_asr_wav

        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            return types.SimpleNamespace(returncode=0)

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("shutil.which", return_value="ffmpeg"):
                with mock.patch(
                    "backend.services.preprocess.asr.base.subprocess.run",
                    side_effect=fake_run,
                ):
                    out = extract_asr_wav(os.path.join(tmp, "video.mp4"), tmp)
        self.assertTrue(out.endswith("asr.wav"))
        self.assertIn("48000", captured["cmd"])
        self.assertNotIn("44100", captured["cmd"])

    def test_request_enables_diarization_and_deletes_upload(self):
        calls = []
        deleted = []
        response = {
            "candidates": [{
                "content": {
                    "parts": [{
                        "text": "Hello",
                        "audioTranscription": {
                            "speakerLabel": "spk:0",
                            "words": [
                                {"word": "Hello", "startOffset": "0s", "endOffset": "1s"},
                            ],
                        },
                    }]
                }
            }]
        }

        def fake_urlopen(url, data, headers, method, timeout, retries):
            calls.append((url, json.loads(data.decode("utf-8"))))
            return response

        with tempfile.TemporaryDirectory() as tmp:
            wav = os.path.join(tmp, "audio.wav")
            with open(wav, "wb") as fh:
                fh.write(b"RIFF")
            with mock.patch("backend.services.gemini_transcribe._api_key", return_value="k"):
                with mock.patch(
                    "backend.services.gemini_transcribe._upload_audio",
                    return_value=("https://example.invalid/file", "files/abc", "audio/wav"),
                ):
                    with mock.patch(
                        "backend.services.gemini_transcribe._urlopen_json",
                        side_effect=fake_urlopen,
                    ):
                        with mock.patch(
                            "backend.services.gemini_transcribe._delete_uploaded_file",
                            side_effect=lambda name, key: deleted.append((name, key)),
                        ):
                            words = transcribe_words(
                                wav,
                                language_codes=["ko-KR", "en-US"],
                                diarization=True,
                            )
                            self.assertEqual(
                                calls[-1][1]["generationConfig"]["audioTranscriptionConfig"],
                                {
                                    "wordTimestamp": True,
                                    "diarization": True,
                                    "languageCodes": ["ko-KR", "en-US"],
                                },
                            )
                            self.assertEqual(words[0]["speaker"], "spk:0")
                            self.assertEqual(deleted, [("files/abc", "k")])

                            transcribe_words(wav, diarization=False)
                            cfg = calls[-1][1]["generationConfig"]["audioTranscriptionConfig"]
                            self.assertNotIn("diarization", cfg)


class SpeakerCorrectionTests(unittest.TestCase):
    def test_grouping_splits_on_speaker_change_and_preserves_labels(self):
        words = [
            {"text": "Hello", "start": 0.0, "end": 0.4, "speaker": "spk:0"},
            {"text": "world", "start": 0.4, "end": 0.8, "speaker": "spk:0"},
            {"text": "Hi", "start": 0.9, "end": 1.2, "speaker": "spk:1"},
            {"text": "there", "start": 1.2, "end": 1.5, "speaker": "spk:1"},
        ]
        preg = _pregroup_asr_words(words)
        self.assertEqual([line["speaker"] for line in preg], ["spk:0", "spk:1"])
        self.assertEqual(
            [w["speaker"] for w in preg[0]["words"]], ["spk:0", "spk:0"]
        )
        lines = _words_to_lines(words)
        self.assertEqual([line["speaker"] for line in lines], ["spk:0", "spk:1"])
        self.assertEqual([w["speaker"] for w in lines[1]["words"]], ["spk:1", "spk:1"])

    def test_aligned_and_restored_lines_preserve_speakers(self):
        words = [
            {"text": "helo", "start": 0.0, "end": 0.5, "speaker": "spk:0"},
            {"text": "world", "start": 0.5, "end": 1.0, "speaker": "spk:0"},
            {"text": "good", "start": 1.2, "end": 1.6, "speaker": "spk:1"},
            {"text": "night", "start": 1.6, "end": 2.0, "speaker": "spk:1"},
        ]
        input_lines = _pregroup_asr_words(words)
        corrected_lines = [
            # Fuzzy fix + an inserted token; speaker omitted by the LLM.
            {"source_ids": [0], "text": "hello big world"},
            {"source_ids": [1], "text": "good night", "speaker": "spk:1"},
            # Restored line with a valid speaker.
            {"source_ids": [], "start": 2.1, "end": 2.6, "text": "encore", "speaker": "spk:1"},
            # Restored line with an unknown speaker falls back to a neighbour.
            {"source_ids": [], "start": 2.7, "end": 3.0, "text": "again", "speaker": "spk:99"},
        ]
        flat_words, lines = _asr_map_corrected_lines(
            corrected_lines,
            input_lines,
            words,
            4.0,
            "en",
            speaker_genders={"spk:0": "male", "spk:1": "female", "spk:99": "female"},
        )
        self.assertEqual(
            [w["speaker"] for w in flat_words],
            ["spk:0", "spk:0", "spk:0", "spk:1", "spk:1", "spk:1", "spk:1"],
        )
        self.assertEqual([line["speaker"] for line in lines], ["spk:0", "spk:1", "spk:1", "spk:1"])
        self.assertEqual(
            [line.get("speaker_gender") for line in lines],
            ["male", "female", "female", "female"],
        )
        for line in lines:
            self.assertTrue(all(w.get("speaker") == line["speaker"] for w in line["words"]))

    def test_llm_correction_end_to_end_preserves_speakers_in_prompt(self):
        words = [
            {"text": "helo", "start": 0.0, "end": 0.5, "speaker": "spk:0"},
            {"text": "world", "start": 0.5, "end": 1.0, "speaker": "spk:0"},
            {"text": "hi", "start": 1.2, "end": 1.5, "speaker": "spk:1"},
        ]
        fake_result = {
            "speaker_genders": [
                {"speaker": "spk:0", "gender": "M"},
                {"speaker": "spk:1", "gender": "woman"},
            ],
            "lines": [
                {"source_ids": [0], "text": "hello world", "speaker": "spk:0"},
                {"source_ids": [1], "text": "hi", "speaker": "spk:1"},
            ],
        }
        seen = {}

        def fake_generate(prompt, **kwargs):
            seen["prompt"] = prompt
            seen["schema"] = kwargs.get("response_schema")
            return "fake-model", json.dumps(fake_result)

        track = types.SimpleNamespace(title="Song", artist="Artist", duration=3.0)
        with mock.patch(
            "backend.lyrics.gemini_client._gemini_json_generate",
            side_effect=fake_generate,
        ):
            result = _llm_correct_asr_words(
                track,
                words,
                enabled=True,
                use_lrc=False,
                use_cc=False,
                use_audio=False,
                models=["fake-model"],
                return_details=True,
                language_override="en",
            )
        self.assertIsNotNone(result)
        corrected_words, structured_lines, meta = result
        self.assertIn('"speaker": "spk:0"', seen["prompt"])
        self.assertIn('"speaker": "spk:1"', seen["prompt"])
        self.assertIn('"speaker_genders"', seen["prompt"])
        self.assertEqual(seen["schema"], _LLM_ASR_RESPONSE_SCHEMA)
        self.assertIn("speaker", _LLM_ASR_RESPONSE_SCHEMA["properties"]["lines"]["items"]["properties"])
        self.assertIn("speaker_genders", _LLM_ASR_RESPONSE_SCHEMA["properties"])
        self.assertIn("Speaker diarization labels", _LLM_ASR_CORRECT_PROMPT)
        self.assertIn("educated guess of each speaker's gender", _LLM_ASR_CORRECT_PROMPT)
        self.assertEqual([w["speaker"] for w in corrected_words], ["spk:0", "spk:0", "spk:1"])
        self.assertEqual([line["speaker"] for line in structured_lines], ["spk:0", "spk:1"])
        self.assertEqual(
            [line.get("speaker_gender") for line in structured_lines],
            ["male", "female"],
        )
        self.assertEqual(meta.get("speaker_genders"), {"spk:0": "male", "spk:1": "female"})

class SpeakerRenderTests(unittest.TestCase):
    def test_speaker_palette_and_per_word_colors(self):
        line = {
            "start": 0.0,
            "end": 2.0,
            "text": "Hello world",
            "words": [
                {"text": "Hello", "start": 0.0, "end": 1.0, "speaker": "spk:0"},
                {"text": "world", "start": 1.0, "end": 2.0, "speaker": "spk:1"},
            ],
        }
        themes = build_speaker_themes([line])
        t0, t1 = themes["spk:0"], themes["spk:1"]
        self.assertNotEqual(t0["ass_highlight"], t1["ass_highlight"])
        self.assertNotEqual(t0["ass_base"], t1["ass_base"])
        self.assertNotEqual(t0["ass_border"], t1["ass_border"])
        events = _lines_to_ass_events([line], 1)
        self.assertEqual(len(events), 1)
        text = events[0][2]
        self.assertIn("\\kf100", text)
        self.assertIn(speaker_karaoke_override(t0), text)
        self.assertIn(speaker_karaoke_override(t1), text)

    def test_simultaneous_overlap_renders_both_highlights_in_separate_lanes(self):
        lines = [
            {
                "start": 0.0,
                "end": 2.0,
                "text": "Hello",
                "speaker": "spk:0",
                "words": [{"text": "Hello", "start": 0.0, "end": 2.0, "speaker": "spk:0"}],
            },
            {
                "start": 0.5,
                "end": 2.2,
                "text": "World",
                "speaker": "spk:1",
                "words": [{"text": "World", "start": 0.5, "end": 2.2, "speaker": "spk:1"}],
            },
        ]
        events = _lines_to_ass_events(lines, 1)
        hello = next(ev for ev in events if "Hello" in ev[2])
        world = next(ev for ev in events if "World" in ev[2])
        self.assertAlmostEqual(hello[0], 0.0)
        self.assertAlmostEqual(hello[1], 2.0)
        self.assertAlmostEqual(world[0], 0.5)
        self.assertAlmostEqual(world[1], 2.2)
        self.assertIn("\\kf200", hello[2])
        self.assertIn("\\kf170", world[2])
        y_hello = int(re.search(r"\\pos\(\d+,(\d+)\)", hello[2]).group(1))
        y_world = int(re.search(r"\\pos\(\d+,(\d+)\)", world[2]).group(1))
        self.assertNotEqual(y_hello, y_world)
        themes = build_speaker_themes(lines)
        self.assertIn(speaker_karaoke_override(themes["spk:0"]), hello[2])
        self.assertIn(speaker_karaoke_override(themes["spk:1"]), world[2])

    def test_ruby_and_romanization_preserve_speaker_metadata(self):
        line = {
            "start": 0.0,
            "end": 2.0,
            "text": "Hello world",
            "speaker": "spk:0",
            "speaker_gender": "male",
            "words": [
                {"text": "Hello", "start": 0.0, "end": 1.0, "speaker": "spk:0"},
                {"text": "world", "start": 1.0, "end": 2.0, "speaker": "spk:0"},
            ],
        }
        expanded, _spans = _expand_line_for_ruby(line)
        self.assertEqual(expanded["speaker"], "spk:0")
        self.assertEqual(expanded["speaker_gender"], "male")
        self.assertEqual([w["speaker"] for w in expanded["words"]], ["spk:0", "spk:0"])
        roman = _romanized_line(line)
        self.assertEqual(roman["speaker"], "spk:0")
        self.assertEqual(roman["speaker_gender"], "male")
        self.assertEqual([w["speaker"] for w in roman["words"]], ["spk:0", "spk:0"])

    def test_gender_palette_blue_male_red_female(self):
        blue = "#5AA9FF"
        red = "#FF5252"
        lines = [
            {"start": 0.0, "end": 1.0, "text": "a", "speaker": "spk:0",
             "speaker_gender": "female", "words": None},
            {"start": 1.0, "end": 2.0, "text": "b", "speaker": "spk:1",
             "speaker_gender": "male", "words": None},
        ]
        themes = build_speaker_themes(lines)
        self.assertEqual(themes["spk:0"]["highlight"], red)
        self.assertEqual(themes["spk:1"]["highlight"], blue)
        self.assertEqual(build_speaker_themes([lines[0]])["spk:0"]["highlight"], red)
        self.assertEqual(build_speaker_themes([lines[1]])["spk:1"]["highlight"], blue)

    def test_same_gender_pair_gets_blue_and_red_only(self):
        blue = "#5AA9FF"
        red = "#FF5252"
        pair_colors = set()
        for gender in ("male", "female"):
            lines = [
                {"start": 0.0, "end": 1.0, "text": "a", "speaker": "spk:0",
                 "speaker_gender": gender, "words": None},
                {"start": 1.0, "end": 2.0, "text": "b", "speaker": "spk:1",
                 "speaker_gender": gender, "words": None},
            ]
            themes = build_speaker_themes(lines)
            colors = {themes["spk:0"]["highlight"], themes["spk:1"]["highlight"]}
            self.assertEqual(colors, {blue, red})
            pair_colors |= colors
        self.assertEqual(pair_colors, {blue, red})

    def test_three_speakers_use_blue_red_then_extra_colors(self):
        blue = "#5AA9FF"
        red = "#FF5252"
        lines = [
            {"start": 0.0, "end": 1.0, "text": "a", "speaker": "spk:0",
             "speaker_gender": "male", "words": None},
            {"start": 1.0, "end": 2.0, "text": "b", "speaker": "spk:1",
             "speaker_gender": "female", "words": None},
            {"start": 2.0, "end": 3.0, "text": "c", "speaker": "spk:2",
             "speaker_gender": "male", "words": None},
        ]
        themes = build_speaker_themes(lines)
        self.assertEqual(themes["spk:0"]["highlight"], blue)
        self.assertEqual(themes["spk:1"]["highlight"], red)
        third = themes["spk:2"]["highlight"]
        self.assertNotIn(third, {blue, red})
        self.assertNotEqual(themes["spk:2"]["highlight"], themes["spk:0"]["highlight"])
        self.assertNotEqual(themes["spk:2"]["highlight"], themes["spk:1"]["highlight"])

        all_male = [
            {**line, "speaker_gender": "male"}
            for line in lines
        ]
        themes = build_speaker_themes(all_male)
        self.assertEqual(themes["spk:0"]["highlight"], blue)
        self.assertEqual(themes["spk:1"]["highlight"], red)
        self.assertNotIn(themes["spk:2"]["highlight"], {blue, red})

    def test_main_speaker_by_line_count_gets_primary_color_not_order(self):
        blue = "#5AA9FF"
        red = "#FF5252"
        # spk:0 appears first but spk:1 has more lyric lines.
        lines = [
            {"start": 0.0, "end": 1.0, "text": "short", "speaker": "spk:0",
             "speaker_gender": "male", "words": None},
            {"start": 1.0, "end": 2.0, "text": "one", "speaker": "spk:1",
             "speaker_gender": "male", "words": None},
            {"start": 2.0, "end": 3.0, "text": "two", "speaker": "spk:1",
             "speaker_gender": "male", "words": None},
        ]
        themes = build_speaker_themes(lines)
        self.assertEqual(themes["spk:1"]["highlight"], blue)
        self.assertEqual(themes["spk:0"]["highlight"], red)

    def test_main_speaker_by_char_count_tiebreak(self):
        blue = "#5AA9FF"
        red = "#FF5252"
        # Equal line counts: spk:1 has more non-whitespace characters.
        lines = [
            {"start": 0.0, "end": 1.0, "text": "la", "speaker": "spk:0",
             "speaker_gender": "female", "words": None},
            {"start": 1.0, "end": 2.0, "text": "much longer line", "speaker": "spk:1",
             "speaker_gender": "female", "words": None},
        ]
        themes = build_speaker_themes(lines)
        self.assertEqual(themes["spk:1"]["highlight"], red)
        self.assertEqual(themes["spk:0"]["highlight"], blue)

    def test_main_speakers_get_blue_red_when_extra_speakers_exist(self):
        blue = "#5AA9FF"
        red = "#FF5252"
        # spk:0 appears first but has least material; spk:1 is main male,
        # spk:2 main/only female.
        lines = [
            {"start": 0.0, "end": 1.0, "text": "x", "speaker": "spk:0",
             "speaker_gender": "male", "words": None},
            {"start": 1.0, "end": 2.0, "text": "long male line one", "speaker": "spk:1",
             "speaker_gender": "male", "words": None},
            {"start": 2.0, "end": 3.0, "text": "long male line two", "speaker": "spk:1",
             "speaker_gender": "male", "words": None},
            {"start": 3.0, "end": 4.0, "text": "female line", "speaker": "spk:2",
             "speaker_gender": "female", "words": None},
        ]
        themes = build_speaker_themes(lines)
        self.assertEqual(themes["spk:1"]["highlight"], blue)
        self.assertEqual(themes["spk:2"]["highlight"], red)
        self.assertNotIn(themes["spk:0"]["highlight"], {blue, red})

    def test_contiguous_speaker_lines_do_not_gain_false_overlap(self):
        lines = _words_to_lines([
            {"text": "Hello", "start": 0.0, "end": 1.0, "speaker": "spk:0"},
            {"text": "World", "start": 1.0, "end": 2.0, "speaker": "spk:1"},
        ])
        self.assertEqual(len(lines), 2)
        self.assertAlmostEqual(lines[0]["end"], 1.0)
        self.assertAlmostEqual(lines[1]["start"], 1.0)
        events = _lines_to_ass_events(lines, 1)
        y_values = {
            int(re.search(r"\\pos\(\d+,(\d+)\)", ev[2]).group(1))
            for ev in events
        }
        self.assertEqual(len(y_values), 1)

    def test_unlabelled_lines_keep_legacy_style(self):
        lines = [{"start": 0.0, "end": 1.0, "text": "Plain", "words": None}]
        events = _lines_to_ass_events(lines, 1)
        self.assertEqual(len(events), 1)
        self.assertNotIn("\\2c", events[0][2])
        self.assertNotIn("\\3c", events[0][2])


if __name__ == "__main__":
    unittest.main()
