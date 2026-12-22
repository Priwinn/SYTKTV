"""Two-phase audio-only lyrics pipeline (Spotify captures)."""

import os

from .. import common


class AudioLyricsMixin:
    """Audio-only lyrics methods mixed into PreprocessManager."""

    def prepare_audio_lyrics(self, track, tmp, audio_path, duration_hint=None):
        """Phase 1 of audio-only lyrics (Spotify captures): LLM metadata +
        Cohere ASR run first, then optional LLM correction starts in a
        background thread so it overlaps the caller's separation phase.
        Returns state for finish_audio_lyrics()."""
        f = common.facade()
        try:
            duration = None
            for _cand in (getattr(track, "duration", None), duration_hint):
                if _cand:
                    try:
                        duration = float(_cand)
                        break
                    except Exception:
                        pass
            llm = self._llm_parse_cached(track) if f._gemini_api_key() else None
            if llm and llm.get("language"):
                song_prefs = [llm["language"]]
            else:
                song_prefs = f._detect_song_language(
                    f"{getattr(track, 'title', '') or ''} {getattr(track, 'artist', '') or ''}"
                )
            song_base = f._track_base(song_prefs[0]) if song_prefs else ""
            lrc_result = self._make_lrc_subs(
                track, tmp, llm, song_base, duration_override=duration
            )
            song_prefs, lrc_usable = self._reconcile_language_with_lrc(
                lrc_result, tmp, song_prefs, llm
            )
            song_base = f._track_base(song_prefs[0]) if song_prefs else ""
            asr_handle = self._begin_asr_async(
                track,
                tmp,
                audio_path=audio_path,
                llm=llm,
                duration_hint=duration,
                song_prefs=song_prefs,
                lrc_result=(lrc_result if lrc_usable else None),
            )
            return {
                "track": track,
                "tmp": tmp,
                "duration": duration,
                "llm": llm,
                "song_prefs": song_prefs,
                "song_base": song_base,
                "lrc_result": lrc_result,
                "asr_handle": asr_handle,
            }
        except Exception as e:
            print(f"[preprocess] audio lyrics prep unavailable for {track.title}: {e}", flush=True)
            return {"track": track, "tmp": tmp, "error": str(e)}

    def finish_audio_lyrics(self, state):
        """Phase 2 of audio-only lyrics: after separation, wait for optional
        LLM correction, select source and write lyrics assets."""
        f = common.facade()
        try:
            if not state or state.get("error"):
                return {}
            track = state["track"]
            tmp = state["tmp"]
            duration = state.get("duration")
            llm = state.get("llm")
            song_prefs = state.get("song_prefs") or []
            song_base = state.get("song_base") or ""
            if "lrc_result" in state:
                lrc_result = state["lrc_result"]
            else:
                lrc_result = self._make_lrc_subs(
                    track, tmp, llm, song_base, duration_override=duration
                )
            asr_handle = state.get("asr_handle")
            if asr_handle is not None:
                try:
                    raw_words, corr_job = asr_handle.wait()
                except Exception as e:
                    print(
                        f"[preprocess] ASR background task failed for {track.title}: {e}",
                        flush=True,
                    )
                    raw_words, corr_job = [], None
            else:
                raw_words = state.get("raw_words") or []
                corr_job = state.get("correction_job")
            has_asr, asr_words = self._finish_asr_subs(
                track, tmp, raw_words, corr_job
            )
            if (
                lrc_result
                and lrc_result.get("kind") == "synced"
                and lrc_result.get("word_sync")
                and lrc_result.get("duration_diff") is not None
                and lrc_result["duration_diff"] <= 1.0
            ):
                selected_subs, selected_source = "subs_lrc.ass", "lrclib-word"
            elif has_asr:
                selected_subs, selected_source = "subs_asr.ass", "cohere"
            elif lrc_result and not lrc_result.get("low"):
                selected_subs, selected_source = "subs_lrc.ass", "lrclib"
            elif lrc_result:
                selected_subs, selected_source = "subs_lrc.ass", "lrclib-low"
            else:
                f._write_ass(
                    [(0.0, float(duration or 30.0), "♪ No lyrics found for this song")],
                    os.path.join(tmp, "subs_none.ass"),
                )
                selected_subs, selected_source = "subs_none.ass", "none"
            base_lang = f._track_base(song_prefs[0]) if song_prefs else ""
            sample = ""
            if lrc_result:
                sample += lrc_result.get("text") or ""
            if asr_words:
                sample += " ".join(w["text"] for w in asr_words)
            script_family = common.infer_script_family(base_lang, sample)
            return {
                "cc_manual": False,
                "cc_asr": False,
                "selected_subs": selected_subs,
                "selected_source": selected_source,
                "song_language": song_prefs[0] if song_prefs else "",
                "script_family": script_family,
                "llm": llm,
                "lrclib_confidence": (
                    "low" if lrc_result and lrc_result.get("low")
                    else ("accepted" if lrc_result else None)
                ),
                "lrclib_word_sync": bool(lrc_result and lrc_result.get("word_sync")),
                "lrclib_duration_diff": (
                    round(float(lrc_result["duration_diff"]), 2)
                    if lrc_result and lrc_result.get("duration_diff") is not None else None
                ),
                "duration": duration,
            }
        except Exception as e:
            print(f"[preprocess] audio lyrics unavailable for {track.title}: {e}", flush=True)
            return {}

    def build_audio_lyrics(self, track, tmp, audio_path, duration_hint=None):
        """Synchronous wrapper for the two-phase audio lyrics pipeline."""
        state = self.prepare_audio_lyrics(
            track, tmp, audio_path, duration_hint=duration_hint
        )
        return self.finish_audio_lyrics(state)
