"""Finalize Spotify capture jobs: trim, resample, separate, lyrics and cache."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time

import numpy as np
import soundfile as sf

from backend.services.spotify.cache import capture_length_problem
from backend.services.spotify.constants import (
    CAPTURE_SR,
    MAX_BG_LENGTH_REJECTS,
    MIN_PROCESS_SEC,
    MODEL_SR,
)


class FinalizeMixin:
    """Background worker processing for captured Spotify recordings."""

    def _make_black_video(self, path: str, duration_sec: float) -> bool:
        """Create a compact black 1280x720/24fps mp4 of duration_sec so
        mpv can display the ASS lyrics window like preprocessed YouTube."""
        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        # Slightly longer than the stems so the engine's EOF owns ending,
        # not mpv's video end-frame.
        dur = max(0.1, float(duration_sec) + 0.25)
        try:
            subprocess.run(
                [
                    ffmpeg, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=black:s=1280x720:r=24",
                    "-t", f"{dur:.3f}",
                    "-c:v", "libx264", "-preset", "ultrafast",
                    "-tune", "stillimage", "-crf", "30",
                    "-pix_fmt", "yuv420p", "-an", path,
                ],
                check=True,
                timeout=120,
            )
        except Exception as exc:
            self.log(f"[spotify-capture] black video generation failed: {exc}")
            return False
        return os.path.exists(path) and os.path.getsize(path) > 0

    def _part_active_seconds(self, path: str) -> float:
        """Duration of non-silent audio in a captured part (seconds)."""
        try:
            d, sr = sf.read(path, always_2d=True, dtype="float32")
            if sr != CAPTURE_SR or not len(d):
                return 0.0
            if d.shape[1] == 1:
                d = np.repeat(d, 2, axis=1)
            else:
                d = d[:, :2]
            peak = float(np.max(np.abs(d)))
            if peak <= 1e-5:
                return 0.0
            thr = max(1e-5, peak * 0.001)
            mag = np.max(np.abs(d), axis=1)
            idx = np.where(mag > thr)[0]
            if not len(idx):
                return 0.0
            return (int(idx[-1]) - int(idx[0]) + 1) / float(CAPTURE_SR)
        except Exception:
            return 0.0

    def _trim_part_audio(self, data: np.ndarray) -> np.ndarray:
        if not data.size:
            return data[:0]
        peak = float(np.max(np.abs(data)))
        if peak <= 1e-5:
            return data[:0]
        thr = max(1e-5, peak * 0.001)
        mag = np.max(np.abs(data), axis=1)
        idx = np.where(mag > thr)[0]
        if not len(idx):
            return data[:0]
        return data[int(idx[0]):int(idx[-1]) + 1]

    def _finalize_job(self, job: dict) -> None:
        tmpdir = job["tmpdir"]
        title = job.get("title") or job["track_id"]
        part_paths = list(job.get("raw48_parts") or ([job["raw48"]] if job.get("raw48") else []))
        part_paths = [p for p in part_paths if p and os.path.exists(p)]
        if not part_paths:
            shutil.rmtree(tmpdir, ignore_errors=True)
            raise RuntimeError("recording parts missing")
        pieces = []
        recorded_frames = 0
        for pp in part_paths:
            d, sr_p = sf.read(pp, always_2d=True, dtype="float32")
            if sr_p != CAPTURE_SR:
                raise RuntimeError(f"unexpected capture sample rate {sr_p}")
            if d.shape[1] == 1:
                d = np.repeat(d, 2, axis=1)
            else:
                d = d[:, :2]
            recorded_frames += len(d)
            trimmed = self._trim_part_audio(d)
            if len(trimmed):
                pieces.append(trimmed)
        if not pieces:
            shutil.rmtree(tmpdir, ignore_errors=True)
            raise RuntimeError("no audio in recording parts")
        # Stitch resume segments with a short crossfade at the seams.
        seam = int(CAPTURE_SR * 0.015)
        data = pieces[0]
        for piece in pieces[1:]:
            if len(data) > seam and len(piece) > seam:
                ramp = np.linspace(0.0, 1.0, seam, dtype=np.float32)[:, None]
                mixed = data[-seam:] * (1.0 - ramp) + piece[:seam] * ramp
                data = np.concatenate([data[:-seam], mixed, piece[seam:]], axis=0)
            else:
                data = np.concatenate([data, piece], axis=0)

        # Trim digital silence / capture pre-roll (relative threshold, 0.1s pad).
        peak = float(np.max(np.abs(data))) if data.size else 0.0
        thr = max(1e-5, peak * 0.001)
        mag = np.max(np.abs(data), axis=1) if data.size else np.zeros(0)
        if mag.size and np.any(mag > thr):
            idx = np.where(mag > thr)[0]
            pad = int(CAPTURE_SR * 0.1)
            first = max(0, int(idx[0]) - pad)
            last = min(len(data), int(idx[-1]) + 1 + pad)
            if job.get("background") and job.get("expected_duration"):
                try:
                    exp_end = int(idx[0]) + int(round(float(job["expected_duration"]) * CAPTURE_SR))
                    last = min(last, min(len(data), exp_end + pad))
                except Exception:
                    pass
            data = data[first:last]

        # Checked on the stitched, trimmed result and before the expensive
        # stages. Skips leave it short; a pause or rewind leaves it long.
        length = len(data) / float(CAPTURE_SR)
        duration = job.get("expected_duration") or job.get("duration")
        problem = capture_length_problem(length, duration)
        if problem:
            shutil.rmtree(tmpdir, ignore_errors=True)
            # Cooldown for background captures only, so they do not loop; a
            # rejected foreground track may be prefetched straight away.
            rejects = 0
            if job.get("background"):
                sid = str(job["track_id"])
                with self._lock:
                    self._bg_failed[sid] = time.time()
                    rejects = self._bg_length_rejects.get(sid, 0) + 1
                    self._bg_length_rejects[sid] = rejects
            self.log(
                f"[spotify-capture] skipped '{title}': recording {problem} "
                f"({length:.1f}s of {float(duration):.1f}s)"
            )
            if rejects == MAX_BG_LENGTH_REJECTS:
                self.log(
                    f"[spotify-capture] not prefetching '{title}' again this "
                    f"session after {rejects} rejected captures"
                )
            return

        from scipy.signal import resample_poly

        data44 = resample_poly(data.astype(np.float64), 147, 160, axis=0).astype(np.float32)
        seconds44 = len(data44) / float(MODEL_SR)
        if seconds44 < MIN_PROCESS_SEC:
            shutil.rmtree(tmpdir, ignore_errors=True)
            self.log(
                f"[spotify-capture] skipped '{title}': trimmed recording too short "
                f"({seconds44:.1f}s)"
            )
            return

        raw_path = os.path.join(tmpdir, "raw.wav")
        sf.write(raw_path, data44, MODEL_SR, subtype="FLOAT")
        for pp in part_paths:
            try:
                os.remove(pp)
            except Exception:
                pass

        # Lyrics phase 1: LLM metadata + start ASR in the background so
        # transcription overlaps the separator; optional LLM ASR correction
        # continues on its own background thread.
        lyrics_state = None
        if self._lyrics_manager is not None:
            try:
                from models import Track

                _dur = None
                try:
                    if job.get("duration"):
                        _dur = float(job["duration"])
                except Exception:
                    _dur = None
                lyr_track = Track(
                    title=job.get("title", "") or title,
                    artist=job.get("artist", "") or "",
                    platform="spotify",
                    url=job.get("url", "") or "",
                    uri=job.get("uri", "") or "",
                    duration=_dur or float(seconds44),
                )
                self.log(f"[spotify-capture] lyrics: LRC + ASR for '{title}'")
                self._set_progress(job["track_id"], "ASR", None)
                lyrics_state = self._lyrics_manager.prepare_audio_lyrics(
                    lyr_track, tmpdir, raw_path, duration_hint=seconds44
                )
            except Exception as exc:
                self.log(f"[spotify-capture] lyrics prep failed for '{title}': {exc}")
                lyrics_state = None
        else:
            self.log("[spotify-capture] lyrics manager unavailable; caching without lyrics")

        try:
            parallel, batch = self._settings_provider()
            parallel = bool(parallel)
            batch = max(1, int(batch or 1))
        except Exception:
            parallel, batch = True, 1
        vocals_path = os.path.join(tmpdir, "vocals.wav")
        inst_path = os.path.join(tmpdir, "instrumental.wav")
        self._set_progress(job["track_id"], "Separator", 0.0)
        self.log(
            f"[spotify-capture] separating '{title}' "
            f"({seconds44:.1f}s, parallel={parallel}, batch={batch})"
        )
        from backend.services.karaoke_sep import separate_file

        def _on_sep_progress(frac):
            try:
                f = max(0.0, min(1.0, float(frac)))
            except Exception:
                return
            self._set_progress(job["track_id"], "Separator", f)

        separate_file(
            raw_path,
            vocals_path,
            inst_path,
            parallel=parallel,
            batch_size=batch,
            progress_cb=_on_sep_progress,
        )
        for p in (raw_path, vocals_path, inst_path):
            if not os.path.exists(p) or os.path.getsize(p) <= 0:
                raise RuntimeError(f"separator produced no {os.path.basename(p)}")

        # mpv display surface for lyrics: compact black 1280x720 video of
        # the captured audio duration.
        video_path = os.path.join(tmpdir, "video.mp4")
        video_ok = self._make_black_video(video_path, seconds44)

        # Lyrics phase 2: collect optional LLM correction (usually already
        # finished during separation), fetch LRCLIB, select/write assets.
        lyrics_meta = {}
        if lyrics_state is not None:
            try:
                self._set_progress(job["track_id"], "Lyrics", None)
                lyrics_meta = self._lyrics_manager.finish_audio_lyrics(
                    lyrics_state
                ) or {}
            except Exception as exc:
                self.log(f"[spotify-capture] lyrics failed for '{title}': {exc}")

        # Separation and ASR (which reads it) are done; nothing else does.
        try:
            os.remove(raw_path)
        except OSError:
            pass  # removed by the next startup scan

        peak_amp = float(np.max(np.abs(data44))) if data44.size else 0.0
        capture_stats = dict(job.get("stats", {}) or {})
        capture_stats["seconds"] = round(recorded_frames / float(CAPTURE_SR), 3)
        meta = {
            "source": "spotify_cable_capture",
            "track_id": job["track_id"],
            "title": job.get("title", ""),
            "artist": job.get("artist", ""),
            "uri": job.get("uri", ""),
            "url": job.get("url", ""),
            "duration": job.get("duration"),
            "recorded_seconds": round(recorded_frames / float(CAPTURE_SR), 3),
            "trimmed_seconds": round(float(seconds44), 3),
            "sample_rate": MODEL_SR,
            "channels": 2,
            "width": 1280,
            "video_height": 720,
            "video_available": bool(video_ok),
            "peak": round(float(capture_stats.get("peak", 0.0)), 5),
            "peak_amplitude": peak_amp,
            "separator": {"parallel": parallel, "batch_size": batch},
            "capture_stats": capture_stats,
            "capture_parts": len(part_paths),
            "processed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "cache_version": 2,
        }
        meta.update(lyrics_meta)
        with open(os.path.join(tmpdir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2, ensure_ascii=False)

        final_dir = self.cache_dir(job["track_id"])
        old_dir = None
        if os.path.exists(final_dir):
            old_dir = f"{final_dir}.old-{int(time.time() * 1000)}"
            try:
                os.replace(final_dir, old_dir)
            except Exception:
                shutil.rmtree(final_dir, ignore_errors=True)
                old_dir = None
        try:
            os.replace(tmpdir, final_dir)
        except Exception:
            if old_dir and os.path.exists(old_dir) and not os.path.exists(final_dir):
                try:
                    os.replace(old_dir, final_dir)
                except Exception:
                    pass
            raise
        if old_dir:
            shutil.rmtree(old_dir, ignore_errors=True)
        stale_partial = None
        with self._lock:
            stale_partial = self._bg_partials.pop(job["track_id"], None)
        if stale_partial and stale_partial.get("tmpdir"):
            try:
                if os.path.abspath(stale_partial["tmpdir"]) != os.path.abspath(tmpdir):
                    shutil.rmtree(stale_partial["tmpdir"], ignore_errors=True)
            except Exception:
                pass
        self.log(
            f"[spotify-capture] cached '{title}': {seconds44:.1f}s "
            f"vocals+instrumental+video={bool(video_ok)} "
            f"lyrics={meta.get('selected_source', 'none')} -> {final_dir}"
        )
        try:
            self.enforce_limit(protected={job["track_id"]})
        except Exception:
            pass
