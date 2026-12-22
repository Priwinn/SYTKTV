"""LLM ASR lyric correction orchestration and background job."""

import json
import os
import threading

from backend.lyrics import config as _config
from backend.lyrics import gemini_client as _gemini_client
from backend.lyrics.asr_alignment import _pregroup_asr_words
from backend.lyrics.asr_line_mapping import _asr_map_corrected_lines
from backend.lyrics.asr_text import _asr_lang_base, _zh_to_simplified
from backend.lyrics.correction_prompt import (
    _LLM_ASR_CORRECT_PROMPT,
    _LLM_ASR_RESPONSE_SCHEMA,
)
from backend.lyrics.diarization import (
    canonical_speaker,
    clean_speaker,
    clean_speaker_gender,
    collect_speakers,
    known_speakers_from_words,
)
from backend.services.lyrics_metadata import _detect_song_language


_LLM_CORRECT_API_LOCK = threading.Lock()


def _prepare_correction_audio(audio_src, tmp_dir):
    """Encode ``audio_src`` to a compact 16 kHz mono WAV for Gemini upload."""
    if not audio_src or not os.path.exists(audio_src):
        return None
    import shutil
    import subprocess

    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    base_dir = tmp_dir or os.path.dirname(audio_src)
    out_wav = os.path.join(base_dir, f".llm_corr_{os.getpid()}_{threading.get_ident()}.wav")
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(
            subprocess, "IDLE_PRIORITY_CLASS", 0x00000040
        )
    try:
        subprocess.run(
            [
                ffmpeg, "-y", "-v", "error", "-i", audio_src,
                "-vn", "-ar", "16000", "-ac", "1", out_wav,
            ],
            check=True,
            **kwargs,
        )
        if os.path.exists(out_wav) and os.path.getsize(out_wav) > 0:
            return out_wav
    except Exception as e:
        print(f"[preprocess] LLM audio prep failed: {e}", flush=True)
        try:
            if os.path.exists(out_wav):
                os.remove(out_wav)
        except Exception:
            pass
    return None


