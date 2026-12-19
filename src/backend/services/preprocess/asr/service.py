"""ASR service orchestration: correction job, begin/finish, transcribe."""

import json
import os

from .. import common
from . import cohere, gemini
from .base import extract_asr_wav


class AsrServiceMixin:
    """ASR orchestration methods mixed into PreprocessManager."""

    def _start_asr_correction(
        self,
        track,
        raw_words,
        llm=None,
        duration_hint=None,
        lrc_result=None,
        has_cc=False,
        audio_path=None,
        tmp_dir=None,
        song_prefs=None,
    ):
        f = common.facade()
        if not raw_words or not bool(getattr(self, "llm_asr_correct", True)):
            return None
        if not f._gemini_api_key():
            return None
        lrc_text = self._lrc_reference_text(lrc_result, tmp_dir) if tmp_dir else None
        cc_text = (
            self._cc_reference_text(tmp_dir)
            if (has_cc and not lrc_text and tmp_dir)
            else None
        )
        lang_override = (
            f._track_base(song_prefs[0]) if song_prefs else None
        )
        return f._AsrCorrectionJob(
            track,
            raw_words,
            llm=llm,
            duration=duration_hint,
            lrc_text=lrc_text,
            cc_text=cc_text,
            audio_path=audio_path,
            tmp_dir=tmp_dir,
            language_override=lang_override,
        ).start()

    def _begin_asr(
        self,
        track,
        tmp,
        audio_path=None,
        llm=None,
        duration_hint=None,
        song_prefs=None,
        lrc_result=None,
        has_cc=False,
    ):
        """Run selected ASR (before separation) and start optional LLM
        correction on a background thread. Returns (raw_words, job)."""
        try:
            words = self._transcribe_words(
                track, tmp, audio_path=audio_path, song_prefs=song_prefs
            )
        except Exception as e:
            print(f"[preprocess] ASR subs unavailable for {track.title}: {e}", flush=True)
            return [], None
        if not words:
            return [], None
        src_audio = audio_path or os.path.join(tmp, "video.mp4")
        return words, self._start_asr_correction(
            track,
            words,
            llm=llm,
            duration_hint=duration_hint,
            lrc_result=lrc_result,
            has_cc=has_cc,
            audio_path=src_audio,
            tmp_dir=tmp,
            song_prefs=song_prefs,
        )

    def _finish_asr_subs(self, track, tmp, raw_words, corr_job=None):
        """Wait for optional LLM correction and write transcript/lines/ASS."""
        f = common.facade()
        try:
            if not raw_words:
                return False, []
            words = raw_words
            lines = None
            if corr_job is not None:
                corrected = corr_job.wait()
                if corrected:
                    try:
                        with open(os.path.join(tmp, "transcript_raw.json"), "w", encoding="utf-8") as fh:
                            json.dump({"words": raw_words}, fh, ensure_ascii=False)
                    except Exception:
                        pass
                    words = corrected
                    lines = getattr(corr_job, "lines_result", None) or None
            with open(os.path.join(tmp, "transcript.json"), "w", encoding="utf-8") as fh:
                json.dump({"words": words}, fh, ensure_ascii=False)
            if not lines:
                lines = f._words_to_lines(words)
            if not lines:
                return False, words
            with open(os.path.join(tmp, "lines_asr.json"), "w", encoding="utf-8") as fh:
                json.dump(lines, fh, ensure_ascii=False)
            f._write_ass(f._lines_to_ass_events(lines, 1), os.path.join(tmp, "subs_asr.ass"))
            return True, words
        except Exception as e:
            print(f"[preprocess] ASR subs unavailable for {track.title}: {e}", flush=True)
            return False, []

    def _make_asr_subs(self, track, tmp, audio_path=None, llm=None, duration_hint=None):
        """Synchronous ASR helper kept for callers/tests: selected ASR +
        optional LLM correction -> transcript/lines/ASS."""
        raw_words, job = self._begin_asr(
            track, tmp, audio_path=audio_path, llm=llm, duration_hint=duration_hint
        )
        return self._finish_asr_subs(track, tmp, raw_words, job)

    def _cohere_transcribe_rows(self, model, proc, raw_inputs, device, dtype, pause_sec=None):
        """Run Cohere generate one audio chunk at a time, with a short pause
        between chunks. Processing all chunks as one big GPU batch can briefly
        starve mpv/audio rendering and stutter processed-video playback."""
        return cohere.transcribe_rows(
            model, proc, raw_inputs, device, dtype, pause_sec=pause_sec
        )

    def _transcribe_words(self, track, tmp, audio_path=None, song_prefs=None):
        """Whole-file ASR with word timestamps (mixed audio).

        Uses the ASR model selected in Advanced / SYTKTV_COHERE_MODEL:
        Cohere 2, Cohere 2 Nano, or Gemini Transcribe 1. Gemini Transcribe 1
        requests speaker diarization (words carry optional ``speaker`` labels)
        and falls back to Cohere 2 if the API call fails or returns no words.
        Uses video.mp4 by default or audio_path for audio-only entries
        (Spotify cable captures). Serialized by _asr_lock so YouTube and
        Spotify workers don't run ASR concurrently.
        """
        wav = extract_asr_wav(audio_path, tmp)
        try:
            f = common.facade()
            mid = f.normalize_cohere_model(os.getenv("SYTKTV_COHERE_MODEL", ""))
            if mid == f.GEMINI_TRANSCRIBE_MODEL:
                try:
                    return gemini.transcribe_with_gemini(wav, song_prefs, self._asr_lock)
                except Exception as e:
                    print(
                        f"[preprocess] Gemini Transcribe 1 unavailable ({e}); "
                        "falling back to Cohere 2",
                        flush=True,
                    )
                    mid = f.COHERE_MODEL_2

            hf_home = os.environ.setdefault(
                "HF_HOME", os.path.join(common._REPO_ROOT, "data", "hf_cache")
            )
            hf_hub = os.path.join(hf_home, "hub")

            import torch
            from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor
            from backend.services.gpu_queue import gpu_slot

            try:
                from backend.services.karaoke_sep import _wait_for_live_idle

                _wait_for_live_idle()
            except Exception:
                pass
            with self._asr_lock:
                with gpu_slot("cohere-asr"):
                    model, proc = cohere.ensure_cohere_model(
                        self, mid, torch, hf_hub,
                        AutoModelForSpeechSeq2Seq, AutoProcessor,
                    )
                    device = "cuda" if torch.cuda.is_available() else "cpu"
                    model = model.to(device)
                    raw_inputs = proc.apply_transcription_request(wav, language=None)
                    return self._cohere_transcribe_rows(
                        model, proc, raw_inputs, device, model.dtype
                    )
        finally:
            try:
                os.remove(wav)
            except Exception:
                pass
