"""ASR service orchestration: correction job, begin/finish, transcribe."""

import json
import os
import threading
import time

from backend.services.asr_config import COHERE_MODEL_2

from .. import common
from . import cohere, gemini
from .base import extract_asr_wav, wav_seconds


class _AsyncAsrHandle:
    """Background handle for _begin_asr so separation can overlap transcription."""

    def __init__(self, fn):
        self._done = threading.Event()
        self._result = None
        self._error = None
        self._thread = threading.Thread(
            target=self._run, args=(fn,), daemon=True, name="preprocess-asr"
        )
        self._thread.start()

    def _run(self, fn):
        try:
            self._result = fn()
        except BaseException as exc:
            self._error = exc
        finally:
            self._done.set()

    def wait(self):
        self._done.wait()
        if self._error is not None:
            raise self._error
        return self._result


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
        """Run selected ASR and start optional LLM correction on a
        background thread. Returns (raw_words, job). May be called via
        _begin_asr_async so separation overlaps transcription."""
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
        job = self._start_asr_correction(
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
        try:
            from backend.services.gemini_transcribe import _has_collapsed_timing

            if _has_collapsed_timing(words) and job is None:
                print(
                    f"[preprocess] ASR collapsed timing kept without LLM ASR "
                    f"correction for {track.title}",
                    flush=True,
                )
        except Exception:
            pass
        return words, job

    def _begin_asr_async(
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
        """Run _begin_asr on a background thread so separator work can start
        immediately while the ASR transcription (e.g. Gemini Transcribe 1
        network wait) is still in flight. Returns a handle whose wait()
        yields the same (raw_words, correction_job) tuple as _begin_asr."""
        title = getattr(track, "title", "") or ""

        def _run():
            t0 = time.monotonic()
            print(f"[preprocess] ASR started in background for {title}", flush=True)
            try:
                return self._begin_asr(
                    track,
                    tmp,
                    audio_path=audio_path,
                    llm=llm,
                    duration_hint=duration_hint,
                    song_prefs=song_prefs,
                    lrc_result=lrc_result,
                    has_cc=has_cc,
                )
            finally:
                print(
                    f"[preprocess] ASR background task finished in "
                    f"{time.monotonic() - t0:.1f}s",
                    flush=True,
                )

        return _AsyncAsrHandle(_run)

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
                else:
                    try:
                        from backend.services.gemini_transcribe import (
                            _has_collapsed_timing,
                        )

                        if _has_collapsed_timing(raw_words):
                            print(
                                f"[preprocess] keeping raw ASR timing after "
                                f"correction failure for {track.title}",
                                flush=True,
                            )
                    except Exception:
                        pass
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
        Cohere 2, Cohere 2 Nano, or Gemini Transcribe 1. Uses video.mp4 by
        default or audio_path for audio-only entries (Spotify cable captures).
        Serialized by _asr_lock so YouTube and Spotify workers don't run ASR
        concurrently.
        """
        f = common.facade()
        mid = f.normalize_cohere_model(os.getenv("SYTKTV_COHERE_MODEL", ""))
        if mid == f.GEMINI_TRANSCRIBE_MODEL:
            return self._transcribe_gemini(track, tmp, audio_path, song_prefs)
        wav = extract_asr_wav(audio_path, tmp)
        try:
            return self._transcribe_cohere(wav, mid)
        finally:
            self._remove_wav(wav)

    @staticmethod
    def _remove_wav(wav):
        try:
            os.remove(wav)
        except Exception:
            pass

    def _transcribe_gemini(self, track, tmp, audio_path, song_prefs):
        """Gemini Transcribe 1; words may carry ``speaker`` labels.

        A transcript with far too few words for the song is retried at the
        next sample rate, then with Cohere 2 on this computer. A failed first
        request (no key, network, quota) is raised without a fallback, so the
        ASR stage is treated as unavailable.
        """
        from backend.services.gemini_transcribe import GeminiNoWordsError

        for rate in gemini.SAMPLE_RATES:
            first = rate == gemini.SAMPLE_RATES[0]
            last = rate == gemini.SAMPLE_RATES[-1]
            wav = extract_asr_wav(audio_path, tmp, rate)
            try:
                try:
                    words = gemini.transcribe_with_gemini(
                        wav, song_prefs, self._asr_lock
                    )
                    problem = f"{len(words)} word(s)"
                except GeminiNoWordsError:
                    words, problem = [], "no words"
                except Exception as e:
                    if first:
                        raise
                    words, problem = [], str(e)
                if not gemini.has_too_few_words(words, wav_seconds(wav)):
                    return words
                print(
                    f"[preprocess] Gemini Transcribe failed at {rate} Hz for "
                    f"{track.title} ({problem}); trying "
                    f"{'Cohere' if last else 'another sample rate'}",
                    flush=True,
                )
                if last:
                    return self._transcribe_cohere_fallback(wav)
            finally:
                self._remove_wav(wav)

    def _transcribe_cohere_fallback(self, wav):
        """Cohere 2 for a song Gemini could not transcribe. Never starts the
        multi-gigabyte download, and frees the GPU memory afterwards."""
        if not cohere.is_downloaded(COHERE_MODEL_2, self._hf_hub()):
            raise RuntimeError("too few words, and Cohere 2 is not downloaded")
        try:
            return self._transcribe_cohere(wav, COHERE_MODEL_2)
        finally:
            with self._asr_lock:
                cohere.release_cohere_model(self)

    @staticmethod
    def _hf_hub():
        hf_home = os.environ.setdefault(
            "HF_HOME", os.path.join(common._REPO_ROOT, "data", "hf_cache")
        )
        return os.path.join(hf_home, "hub")

    def _transcribe_cohere(self, wav, mid):
        """Local Cohere ASR on one WAV file."""
        hf_hub = self._hf_hub()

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