def _llm_correct_asr_words(
    track,
    words,
    llm=None,
    duration=None,
    enabled=None,
    lrc_text=None,
    cc_text=None,
    audio_path=None,
    use_audio=None,
    use_lrc=None,
    use_cc=None,
    models=None,
    return_details=False,
    tmp_dir=None,
    language_override=None,
):
    """Ask Gemini to correct ASR lyrics using optional LRC/manual-CC reference,
    optional recording audio, song knowledge, and timestamped lines, then
    map corrected text back onto word-level timestamps while preserving
    line groupings.

    Returns ``(words, lines)`` normally (or ``(words, lines, meta)`` when
    ``return_details=True``), or ``None`` if disabled/failed.
    """
    if enabled is None:
        enabled = _config._llm_asr_correction_enabled()
    if not words or not enabled:
        return None
    if use_lrc is None:
        use_lrc = _config._llm_asr_lrc_enabled()
    if use_cc is None:
        use_cc = _config._llm_asr_cc_enabled()

    lrc_clean = str(lrc_text or "").strip() if use_lrc else ""
    cc_clean = str(cc_text or "").strip() if use_cc else ""
    has_ref = bool(lrc_clean or cc_clean)
    if use_audio is None:
        audio_mode = _config._llm_asr_audio_mode()
        use_audio = (audio_mode == "always") or (audio_mode == "auto" and not has_ref)

    title = str((llm or {}).get("title") or getattr(track, "title", "") or "")
    artist = str((llm or {}).get("artist") or getattr(track, "artist", "") or "")
    language = str(language_override or (llm or {}).get("language") or "")
    if not language:
        prefs = _detect_song_language(f"{title} {artist}")
        language = prefs[0] if prefs else ""
    if _asr_lang_base(language) == "zh":
        if lrc_clean:
            lrc_clean = _zh_to_simplified(lrc_clean)
        if cc_clean:
            cc_clean = _zh_to_simplified(cc_clean)
    try:
        from backend.services.gemini_transcribe import _has_collapsed_timing

        if _has_collapsed_timing(words):
            from backend.lyrics.asr_repair import repair_collapsed_asr_timing

            ref_lines = None
            if tmp_dir:
                lrc_path = os.path.join(tmp_dir, "lines_lrc.json")
                if os.path.isfile(lrc_path):
                    with open(lrc_path, encoding="utf-8") as fh:
                        ref_lines = json.load(fh)
            repaired = repair_collapsed_asr_timing(words, ref_lines)
            if not repaired or _has_collapsed_timing(repaired):
                print(
                    f"[preprocess] LLM ASR correction could not repair collapsed "
                    f"timing for '{title}'",
                    flush=True,
                )
                return None
            words = repaired
            print(
                f"[preprocess] LLM ASR correction repaired collapsed timing from "
                f"reference for '{title}'",
                flush=True,
            )
    except Exception as e:
        print(
            f"[preprocess] LLM ASR collapsed timing repair failed for "
            f"'{title}': {e}",
            flush=True,
        )
        return None
    input_lines = _pregroup_asr_words(words)
    if not input_lines:
        return None

    dur = None
    for cand in (duration, getattr(track, "duration", None)):
        if cand:
            try:
                dur = float(cand)
                if dur > 0:
                    break
            except Exception:
                pass
    if dur is None:
        try:
            dur = max(float(w.get("end", 0.0)) for w in words) + 5.0
        except Exception:
            dur = None

    inp = []
    for line in input_lines:
        entry = {
            "id": line["id"],
            "start": round(float(line["start"]), 2),
            "end": round(float(line["end"]), 2),
            "text": str(line["text"]),
        }
        sp = clean_speaker(line.get("speaker"))
        if sp:
            entry["speaker"] = sp
        inp.append(entry)

    if lrc_clean:
        ref_clean = lrc_clean
        ref_kind = "lrc"
        reference_block = (
            "Reference lyrics (official/LRCLIB text; timing may differ from this "
            "recording, and some sections may be cut or repeated differently):\n"
            + ref_clean
            + "\n"
        )
    elif cc_clean:
        ref_clean = cc_clean
        ref_kind = "cc"
        reference_block = (
            "Reference lyrics (YouTube manual CC captions; note that YouTube CC "
            "sometimes translates mixed-language hooks into the main language "
            "or includes non-lyric title/credit lines — always keep the original "
            "sung words/language from the ASR/audio and ignore credits):\n"
            + ref_clean
            + "\n"
        )
    else:
        ref_clean = ""
        ref_kind = "none"
        reference_block = ""

    corr_wav = None
    uploaded_name = ""
    file_part = None
    key = _config._gemini_api_key()
    if use_audio and audio_path and key:
        corr_wav = _prepare_correction_audio(audio_path, tmp_dir)

    audio_instruction = (
        "The recording's audio is attached. Listen carefully to verify the "
        "actual sung words, distinguish spoken MV dialogue/noise from singing, "
        "and confirm repeated or omitted sections."
        if corr_wav
        else ""
    )

    prompt = _LLM_ASR_CORRECT_PROMPT.format(
        title=title,
        artist=artist,
        language=language or "unknown",
        duration=(round(dur, 2) if dur else "unknown"),
        audio_instruction=audio_instruction,
        reference_block=reference_block,
        input_json=json.dumps(inp, ensure_ascii=False),
    )

    usage_meta = {}
    try:
        if corr_wav:
            try:
                from backend.services.gemini_transcribe import (
                    _delete_uploaded_file,
                    _upload_audio,
                )

                uri, uploaded_name, mime = _upload_audio(
                    corr_wav, key, timeout=180, retries=2, mime="audio/wav"
                )
                file_part = {"fileData": {"fileUri": uri, "mimeType": mime}}
            except Exception as e:
                print(
                    f"[preprocess] LLM audio upload skipped for '{title}': {e}",
                    flush=True,
                )
                file_part = None

        with _LLM_CORRECT_API_LOCK:
            model, text = _gemini_client._gemini_json_generate(
                prompt,
                models=(models or _config._llm_correction_models(with_reference=has_ref)),
                response_schema=_LLM_ASR_RESPONSE_SCHEMA,
                file_part=file_part,
                usage_out=usage_meta,
                timeout=(75 if file_part else 45),
            )
    finally:
        if uploaded_name and key:
            try:
                from backend.services.gemini_transcribe import _delete_uploaded_file

                _delete_uploaded_file(uploaded_name, key)
            except Exception:
                pass
        if corr_wav:
            try:
                os.remove(corr_wav)
            except Exception:
                pass

    if not text:
        return None
    data = _gemini_client._extract_json_value(text)
    if isinstance(data, dict):
        raw_lines = data.get("lines") or []
    elif isinstance(data, list):
        raw_lines = data
    else:
        raw_lines = []
    corrected_lines = []
    for line in raw_lines:
        if not isinstance(line, dict):
            continue
        ltext = str(line.get("text") or "").strip()
        if _asr_lang_base(language) == "zh" and ltext:
            ltext = _zh_to_simplified(ltext)
        if not ltext:
            continue
        entry = {
            "start": line.get("start", 0.0),
            "end": line.get("end", 0.0),
            "text": ltext,
        }
        if isinstance(line.get("source_ids"), list):
            entry["source_ids"] = line["source_ids"]
        sp = clean_speaker(line.get("speaker"))
        if sp:
            entry["speaker"] = sp
        corrected_lines.append(entry)
    if not corrected_lines:
        return None

    known = known_speakers_from_words(words)
    for label in collect_speakers(input_lines):
        if label not in known:
            known.append(label)
    gender_guesses = {}

    def _add_gender(label, gender):
        canonical = canonical_speaker(label, known)
        normalized = clean_speaker_gender(gender)
        if canonical and normalized and canonical not in gender_guesses:
            gender_guesses[canonical] = normalized

    raw_genders = data.get("speaker_genders") if isinstance(data, dict) else None
    if isinstance(raw_genders, dict):
        for label, gender in raw_genders.items():
            _add_gender(label, gender)
    elif isinstance(raw_genders, list):
        for item in raw_genders:
            if not isinstance(item, dict):
                continue
            _add_gender(
                item.get("speaker")
                or item.get("speakerLabel")
                or item.get("label"),
                item.get("gender"),
            )

    corrected_words, structured_lines = _asr_map_corrected_lines(
        corrected_lines,
        input_lines,
        words,
        dur,
        language,
        lrc_text=ref_clean,
        speaker_genders=gender_guesses,
    )
    if not corrected_words:
        return None
    if len(corrected_words) < max(1, int(len(words) * 0.25)) or len(corrected_words) > max(20, len(words) * 4):
        print(
            f"[preprocess] LLM ASR correction rejected for '{title}': "
            f"token count {len(corrected_words)} vs ASR {len(words)}",
            flush=True,
        )
        return None
    print(
        f"[preprocess] LLM ASR corrected '{title}': "
        f"{len(words)} -> {len(corrected_words)} words ({model}, "
        f"audio={bool(file_part)}, ref={ref_kind})",
        flush=True,
    )
    if return_details:
        usage_meta["used_audio"] = bool(file_part)
        usage_meta["used_lrc"] = bool(lrc_clean)
        usage_meta["used_cc"] = bool(cc_clean and not lrc_clean)
        usage_meta["ref_kind"] = ref_kind
        usage_meta["speaker_genders"] = dict(gender_guesses)
        return corrected_words, structured_lines, usage_meta
    return corrected_words, structured_lines


