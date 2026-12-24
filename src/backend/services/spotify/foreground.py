"""Foreground Spotify capture sessions and VR monitor handoff."""

from __future__ import annotations

import os
import shutil
import time
from typing import Optional

from backend.services.media_ids import spotify_track_id
from backend.services.spotify.cache import capture_length_problem
from backend.services.spotify.compat import legacy_symbol
from backend.services.spotify.constants import MIN_PEAK, MIN_RECORD_SEC
from backend.services.spotify.session import SpotifyCaptureSession


class ForegroundMixin:
    """Foreground recording lifecycle, VR monitor helpers and playback guards."""

    # ---------- capture ----------
    def start_track(self, track, monitor: Optional[bool] = None) -> bool:
        with self._lock:
            if not self._enabled:
                return False
        track_id = spotify_track_id(getattr(track, "uri", None) or getattr(track, "url", ""))
        if not track_id:
            self.log(f"[spotify-capture] no track id for {getattr(track, 'title', track)!r}; capture skipped")
            return False

        # Finalize any previous active recording before routing/recording.
        if self._active is not None:
            self.stop_track(reason="next track")
        # Foreground capture owns Spotify and CABLE; yield background prefetch.
        self.suspend_background("foreground")

        tmpdir = None
        try:
            self._route_spotify_to_cable()
            from vr.rt_audio_harness import find_vb_cable_input

            input_dev = find_vb_cable_input(preferred_host_name="Windows WASAPI")
            if input_dev is None:
                raise RuntimeError("CABLE Output capture device not found")
            output_dev = None
            if monitor is not False:
                try:
                    output_dev = self._monitor_output_resolver()
                except Exception:
                    output_dev = None
            ts = int(time.time() * 1000)
            tmpdir = os.path.join(self.cache_root, f".tmp-{track_id}-{ts}-{os.getpid()}")
            os.makedirs(tmpdir, exist_ok=True)
            raw48 = os.path.join(tmpdir, "raw48.wav")
            session_cls = legacy_symbol("SpotifyCaptureSession", SpotifyCaptureSession)
            session = session_cls(
                input_device=input_dev,
                output_device=output_dev,
                record_path=raw48,
                monitor=(output_dev is not None and monitor is not False),
                log_fn=self.log,
            )
            session.start()
            entry = {
                "track_id": track_id,
                "title": getattr(track, "title", "") or "",
                "artist": getattr(track, "artist", "") or "",
                "uri": getattr(track, "uri", "") or "",
                "url": getattr(track, "url", "") or "",
                "duration": getattr(track, "duration", None),
                "tmpdir": tmpdir,
                "raw48": raw48,
                "session": session,
                "started_at": time.time(),
            }
            with self._lock:
                self._active = entry
            mon_txt = "speakers" if session.monitor else "no monitor"
            self.log(
                f"[spotify-capture] recording '{entry['title']}' — {entry['artist']} "
                f"(CABLE Output -> {mon_txt} + {raw48})"
            )
            return True
        except Exception as exc:
            self.log(f"[spotify-capture] start failed for {getattr(track, 'title', track)!r}: {exc}")
            self._restore_spotify()
            if tmpdir:
                shutil.rmtree(tmpdir, ignore_errors=True)
            self.resume_background("foreground")
            return False

    def invalidate_active(self, reason: str) -> bool:
        """Mark the active foreground capture as damaged (pause, seek) so
        stop_track discards it. False when nothing is being captured."""
        with self._lock:
            if self._active is None:
                return False
            self._active.setdefault("invalid_reason", str(reason))
        return True

    def stop_track(self, reason: str = "stop", process: bool = True, discard: bool = False):
        with self._lock:
            active = self._active
            self._active = None
        if active is None:
            return None
        session: SpotifyCaptureSession = active["session"]
        stats = {}
        try:
            stats = session.stop()
        except Exception as exc:
            self.log(f"[spotify-capture] stop session error: {exc}")
        try:
            self._restore_spotify()
        except Exception as exc:
            self.log(f"[spotify-capture] restore routing error: {exc}")

        tmpdir = active["tmpdir"]
        seconds = float(stats.get("seconds", 0.0) or 0.0)
        peak = float(stats.get("peak", 0.0) or 0.0)
        # Skipped part-way: even before trimming there is not enough audio.
        # No cooldown, so background prefetch can capture the whole track.
        incomplete = (
            capture_length_problem(seconds, active["duration"]) == "too short"
        )
        if (
            discard
            or not process
            or seconds < MIN_RECORD_SEC
            or peak < MIN_PEAK
            or incomplete
            or active.get("invalid_reason")
        ):
            shutil.rmtree(tmpdir, ignore_errors=True)
            why = "discarded"
            if not discard and active.get("invalid_reason"):
                why = f"damaged ({active['invalid_reason']})"
            elif not discard and not process:
                why = "not processed"
            elif not discard and process and seconds < MIN_RECORD_SEC:
                why = f"too short ({seconds:.1f}s)"
            elif not discard and process and peak < MIN_PEAK:
                why = "silent"
            elif not discard and incomplete:
                why = f"incomplete (track is {float(active['duration']):.1f}s)"
            self.log(
                f"[spotify-capture] stopped '{active['title']}' ({reason}): "
                f"{seconds:.1f}s peak={peak:.4f} -> {why}"
            )
            self.resume_background("foreground")
            return stats

        job = {
            "track_id": active["track_id"],
            "title": active["title"],
            "artist": active["artist"],
            "uri": active["uri"],
            "url": active["url"],
            "duration": active["duration"],
            "tmpdir": tmpdir,
            "raw48": active["raw48"],
            "stats": {
                "seconds": seconds,
                "peak": peak,
                "write_drops": stats.get("write_drops", 0),
                "monitor_underflows": stats.get("monitor_underflows", 0),
                "write_error": stats.get("write_error"),
            },
            "reason": reason,
        }
        with self._lock:
            self._pending_tracks.add(active["track_id"])
        self._jobs.put(job)
        self.log(
            f"[spotify-capture] stopped '{active['title']}' ({reason}): "
            f"{seconds:.1f}s peak={peak:.4f}; queued for separation"
        )
        self.resume_background("foreground")
        return stats

    def set_active_monitor(self, enabled: bool) -> bool:
        """Turn foreground-capture monitoring on/off while leaving the
        recording session running (used during VR live output)."""
        with self._lock:
            active = self._active
        session = active.get("session") if active else None
        if session is None:
            return False
        try:
            session.set_monitor(bool(enabled))
            return True
        except Exception:
            return False

    def resume_active_after_vr(self, monitor: bool = True) -> bool:
        """After VR routing restore, re-assert CABLE routing + monitor for a
        foreground capture that stayed active through VR ON."""
        with self._lock:
            active = self._active
        if active is None:
            return False
        try:
            self._route_spotify_to_cable()
        except Exception:
            pass
        session = active.get("session")
        if session is not None:
            try:
                session.set_monitor(bool(monitor))
            except Exception:
                pass
        return True

    def _start_uri_at(self, uri: str, start_pos_ms: int = 0) -> bool:
        try:
            return bool(self._start_uri_fn(uri, int(start_pos_ms)))
        except TypeError:
            if start_pos_ms:
                return False
            return bool(self._start_uri_fn(uri))

    def _ensure_spotify_stopped(self, session) -> bool:
        """Pause Spotify and confirm the capture stream actually goes quiet.
        Retries once if the first pause didn't take. Checking silence (rather
        than trusting the pause call) prevents restoring Spotify to speakers
        while desktop playback is still running."""
        pause_ok = False
        for _attempt in range(2):
            try:
                with self._pause_lock:
                    pause_ok = bool(self._pause_fn())
            except Exception as exc:
                pause_ok = False
                self.log(f"[spotify-capture] pause attempt error: {exc}")
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                try:
                    act = session.activity()
                except Exception:
                    break
                if act.get("audio_started"):
                    age = act.get("last_audio_age")
                    if age is None or age > 0.6:
                        return True
                elif pause_ok:
                    # Playback was started but no audio has reached the capture
                    # stream yet; silence cannot confirm the pause, so trust
                    # the explicit pause result instead of a missing age.
                    return True
                time.sleep(0.1)
        try:
            act = session.activity()
            if act.get("audio_started"):
                age = act.get("last_audio_age")
                return age is None or age > 0.5
        except Exception:
            pass
        return bool(pause_ok)
