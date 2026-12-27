"""Run tests/fixtures/lyrics_parity against the Python lyrics code; the same
files run against the extension in tests/lyrics_parity.test.js."""

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
for _path in (SRC, ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from backend.lyrics import config, parse
from backend.lyrics import correction_prompt
from backend.lyrics.asr_alignment import _pregroup_asr_words
from backend.lyrics.asr_line_mapping import _asr_map_corrected_lines
from backend.lyrics.render import lines as rl
from backend.lyrics.render.speakers import build_speaker_themes
from backend.services import asr_config
from backend.services import lyrics_metadata as md
from backend.services.preprocess.lyrics_pipeline import LyricsPipelineMixin
from backend.services.romanization import romanize_groups

FIXTURES = ROOT / "tests" / "fixtures" / "lyrics_parity"
NODE = shutil.which("node")
JS = ROOT / "tests" / "lyrics_parity.test.js"


def _r(value):
    return round(float(value), 3)


def _words(words):
    return [[_r(w["start"]), _r(w["end"]), w["text"]] for w in words] if words else None


def _timed(lines):
    return [[_r(l["start"]), _r(l["end"]), l["text"], _words(l.get("words"))] for l in lines]


def _grouped(lines):
    return [
        [_r(l["start"]), _r(l["end"]), l["text"], l.get("speaker", ""), len(l["words"])]
        for l in lines
    ]


def _lrc(data):
    lines = rl._lrc_enhanced_lines(data["text"])
    if lines is None:
        lines = [{"start": s, "end": e, "text": t}
                 for s, e, t in rl._lrc_to_events(data["text"], 0)]
    return _timed(lines)


def _lrclib(data):
    meta = data["meta"]
    track = SimpleNamespace(title=meta["title"], artist=meta["artist"],
                            duration=meta.get("duration"))
    prefs = md._detect_song_language(f"{track.title} {track.artist}")
    pipeline = LyricsPipelineMixin()
    with mock.patch.object(pipeline, "_lrclib_search", return_value=data["records"]), \
         mock.patch("time.sleep"):
        out = pipeline._fetch_lrclib(track, None, md._track_base(prefs[0]) if prefs else "")
    if not out:
        return None
    if out.get("lines"):
        first = out["lines"][0]["text"]
    elif out["kind"] == "synced":
        first = rl._lrc_to_events(out["text"], 0)[0][2]
    else:
        first = out["text"].splitlines()[0]
    return {
        "first": first,
        "low": bool(out["low"]),
        "synced": out["kind"] == "synced",
        "wordSync": bool(out.get("word_sync")),
    }


def _mapping(data):
    words, lines = _asr_map_corrected_lines(
        data["corrected"], _pregroup_asr_words(data["words"]), data["words"],
        data["duration"], data["language"],
    )
    return {"words": _words(words), "lines": _grouped(lines)}


def _caption(data):
    with mock.patch.object(md, "_system_language", return_value=""):
        pick = md._pick_caption_track(data["tracks"], data["prefs"], data["mode"])
    return [pick["languageCode"], pick.get("kind") or "manual"] if pick else None


ADAPTERS = {
    "lrc": _lrc,
    "lyricsfile": lambda d: _timed(rl._parse_lyricsfile(d["text"])),
    "json3": lambda d: _timed(rl._cc_to_lines(d)),
    "clean_title": lambda d: md._clean_track_title(d["title"]),
    "clean_artist": lambda d: md._clean_artist(d["artist"]),
    "norm_title": lambda d: md._norm_title(d["title"]),
    "artist_title": lambda d: list(md._parse_artist_title(d["title"]) or []),
    "lrclib_pairs": lambda d: [
        list(p) for p in md._lrclib_pairs(d["title"], d["artist"], d.get("llm"))
    ],
    "title_match": lambda d: {
        "score": _r(md._title_match_score(d["expected"], d["actual"])),
        "mismatch": md._titles_mismatch(d["expected"], d["actual"]),
    },
    "detect_language": lambda d: md._detect_song_language(d["text"]),
    "lyrics_script": lambda d: md._lyrics_script(d["lines"]),
    "lang_mismatch": lambda d: md._lang_mismatch(d["base"], d["lines"]),
    "lrclib": _lrclib,
    "caption": _caption,
    "pregroup": lambda d: _grouped(_pregroup_asr_words(d["words"])),
    "group_raw": lambda d: _grouped(rl._words_to_lines(d["words"])),
    "mapping": _mapping,
    "pinyin": lambda d: " ".join(g[1] for g in romanize_groups(d["text"], "zh")),
    "speaker_themes": lambda d: {
        label: theme["highlight"]
        for label, theme in build_speaker_themes(d["lines"]).items()
    },
}


def _cases():
    for path in sorted(FIXTURES.glob("*.json")):
        for case in json.loads(path.read_text(encoding="utf-8")):
            yield path.name, case


class LyricsParityTests(unittest.TestCase):
    def test_python_matches_fixtures(self):
        seen = set()
        for filename, case in _cases():
            seen.add(case["kind"])
            with self.subTest(file=filename, case=case["name"]):
                actual = ADAPTERS[case["kind"]](case["input"])
                self.assertEqual(json.loads(json.dumps(actual)), case["expected"])
        self.assertEqual(seen, set(ADAPTERS))


@unittest.skipUnless(NODE, "node is required for browser extension JS tests")
class ExtensionParityTests(unittest.TestCase):
    def _node(self, *args):
        proc = subprocess.run(
            [NODE, str(JS), str(ROOT / "extension"), *args],
            capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
        self.assertEqual(proc.returncode, 0, (proc.stdout or "") + (proc.stderr or ""))
        return proc.stdout

    def test_extension_matches_fixtures(self):
        self._node(str(FIXTURES))

    def test_prompts_and_models_are_identical(self):
        js = json.loads(self._node("--constants"))
        values = {
            "title": "T {x}", "artist": "아이유", "language": "ko", "duration": "200.5",
            "audio_instruction": "listen", "reference_block": "ref\n", "input_json": "[{}]",
        }
        self.assertEqual(
            js["correctionPrompt"],
            correction_prompt._LLM_ASR_CORRECT_PROMPT.format(**values),
        )
        self.assertEqual(js["correctionSchema"], correction_prompt._LLM_ASR_RESPONSE_SCHEMA)
        self.assertEqual(js["parsePrompt"], parse._LLM_PARSE_PROMPT)
        self.assertEqual(js["correctionModels"], list(config.LLM_CORRECTION_DEFAULT_CHAIN))
        self.assertEqual(js["referenceModels"], list(config.LLM_REF_DEFAULT_CHAIN))
        self.assertEqual(js["parseModels"], list(config.LLM_PARSE_DEFAULT_CHAIN))
        self.assertEqual(js["transcribeModel"], asr_config.GEMINI_TRANSCRIBE_MODEL)


if __name__ == "__main__":
    unittest.main()
