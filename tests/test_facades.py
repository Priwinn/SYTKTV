"""Verify historical facade import paths still expose implementation symbols."""

import importlib
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
for _path in (SRC, ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))


class FacadeImportTests(unittest.TestCase):
    def test_player_facades(self):
        from backend.player_core import RandomPlayer
        from backend.player_core_desktop import RandomPlayer as DesktopPlayer
        self.assertTrue(callable(RandomPlayer))
        self.assertTrue(issubclass(DesktopPlayer, RandomPlayer))

    def test_preprocess_facade(self):
        pp = importlib.import_module("backend.services.preprocess")
        self.assertTrue(hasattr(pp, "PreprocessManager"))
        self.assertTrue(callable(pp._words_to_lines))
        self.assertTrue(callable(pp._lines_to_ass_events))

    def test_lyrics_facades(self):
        llm = importlib.import_module("backend.services.lyrics_llm")
        render = importlib.import_module("backend.services.lyrics_render")
        self.assertTrue(callable(llm._llm_parse))
        self.assertTrue(callable(llm._llm_correct_asr_words))
        self.assertTrue(callable(render._words_to_lines))
        self.assertTrue(callable(render._write_ass))

    def test_spotify_and_audio_facades(self):
        sc = importlib.import_module("backend.services.spotify_capture")
        sa = importlib.import_module("backend.services.spotify_audio")
        aa = importlib.import_module("backend.services.app_audio")
        self.assertTrue(hasattr(sc, "SpotifyCaptureManager"))
        self.assertTrue(hasattr(sa, "SpotifyCaptureSession"))
        self.assertTrue(callable(aa.get_system_volume))

    def test_vr_and_separator_facades(self):
        vr = importlib.import_module("vr.rt_audio_harness_demucs")
        ks = importlib.import_module("backend.services.karaoke_sep")
        self.assertTrue(hasattr(vr, "StemMixController"))
        self.assertTrue(hasattr(vr, "get_system_default_output_index"))
        self.assertTrue(callable(ks.separate_file))
        self.assertTrue(hasattr(ks, "KaraokeStreamSeparator"))

    def test_mpv_facade(self):
        mpv = importlib.import_module("backend.services.mpv_sync_player")
        self.assertTrue(callable(mpv.find_mpv))
        self.assertTrue(hasattr(mpv, "SyncPlayer"))
        self.assertTrue(hasattr(mpv, "StemEngine"))

    def test_romanization_package(self):
        rom = importlib.import_module("backend.services.romanization")
        self.assertTrue(callable(rom.romanize_groups))

    def test_ui_facade(self):
        ui = importlib.import_module("ui.menu_window_qt")
        self.assertTrue(hasattr(ui, "Menu"))
        self.assertTrue(hasattr(ui, "QueueView"))


if __name__ == "__main__":
    unittest.main()
