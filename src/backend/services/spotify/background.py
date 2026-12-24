"""Background prefetch capture through idle desktop Spotify."""

from __future__ import annotations

import os
import shutil
import time

from backend.services.media_ids import spotify_track_id
from backend.services.spotify.compat import legacy_symbol
from backend.services.spotify.constants import (
    MAX_BG_LENGTH_REJECTS,
    MIN_PEAK,
    MIN_RECORD_SEC,
    _BackgroundYield,
)
from backend.services.spotify.desktop_audio import (
    _foreground_window,
    _restore_foreground,
    spotify_external_playing,
)
from backend.services.spotify.session import SpotifyCaptureSession


class BackgroundMixin:
    """Background prefetch loop and capture execution."""

    # ---------- background prefetch (idle desktop Spotify) ----------
    def _should_yield_background(self) -> bool:
        if self._shutdown_flag.is_set():
            return True
        with self._lock:
            if not self._enabled or self._bg_preempt.is_set() or self._bg_hold_reasons:
                return True
        if self._busy_provider is not None:
            try:
                if self._busy_provider():
                    return True
            except Exception:
                pass
        return False

    def _pick_background_track(self):
        if self._queue_provider is None:
            return None
        try:
            items = list(self._queue_provider() or [])
        except Exception:
            return None
        now = time.time()
        with self._lock:
            busy_ids = set(self._pending_tracks)
            if self._active:
                busy_ids.add(str(self._active.get("track_id", "")))
            if self._bg_active:
                busy_ids.add(str(self._bg_active.get("track_id", "")))
        for track in items:
            try:
                if getattr(track, "platform", None) != "spotify":
                    continue
                sid = spotify_track_id(
                    getattr(track, "uri", None) or getattr(track, "url", "") or ""
                )
                if not sid or sid in busy_ids or self.is_cached(sid):
                    continue
                if self._bg_length_rejects.get(sid, 0) >= MAX_BG_LENGTH_REJECTS:
                    continue
                failed = self._bg_failed.get(sid)
                if failed and now - failed < 300.0:
                    continue
                return track
            except Exception:
                continue
        return None

    def _background_loop(self) -> None:
        while not self._shutdown_flag.is_set():
            self._bg_wake.wait(1.0)
            self._bg_wake.clear()
            if self._shutdown_flag.is_set():
                break
            if self._should_yield_background():
                continue
            with self._lock:
                if self._pending_tracks:
                    continue
            external_playing = legacy_symbol(
                "spotify_external_playing", spotify_external_playing
            )
            if external_playing():
                continue
            if not self._within_cache_limit():
                self.enforce_limit()
            track = self._pick_background_track()
            if track is None:
                continue
            sid = spotify_track_id(
                getattr(track, "uri", None) or getattr(track, "url", "") or ""
            )
            if not sid or self.is_cached(sid):
                continue
            if not self._ensure_space_for_upcoming(sid):
                continue
            with self._lock:
                if (
                    self._shutdown_flag.is_set()
                    or not self._enabled
                    or self._bg_hold_reasons
                    or self._bg_preempt.is_set()
                    or self._active is not None
                    or self._bg_active is not None
                ):
                    continue
                self._bg_active = {
                    "track_id": sid,
                    "title": getattr(track, "title", "") or "",
                }
                self._bg_idle.clear()
            try:
                self._run_background_capture(track, sid)
            except Exception as exc:
                self.log(
                    f"[spotify-capture] background capture error for "
                    f"{getattr(track, 'title', track)!r}: {exc}"
                )
            finally:
                with self._lock:
                    self._bg_active = None
                self._bg_idle.set()

    def _run_background_capture(self, track, sid: str, _allow_restart_fallback: bool = True) -> None:
        title = getattr(track, "title", "") or sid
        artist = getattr(track, "artist", "") or ""
        uri = getattr(track, "uri", None) or f"spotify:track:{sid}"
        expected = None
        try:
            if getattr(track, "duration", None) and float(track.duration) > 0:
                expected = float(track.duration)
        except Exception:
            expected = None
        if self._should_yield_background():
            return

        # Resume a partial recording left by a previous preemption (VR ON,
        # foreground Spotify capture, etc.) instead of restarting the track.
        partial = None
        with self._lock:
            partial = self._bg_partials.get(sid)
        if partial is not None:
            p_parts = list(partial.get("parts") or [])
            if not p_parts or not all(os.path.exists(p) for p in p_parts):
                self._discard_partial(sid, remove_dir=True)
                partial = None
            elif expected is None and partial.get("expected_duration"):
                try:
                    expected = float(partial["expected_duration"])
                except Exception:
                    pass
        if partial is not None:
            tmpdir = partial["tmpdir"]
            parts = list(partial.get("parts") or [])
            start_offset = float(partial.get("resume_sec", 0.0) or 0.0)
            if expected:
                start_offset = min(start_offset, max(0.0, expected - 0.05))
            resuming = start_offset > 0.05
        else:
            tmpdir = os.path.join(
                self.cache_root, f".tmp-{sid}-bg-{int(time.time() * 1000)}-{os.getpid()}"
            )
            parts = []
            start_offset = 0.0
            resuming = False
        part_name = "raw48.wav" if not parts else f"raw48_p{len(parts) + 1}.wav"
        raw48 = os.path.join(tmpdir, part_name)
        session = None
        playback_started = False
        foreground_window = legacy_symbol("_foreground_window", _foreground_window)
        restore_foreground = legacy_symbol("_restore_foreground", _restore_foreground)
        prev_fg = foreground_window()
        try:
            try:
                self._route_spotify_to_cable()
            except Exception as exc:
                self.log(f"[spotify-capture] background routing failed for '{title}': {exc}")
                self._bg_failed[sid] = time.time()
                return
            from vr.rt_audio_harness import find_vb_cable_input

            input_dev = find_vb_cable_input(preferred_host_name="Windows WASAPI")
            if input_dev is None:
                raise RuntimeError("CABLE Output capture device not found")
            os.makedirs(tmpdir, exist_ok=True)
            session_cls = legacy_symbol("SpotifyCaptureSession", SpotifyCaptureSession)
            session = session_cls(
                input_device=input_dev,
                output_device=None,
                record_path=raw48,
                monitor=False,
                log_fn=self.log,
            )
            session.start()
            with self._lock:
                if self._bg_active is not None:
                    self._bg_active["session"] = session
                    self._bg_active["expected_duration"] = expected
                    self._bg_active["progress_base_sec"] = start_offset
            start_ms = int(round(max(0.0, start_offset) * 1000.0))
            started_ok = self._start_uri_at(uri, start_ms)
            if not started_ok and resuming and _allow_restart_fallback:
                # Playback callback can't seek (e.g. browser-hybrid fallback):
                # discard the partial and restart cleanly from the beginning.
                self.log(
                    f"[spotify-capture] could not resume '{title}' at {start_offset:.1f}s; "
                    "restarting from beginning"
                )
                if session is not None:
                    try:
                        session.stop()
                    except Exception:
                        pass
                    session = None
                with self._lock:
                    if self._bg_active is not None:
                        self._bg_active["session"] = None
                    self._bg_partials.pop(sid, None)
                shutil.rmtree(tmpdir, ignore_errors=True)
                self._clear_progress(sid)
                restore_foreground(prev_fg)
                self._run_background_capture(track, sid, _allow_restart_fallback=False)
                return
            if not started_ok:
                raise RuntimeError("could not start Spotify playback")
            playback_started = True
            with self._lock:
                self._bg_playback_owned = True
                self._bg_playback_started = True
            if resuming:
                self.log(
                    f"[spotify-capture] background resuming '{title}' at {start_offset:.1f}s "
                    f"(silent via CABLE; monitor off)"
                )
            else:
                self.log(
                    f"[spotify-capture] background capturing '{title}' — {artist} "
                    f"(silent via CABLE; monitor off)"
                )
            # Wait for actual audio onset (Spotify startup/loading latency).
            onset_deadline = time.monotonic() + 15.0
            started = False
            while time.monotonic() < onset_deadline:
                restore_foreground(prev_fg)
                if self._should_yield_background():
                    raise _BackgroundYield()
                if session.activity().get("audio_started"):
                    started = True
                    break
                time.sleep(0.1)
            restore_foreground(prev_fg)
            if not started:
                raise RuntimeError("no audio detected from Spotify playback")
            remaining = max(0.25, expected - start_offset) if expected else None
            target = max(0.25, remaining - 0.15) if remaining is not None else None
            wait_start = time.monotonic()
            hard_timeout = ((remaining or 180.0) + 30.0) if expected else 180.0
            while True:
                if self._should_yield_background():
                    raise _BackgroundYield()
                restore_foreground(prev_fg)
                act = session.activity()
                elapsed = float(act.get("elapsed_since_start", 0.0) or 0.0)
                if expected:
                    if elapsed >= target:
                        break
                else:
                    age = act.get("last_audio_age")
                    if age is not None and age > 2.0 and elapsed > 0.5:
                        break
                if time.monotonic() - wait_start >= hard_timeout:
                    break
                time.sleep(0.1)
            stopped = self._ensure_spotify_stopped(session)
            stats = session.stop()
            session = None
            with self._lock:
                if self._bg_active is not None:
                    self._bg_active["session"] = None
            restore_foreground(prev_fg)
            if stopped:
                self._bg_pause_unknown = False
                with self._lock:
                    self._bg_playback_owned = False
                    self._bg_playback_started = False
            else:
                self._bg_pause_unknown = True
                self.log(
                    "[spotify-capture] WARNING: desktop Spotify did not pause; "
                    "staying on CABLE (silent)"
                )
            # Keep Spotify routed to CABLE while background prefetch is
            # enabled: even if desktop Spotify resumes/advances, it stays
            # silent on the virtual cable rather than leaking to speakers.
            seconds = float(stats.get("seconds", 0.0) or 0.0)
            peak = float(stats.get("peak", 0.0) or 0.0)
            cur_active = self._part_active_seconds(raw48) if os.path.exists(raw48) else 0.0
            all_parts = list(parts)
            if cur_active >= 0.25 and os.path.exists(raw48):
                all_parts.append(raw48)
            else:
                try:
                    os.remove(raw48)
                except Exception:
                    pass
            total_active = start_offset + cur_active
            if not all_parts or total_active < MIN_RECORD_SEC or peak < MIN_PEAK:
                with self._lock:
                    self._bg_partials.pop(sid, None)
                shutil.rmtree(tmpdir, ignore_errors=True)
                self._bg_failed[sid] = time.time()
                self.log(
                    f"[spotify-capture] background skipped '{title}': "
                    f"{total_active:.1f}s peak={peak:.4f}"
                )
                return
            with self._lock:
                self._bg_partials.pop(sid, None)
            job = {
                "track_id": sid,
                "title": title,
                "artist": artist,
                "uri": uri,
                "url": getattr(track, "url", "") or "",
                "duration": getattr(track, "duration", None),
                "expected_duration": expected,
                "background": True,
                "tmpdir": tmpdir,
                "raw48": all_parts[-1],
                "raw48_parts": all_parts,
                "stats": {
                    "seconds": seconds,
                    "peak": peak,
                    "write_drops": stats.get("write_drops", 0),
                    "monitor_underflows": 0,
                    "write_error": stats.get("write_error"),
                    "parts": len(all_parts),
                    "resumed_from": round(start_offset, 3) if resuming else 0.0,
                },
                "reason": "background prefetch",
            }
            with self._lock:
                self._pending_tracks.add(sid)
            self._set_progress(sid, "Separator", None)
            self._jobs.put(job)
            self.log(
                f"[spotify-capture] background pulled '{title}': "
                f"{total_active:.1f}s ({len(all_parts)} part(s)) — queued for separation"
            )
        except _BackgroundYield:
            stopped = True
            if session is not None and playback_started:
                try:
                    stopped = self._ensure_spotify_stopped(session)
                except Exception:
                    stopped = False
            if session is not None:
                try:
                    session.stop()
                except Exception:
                    pass
                session = None
            with self._lock:
                if self._bg_active is not None:
                    self._bg_active["session"] = None
            self._clear_progress(sid)
            if not stopped:
                self._bg_pause_unknown = True
                self.log(
                    "[spotify-capture] WARNING: desktop Spotify did not pause on yield; "
                    "staying on CABLE (silent)"
                )
            else:
                with self._lock:
                    self._bg_playback_owned = False
                    self._bg_playback_started = False
            restore_foreground(prev_fg)
            resumable = self._enabled and not self._shutdown_flag.is_set()
            saved = False
            if resumable:
                cur_sec = self._part_active_seconds(raw48) if os.path.exists(raw48) else 0.0
                new_parts = list(parts)
                if cur_sec >= 0.25 and os.path.exists(raw48):
                    new_parts.append(raw48)
                    new_resume = start_offset + cur_sec
                else:
                    try:
                        os.remove(raw48)
                    except Exception:
                        pass
                    new_resume = start_offset
                if new_parts and new_resume >= 0.05:
                    if expected:
                        new_resume = min(new_resume, max(0.0, expected - 0.05))
                    info = {
                        "tmpdir": tmpdir,
                        "parts": new_parts,
                        "resume_sec": new_resume,
                        "expected_duration": expected,
                        "title": title,
                        "artist": artist,
                        "uri": uri,
                        "url": getattr(track, "url", "") or "",
                        "duration": getattr(track, "duration", None),
                    }
                    with self._lock:
                        self._bg_partials[sid] = info
                    saved = True
                    self.log(
                        f"[spotify-capture] background yielded '{title}' "
                        f"(saved {new_resume:.1f}s for resume)"
                    )
            if not saved:
                with self._lock:
                    self._bg_partials.pop(sid, None)
                shutil.rmtree(tmpdir, ignore_errors=True)
                self.log(f"[spotify-capture] background yielded '{title}'")
        except Exception as exc:
            stopped = True
            if session is not None and playback_started:
                try:
                    stopped = self._ensure_spotify_stopped(session)
                except Exception:
                    stopped = False
            if session is not None:
                try:
                    session.stop()
                except Exception:
                    pass
                session = None
            with self._lock:
                if self._bg_active is not None:
                    self._bg_active["session"] = None
            self._clear_progress(sid)
            if not stopped:
                self._bg_pause_unknown = True
                self.log(
                    "[spotify-capture] WARNING: desktop Spotify did not pause after error; "
                    "staying on CABLE (silent)"
                )
            else:
                with self._lock:
                    self._bg_playback_owned = False
                    self._bg_playback_started = False
            restore_foreground(prev_fg)
            with self._lock:
                self._bg_partials.pop(sid, None)
            shutil.rmtree(tmpdir, ignore_errors=True)
            self._bg_failed[sid] = time.time()
            self.log(f"[spotify-capture] background capture failed for '{title}': {exc}")