class _AsrCorrectionJob:
    """Run optional LLM ASR correction on a background thread so its API
    call overlaps separation."""

    def __init__(
        self,
        track,
        raw_words,
        llm=None,
        duration=None,
        lrc_text=None,
        cc_text=None,
        audio_path=None,
        tmp_dir=None,
        language_override=None,
    ):
        self.track = track
        self.raw_words = raw_words
        self.llm = llm
        self.duration = duration
        self.lrc_text = lrc_text
        self.cc_text = cc_text
        self.audio_path = audio_path
        self.tmp_dir = tmp_dir
        self.language_override = language_override
        self.result = None
        self.lines_result = None
        self.error = None
        self._done = threading.Event()
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="asr-llm-correct"
        )

    def start(self):
        self._thread.start()
        return self

    def _run(self):
        try:
            res = _llm_correct_asr_words(
                self.track,
                self.raw_words,
                llm=self.llm,
                duration=self.duration,
                enabled=True,
                lrc_text=self.lrc_text,
                cc_text=self.cc_text,
                audio_path=self.audio_path,
                tmp_dir=self.tmp_dir,
                language_override=self.language_override,
            )
            if isinstance(res, tuple):
                self.result, self.lines_result = res[0], res[1]
            else:
                self.result = res
                self.lines_result = None
        except Exception as e:
            self.error = e
            print(
                f"[preprocess] LLM ASR correction failed for "
                f"{getattr(self.track, 'title', '')}: {e}",
                flush=True,
            )
        finally:
            self._done.set()

    def wait(self):
        if self._done.is_set():
            self._thread.join(timeout=1.0)
        elif self._thread.is_alive():
            self._thread.join()
        return self.result
