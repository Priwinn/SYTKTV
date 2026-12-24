"""Preprocess worker loop, progress tracking, and per-track orchestration."""

import json
import os
import shutil
import time

from . import common


class WorkerMixin:
    """Worker/progress methods mixed into PreprocessManager."""

    # ---------- progress (for GUI overlay bar) ----------
    def progress_snapshot(self):
        """(video_id, stage_label, fraction) for the active item, or None."""
        with self._mu:
            return self._progress

    def _set_progress(self, vid, stage, frac):
        if not getattr(self, "enabled", True):
            return
        with self._mu:
            self._progress = (vid, stage, max(0.0, min(1.0, float(frac))))

    def _clear_progress(self, vid):
        with self._mu:
            if self._progress and self._progress[0] == vid:
                self._progress = None

    def _pick_next(self, queue):
        if not getattr(self, "enabled", True):
            return None, None
        f = common.facade()
        youtube_video_id = f.youtube_video_id
        now = time.time()
        for track in queue:
            if getattr(track, "platform", None) != "youtube":
                continue
            vid = youtube_video_id(getattr(track, "url", "") or "")
            if not vid or vid == self._processing or self.is_ready(vid):
                continue
            failed_at = self._failed.get(vid)
            if failed_at and now - failed_at < f.FAILED_RETRY_SEC:
                continue
            return track, vid
        return None, None

    def _worker_loop(self):
        while not self._stop.is_set() and getattr(self, "enabled", True):
            track = vid = None
            try:
                queue = self._queue_provider() or []
                track, vid = self._pick_next(queue)
                if track is not None and not self._ensure_cache_room(vid):
                    track = None
            except Exception as e:
                print(f"[preprocess] queue snapshot failed: {e}", flush=True)
            if track is None:
                self._wake.wait(2.0)
                self._wake.clear()
                continue
            self._processing = vid
            ok = False
            try:
                self._process_track(track, vid)
                ok = True
            except Exception as e:
                self._failed[vid] = time.time()
                print(f"[preprocess] failed {vid} ({track.title}): {e}", flush=True)
            finally:
                self._processing = None
                if ok:
                    self._failed.pop(vid, None)
                    self.enforce_limit(protected={vid})
                self._notify(vid)
            # loop immediately: pick next by (possibly reordered) queue

    def _notify(self, vid):
        if self._on_status_change:
            try:
                self._on_status_change(vid)
            except Exception:
                pass

    # ---------- per-track pipeline ----------
    def _process_track(self, track, vid):
        f = common.facade()
        print(f"[preprocess] {vid}: {track.title} — {track.artist}", flush=True)
        t0 = time.time()
        self.ensure_pot_server()
        tmp = os.path.join(self.root, f".tmp-{vid}-{os.getpid()}")
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp, exist_ok=True)
        try:
            self._set_progress(vid, "Downloading", 0.02)
            self._download(track, tmp, vid)
            self._set_progress(vid, "Downloading", 0.40)
            # Extension-mirrored deterministic selection (no racing):
            # LLM parse first (when keyed), then every source is fetched;
            # the Auto choice per title is word-synced LRCLIB (<=1s) >
            # ASR > manual CC > accepted LRCLIB > auto CC >
            # low-confidence LRCLIB > none.
            self._set_progress(vid, "Lyrics", 0.42)
            llm = self._llm_parse_cached(track) if f._gemini_api_key() else None
            if llm and llm.get("language"):
                song_prefs = [llm["language"]]
            else:
                song_prefs = f._detect_song_language(
                    f"{getattr(track, 'title', '') or ''} {getattr(track, 'artist', '') or ''}"
                )
            song_base = f._track_base(song_prefs[0]) if song_prefs else ""
            self._set_progress(vid, "Lyrics", 0.42)
            lrc_result = self._make_lrc_subs(track, tmp, llm, song_base)
            song_prefs, lrc_usable = self._reconcile_language_with_lrc(
                lrc_result, tmp, song_prefs, llm
            )
            song_base = f._track_base(song_prefs[0]) if song_prefs else ""
            has_cc, has_asrcc = self._make_cc_subs(track, tmp, song_prefs)
            # Start ASR on mixed audio in the background so separation can
            # begin while transcription is still in flight (Gemini Transcribe
            # 1 is a network wait; local Cohere is serialized on the GPU
            # queue). Optional LLM correction also runs in the background.
            self._set_progress(vid, "ASR", 0.44)
            asr_handle = self._begin_asr_async(
                track,
                tmp,
                llm=llm,
                duration_hint=getattr(track, "duration", None),
                song_prefs=song_prefs,
                lrc_result=(lrc_result if lrc_usable else None),
                has_cc=has_cc,
            )
            self._set_progress(vid, "ASR", 0.48)
            self._set_progress(vid, "Separator", 0.50)

            def _on_sep_progress(frac):
                try:
                    f = max(0.0, min(1.0, float(frac)))
                except Exception:
                    return
                self._set_progress(vid, "Separator", 0.50 + 0.35 * f)

            self._make_stems(tmp, progress_cb=_on_sep_progress)
            self._set_progress(vid, "Separator", 0.85)
            self._set_progress(vid, "Lyrics", 0.90)
            try:
                raw_asr_words, asr_job = asr_handle.wait()
            except Exception as e:
                print(
                    f"[preprocess] ASR background task failed for {track.title}: {e}",
                    flush=True,
                )
                raw_asr_words, asr_job = [], None
            has_asr, _asr_words = self._finish_asr_subs(
                track, tmp, raw_asr_words, asr_job
            )
            self._set_progress(vid, "Lyrics", 0.98)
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
            elif has_cc:
                selected_subs, selected_source = "subs_cc.ass", "cc"
            elif lrc_result and not lrc_result.get("low"):
                selected_subs, selected_source = "subs_lrc.ass", "lrclib"
            elif has_asrcc:
                selected_subs, selected_source = "subs_asrcc.ass", "cc-asr"
            elif lrc_result:
                selected_subs, selected_source = "subs_lrc.ass", "lrclib-low"
            else:
                f._write_ass(
                    [(0.0, float(getattr(track, "duration", 0) or 30.0),
                      "♪ No lyrics found for this video")],
                    os.path.join(tmp, "subs_none.ass"),
                )
                selected_subs, selected_source = "subs_none.ass", "none"
            lrc_auto_offset = None
            if (
                selected_source in ("lrclib", "lrclib-low")
                and lrc_result
                and lrc_result.get("kind") == "synced"
                and not lrc_result.get("word_sync")
            ):
                try:
                    from backend.lyrics.lrc_sync import (
                        estimate_lrc_offset,
                        shift_lrc_lines,
                    )

                    lrc_path = os.path.join(tmp, "lines_lrc.json")
                    with open(lrc_path, encoding="utf-8") as fh:
                        lrc_lines = json.load(fh)
                    offset = estimate_lrc_offset(
                        lrc_lines, os.path.join(tmp, "vocals.wav")
                    )
                    if offset:
                        lrc_lines = shift_lrc_lines(lrc_lines, offset)
                        with open(lrc_path, "w", encoding="utf-8") as fh:
                            json.dump(lrc_lines, fh, ensure_ascii=False)
                        f._write_ass(
                            f._lines_to_ass_events(lrc_lines, 1),
                            os.path.join(tmp, "subs_lrc.ass"),
                        )
                    lrc_auto_offset = round(float(offset), 2)
                    if offset:
                        print(
                            f"[preprocess] LRC aligned to vocals ({offset:+.2f}s)",
                            flush=True,
                        )
                except Exception:
                    lrc_auto_offset = None
            _base_lang = f._track_base(song_prefs[0]) if song_prefs else ""
            _sample = ""
            if lrc_result:
                _sample += lrc_result.get("text") or ""
            if _asr_words:
                _sample += " ".join(w["text"] for w in _asr_words)
            script_family = common.infer_script_family(_base_lang, _sample)
            peak_amplitude = f._peak_of_mix(
                os.path.join(tmp, "vocals.wav"), os.path.join(tmp, "instrumental.wav")
            )
            meta = {
                "video_id": vid,
                "title": getattr(track, "title", ""),
                "artist": getattr(track, "artist", ""),
                "height": self.height,
                "width": getattr(track, "_yt_width", None),
                "video_height": getattr(track, "_yt_height", None),
                "peak_amplitude": peak_amplitude,
                "duration": getattr(track, "duration", None),
                "cc_manual": bool(has_cc),
                "cc_asr": bool(has_asrcc),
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
                "lrc_auto_offset": lrc_auto_offset,
                "processed_at": time.time(),
                "last_played_at": None,
            }
            with open(os.path.join(tmp, "meta.json"), "w", encoding="utf-8") as fh:
                json.dump(meta, fh, ensure_ascii=False, indent=1)
            dest = self._entry_dir(vid)
            shutil.rmtree(dest, ignore_errors=True)
            os.replace(tmp, dest)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            self._clear_progress(vid)
        with self._mu:
            self._ready.add(vid)
        print(f"[preprocess] ready {vid} in {time.time()-t0:.0f}s", flush=True)
