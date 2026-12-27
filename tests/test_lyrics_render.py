"""Lightweight tests for lyric line grouping and ASS output (unittest)."""

import json
import os
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
for _path in (SRC, ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from backend.lyrics.render.speakers import build_speaker_themes
from backend.services.lyrics_render import (
    _render_entry_play_subs,
    _lines_to_ass_events,
    _words_to_lines,
    _write_ass,
)


class LyricsRenderTests(unittest.TestCase):
    def test_words_to_lines_and_ass(self):
        words = [
            {"text": "Hello", "start": 0.0, "end": 0.5},
            {"text": "world", "start": 0.5, "end": 1.0},
            {"text": "Again", "start": 2.0, "end": 2.8},
        ]
        lines = _words_to_lines(words)
        self.assertTrue(lines)
        self.assertIn("Hello", lines[0]["text"])
        events = _lines_to_ass_events(lines, 1)
        self.assertTrue(events)
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "out.ass")
            _write_ass(events, out)
            with open(out, encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn("[Script Info]", text)
            self.assertIn("Dialogue:", text)

    def test_cjk_current_and_preview_lines_share_exact_spacing(self):
        line0 = {"start": 0.0, "end": 0.9, "text": "\u597d", "words": None}
        words = [
            {"text": "\u6765", "start": 1.0, "end": 1.1},
            {"text": "\u5e2e", "start": 1.1, "end": 1.2},
            {"text": "\u6211", "start": 1.2, "end": 1.4},
        ]
        target = {
            "start": 1.0,
            "end": 2.0,
            "text": "\u6765\u5e2e\u6211",
            "words": words,
        }
        events = _lines_to_ass_events(
            [line0, target], mode=2, romanize="above",
            script_family="zh", play_w=1280,
        )

        def _visible(text):
            return re.sub(r"\{[^}]*\}", "", text)

        preview = [
            _visible(e[2]) for e in events
            if (
                "KaiTi" in e[2] and "alpha&H80" in e[2]
                and e[0] == 0.0 and e[1] == 1.0
            )
        ]
        current = [
            _visible(e[2]) for e in events
            if "KaiTi" in e[2] and e[0] == 1.0 and "\\kf" in e[2]
        ]
        self.assertTrue(preview)
        self.assertTrue(current)
        self.assertEqual(current[0], preview[0])
        self.assertNotIn("  ", current[0])

    def test_chinese_lrc_lines_are_split_to_eight_chars(self):
        from backend.lyrics.render.lines import split_cjk_lrc_lines

        lines = [
            {
                "start": 10.0,
                "end": 20.0,
                "text": "\u6211\u9084\u5728\u5c0b\u627e \u4e00\u500b\u4f9d\u9760 \u548c\u4e00\u500b\u64c1\u62b1",
                "words": None,
            },
            {
                "start": 20.0,
                "end": 25.0,
                "text": "\u5c0f\u9152\u7aa9\u9577\u776b\u6bdb\u662f\u4f60\u6700\u7f8e\u7684\u8a18\u865f",
                "words": None,
            },
        ]
        out = split_cjk_lrc_lines(lines, "zh", 8)
        self.assertEqual(
            [l["text"] for l in out[:3]],
            ["\u6211\u9084\u5728\u5c0b\u627e", "\u4e00\u500b\u4f9d\u9760", "\u548c\u4e00\u500b\u64c1\u62b1"],
        )
        self.assertTrue(all(len(l["text"]) <= 8 for l in out))
        self.assertEqual([l["start"] for l in out[:4]], [10.0, 13.571, 16.429, 20.0])
        self.assertEqual(out[-1]["end"], 25.0)
        self.assertEqual(split_cjk_lrc_lines(lines, "ja", 8), lines)

    def test_chinese_pinyin_highlight_timing_matches_han_karaoke(self):
        def _karaoke_schedule(events):
            main = next(e[2] for e in events if "KaiTi" in e[2])
            parts = re.findall(r"(\{[^}]*\})([^{]*)", main)
            main_durs = []
            for tag, body in parts:
                m = re.search(r"\\kf(\d+)", tag)
                if not m:
                    continue
                if body.strip():
                    main_durs.append(int(m.group(1)))
            pinyin = []
            for ev in events:
                if "Yu Gothic" not in ev[2]:
                    continue
                kfs = [int(x) for x in re.findall(r"\\kf(\d+)", ev[2])]
                if not kfs:
                    continue
                if len(kfs) == 1:
                    pinyin.append((0, kfs[0]))
                else:
                    pinyin.append((kfs[-2], kfs[-1]))
            return main_durs, pinyin

        for line in (
            {
                "start": 10.0,
                "end": 12.0,
                "text": "\u6211\u9084\u5728\u5c0b\u627e",
                "words": None,
            },
            {
                "start": 20.0,
                "end": 21.0,
                "text": "\u6211\u9084\u5728",
                "words": [
                    {"text": "\u6211", "start": 20.0, "end": 20.5},
                    {"text": "\u9084", "start": 20.5, "end": 20.6},
                    {"text": "\u5728", "start": 20.6, "end": 21.0},
                ],
            },
        ):
            events = _lines_to_ass_events(
                [line], mode=1, romanize="above",
                script_family="zh", play_w=960,
            )
            main_durs, pinyin = _karaoke_schedule(events)
            self.assertEqual(len(main_durs), 5 if line["words"] is None else 3)
            self.assertEqual(len(pinyin), len(main_durs))
            cur = 0
            for i, (lead, dur) in enumerate(pinyin):
                self.assertEqual(lead, cur)
                self.assertEqual(dur, main_durs[i])
                cur += dur

    def test_lrc_auto_offset_and_playback_calibration(self):
        import numpy as np
        import soundfile as sf
        from backend.lyrics.lrc_sync import estimate_lrc_offset, shift_lrc_lines
        from backend.lyrics.render.subs import _maybe_calibrate_entry_lrc

        with tempfile.TemporaryDirectory() as d:
            sr = 8000
            audio = np.zeros(sr * 20, dtype="float32")
            for start, end in ((5, 7), (10, 12), (15, 17)):
                i0, i1 = int(start * sr), int(end * sr)
                t = np.arange(i1 - i0) / float(sr)
                audio[i0:i1] = 0.3 * np.sin(2 * np.pi * 440 * t)
            vocals = os.path.join(d, "vocals.wav")
            sf.write(vocals, audio, sr)
            lines = [
                {"start": 0.0, "end": 2.0, "text": "a", "words": None},
                {"start": 5.0, "end": 7.0, "text": "b", "words": None},
                {"start": 10.0, "end": 12.0, "text": "c", "words": None},
            ]
            self.assertEqual(estimate_lrc_offset(lines, vocals), 5.0)
            shifted = shift_lrc_lines(lines, 5.0)
            self.assertEqual(shifted[0]["start"], 5.0)
            self.assertEqual(shifted[2]["end"], 17.0)
            self.assertEqual(estimate_lrc_offset(shifted, vocals), 0.0)

            with open(os.path.join(d, "lines_lrc.json"), "w", encoding="utf-8") as fh:
                json.dump(lines, fh)
            meta = {"script_family": "zh"}
            with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as fh:
                json.dump(meta, fh)
            _maybe_calibrate_entry_lrc(d, meta, source="auto")
            with open(os.path.join(d, "lines_lrc.json"), encoding="utf-8") as fh:
                saved = json.load(fh)
            self.assertEqual(saved[0]["start"], 5.0)
            self.assertEqual(meta.get("lrc_auto_offset"), 5.0)

    def test_simplified_choice_converts_chinese_lyrics(self):
        words = [{"text": c, "start": float(i), "end": i + 1.0}
                 for i, c in enumerate("\u8457\u540d\u7684\u4f60\u54ed\u8457\u5c0d\u6211\u8aaa")]
        line = {"start": 0.0, "end": 9.0, "text": "".join(w["text"] for w in words),
                "words": words}
        simplified = "\u8457\u540d\u7684\u4f60\u54ed\u7740\u5bf9\u6211\u8bf4"
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("lines_lrc.json", "lines_asr.json"):
                Path(tmp, name).write_text(json.dumps([line]), encoding="utf-8")
            for source in ("lrc", "asr"):
                for simplify, family, expected in (
                    (False, "zh", line["text"]),
                    (True, "zh", simplified),
                    (True, "ja", line["text"]),
                ):
                    path = _render_entry_play_subs(
                        tmp, {"lrclib_word_sync": True}, source=source,
                        script_family=family, simplify=simplify,
                    )
                    shown = re.sub(r"\{[^}]*\}", "", Path(path).read_text(encoding="utf-8"))
                    shown = "".join(
                        l.split(",,", 2)[-1] for l in shown.splitlines()
                        if l.startswith("Dialogue")
                    )
                    self.assertEqual("".join(shown.split()), expected)

    def test_chinese_script_choice_is_remembered(self):
        from backend.core.settings import SettingsMixin

        with tempfile.TemporaryDirectory() as tmp:
            def _player():
                player = SettingsMixin()
                player._preprocess_offsets = {}
                player._project_root = lambda: tmp
                player._refresh_current_subs = lambda: None
                player._load_ui_settings()
                return player

            self.assertEqual(_player().get_chinese_script(), "original")
            _player().set_chinese_script("simplified")
            self.assertEqual(_player().get_chinese_script(), "simplified")

    def test_simplified_choice_converts_chinese_titles_only(self):
        from types import SimpleNamespace

        from backend.playback.controller import PlaybackControllerMixin
        from backend.services.preprocess.entries import EntryMixin
        from backend.services.spotify.cache import CacheMixin

        entries = {
            "aaaaaaaaaaa": {"script_family": "zh"},
            "bbbbbbbbbbb": {"script_family": "ja"},
            "ccccccccccc": {},
            "ddddddddddd": {},
        }

        class Youtube(EntryMixin):
            _mu = threading.Lock()
            _llm_cache = {"ccccccccccc": {"language": "zh-Hant"}}
            _read_meta = staticmethod(lambda vid: entries[vid])
            _load_lines = staticmethod(lambda vid, name: None)
            llm_display_meta = staticmethod(lambda vid: (None, None))

        class Spotify(CacheMixin):
            _cache_meta = staticmethod(lambda tid: {"song_language": "zh-Hant"})

        player = PlaybackControllerMixin()
        player._preprocess = Youtube()
        player._spotify_capture = Spotify.__new__(Spotify)
        names = ("\u7ae5\u8a71", "\u6797\u4fca\u5091")
        simplified = ("\u7ae5\u8bdd", "\u6797\u4fca\u6770")

        def shown(platform, url, script):
            player.get_chinese_script = lambda: script
            return player.display_title_artist(SimpleNamespace(
                title=names[0], artist=names[1], platform=platform, url=url, uri=url,
            ))

        for vid, expected in (
            ("aaaaaaaaaaa", simplified), ("bbbbbbbbbbb", names),
            ("ccccccccccc", simplified), ("ddddddddddd", names),
        ):
            url = "https://www.youtube.com/watch?v=" + vid
            self.assertEqual(shown("youtube", url, "simplified"), expected)
            self.assertEqual(shown("youtube", url, "original"), names)
        self.assertEqual(
            shown("spotify", "spotify:track:" + "a" * 22, "simplified"), simplified
        )

    def test_upcoming_line_shows_its_singer_clearly(self):
        def _events(speakers):
            return _lines_to_ass_events([
                {"start": i * 2.0, "end": i * 2.0 + 2.0, "text": f"line{i}",
                 **({"speaker": s} if s else {})}
                for i, s in enumerate(speakers)
            ], 3)

        lines = [{"text": "a", "speaker": "spk:0"}, {"text": "b", "speaker": "spk:1"}]
        border = build_speaker_themes(lines)["spk:1"]["ass_border"]
        events = _events(["spk:0", "spk:1", "spk:0"])
        preview = next(e[2] for e in events if "line1" in e[2] and e[0] == 0.0)
        self.assertIn(f"\\3c{border}\\bord5\\alpha&H80&", preview)
        current = next(e[2] for e in events if "line1" in e[2] and e[0] == 2.0)
        self.assertIn("\\bord5", current)
        self.assertNotIn("\\alpha", current)
        retained = next(e[2] for e in events if "line0" in e[2] and e[0] == 2.0)
        self.assertIn("\\alpha&H80&", retained)

        kaiti = _lines_to_ass_events(
            [{"start": 0.0, "end": 2.0, "text": "\u6765\u5e2e\u6211", "speaker": "spk:0"}],
            script_family="zh",
        )
        self.assertIn("KaiTi", kaiti[0][2])
        self.assertNotIn("\\bord", kaiti[0][2])

        plain = _events(["", "", ""])
        self.assertFalse([e for e in plain if "\\bord" in e[2]])
        preview = next(e[2] for e in plain if "line1" in e[2] and e[0] == 0.0)
        self.assertIn("\\alpha&H80&", preview)


if __name__ == "__main__":
    unittest.main()
