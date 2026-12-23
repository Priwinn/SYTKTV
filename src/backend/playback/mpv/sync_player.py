"""Synced mpv video + sounddevice stem playback."""

import os
import subprocess
import threading
import time

from backend.playback.mpv.ipc import MpvPipeClient
from backend.playback.mpv.finder import find_mpv
from backend.playback.mpv.stem_engine import StemEngine

HARD_DRIFT_SEC = 0.080


class SyncPlayer:
    """Owns one mpv subprocess + one StemEngine; transport is unified.

    With video_path=None it runs audio-only (cached Spotify stems): no mpv
    window/subtitles, the StemEngine is the clock and EOF comes from the
    engine itself.
    """

    def __init__(self, controller, video_path, vocals_path, inst_path,
                 subtitle_path=None, output_device=None, on_eof=None,
                 title="SYTKTV", gain_scale=1.0, ref_peak=None, screen=None):
        self.gain_scale = float(gain_scale)
        self.ref_peak = float(ref_peak) if ref_peak else None
        self.controller = controller
        self.video_path = video_path
        self.vocals_path = vocals_path
        self.inst_path = inst_path
        self.subtitle_path = subtitle_path
        self.output_device = output_device
        self.on_eof = on_eof
        self.title = title
        try:
            self.screen = max(0, int(screen)) if screen is not None else None
        except Exception:
            self.screen = None
        self.engine = None
        self.mpv = None
        self.proc = None
        self.duration = None
        self._desired_playing = False
        self._stop = threading.Event()
        self._sync_thread = None
        self._eof_notified = False
        self.died = False  # mpv window closed or process gone

    def start(self):
        if self.video_path:
            exe = find_mpv()
            if not exe:
                raise RuntimeError("mpv not found (install mpv to use preprocessed playback)")
            pipe = rf"\\.\pipe\sytktv-mpv-{os.getpid()}-{threading.get_ident()}"
            args = [
                exe, "--no-audio", "--pause", "--keep-open=yes", "--fullscreen=yes",
                f"--input-ipc-server={pipe}",
                f"--title={self.title}",
            ]
            if self.screen is not None:
                args.append(f"--fs-screen={self.screen}")
                args.append(f"--screen={self.screen}")
            if self.subtitle_path and os.path.exists(self.subtitle_path):
                args.append(f"--sub-file={self.subtitle_path}")
            args.append(self.video_path)
            self.proc = subprocess.Popen(
                args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            self.mpv = MpvPipeClient(pipe)
            try:
                self.mpv.connect(timeout_sec=20)
                self.duration = float(self.mpv.get("duration") or 0) or None
            except Exception:
                self._cleanup_processes()
                raise
        else:
            self.mpv = None
            self.proc = None
        try:
            self.engine = StemEngine(
                self.controller, self.vocals_path, self.inst_path,
                output_device=self.output_device,
                loudness_scale=self.gain_scale,
                ref_peak=getattr(self, "ref_peak", None),
            )
            self.engine.start()
            if self.duration is None:
                self.duration = float(self.engine.duration) or None
        except Exception:
            self._cleanup_processes()
            raise
        self._sync_thread = threading.Thread(
            target=self._sync_loop if self.mpv is not None else self._audio_sync_loop,
            daemon=True, name="mpv-stem-sync",
        )
        self._sync_thread.start()
        return self

    def _audio_sync_loop(self):
        while not self._stop.is_set():
            try:
                if self.engine is not None and self._desired_playing and self.engine.eof:
                    self._notify_eof()
                    break
            except Exception:
                pass
            time.sleep(0.05)

    def _mpv_gone(self) -> bool:
        if self.proc is not None and self.proc.poll() is not None:
            return True
        return getattr(self.mpv, "_alive", True) is False

    def _handle_mpv_death(self):
        """Window closed or mpv crashed: silence the stems at once and report
        the track as ended early."""
        print("[mpv-player] mpv closed; ending this track")
        self.died = True
        engine = self.engine
        if engine is not None:
            engine.playing = False
            try:
                engine.stop()
            except Exception:
                pass
        self._notify_eof()

    def _sync_loop(self):
        while not self._stop.is_set():
            if self._mpv_gone():
                self._handle_mpv_death()
                return
            try:
                msg = self.mpv.poll_event()
                if msg and msg.get("event") == "end-file":
                    self._notify_eof()
                mpv_t = self.mpv.get("time-pos")
                if mpv_t is None:
                    time.sleep(0.1)
                    continue
                mpv_t = float(mpv_t)
                paused = bool(self.mpv.get("pause"))
                if paused:
                    # mpv --keep-open=yes pauses at end-of-file. The stem
                    # engine may be a hair behind, so EOF must be detected
                    # from mpv's eof-reached flag; otherwise the paused
                    # branch parks the engine just short of its end and the
                    # next queued track never advances.
                    eof_reached = False
                    try:
                        eof_reached = bool(self.mpv.get("eof-reached"))
                    except Exception:
                        eof_reached = False
                    if eof_reached and self._desired_playing:
                        self._notify_eof()
                        if self._stop.is_set():
                            break
                        continue
                stem_t = self.engine.time()
                drift = mpv_t - stem_t
                if paused:
                    # Covers mpv-UI pause too: silence stems, park at mpv pos.
                    self.engine.playing = False
                    if abs(drift) > 0.020:
                        self.engine.seek(mpv_t)
                    self.engine.rate = 1.0
                elif self._desired_playing:
                    self.engine.playing = True
                    if self.engine.eof or (
                        self.duration and mpv_t >= self.duration - 0.05
                    ):
                        self._notify_eof()
                    elif abs(drift) > HARD_DRIFT_SEC:
                        self.engine.seek(mpv_t)
                    else:
                        self.engine.rate = 1.0 + max(
                            -0.02, min(0.02, drift * 0.5)
                        )
            except Exception:
                if self._stop.is_set():
                    break
                if self._mpv_gone():
                    continue  # handled at the top of the loop
                # Pipe hiccup: brief backoff, keep trying until stopped.
                time.sleep(0.2)
            time.sleep(0.1)

    def _notify_eof(self):
        if self._eof_notified or self._stop.is_set():
            return  # stop() is not the end of the track
        self._eof_notified = True
        self._desired_playing = False
        if self.engine:
            self.engine.playing = False
        if self.on_eof:
            try:
                self.on_eof()
            except Exception as e:
                print(f"[mpv-player] on_eof callback failed: {e}")

    # --- unified transport ---
    def seek(self, t):
        t = max(0.0, float(t))
        if self.duration:
            t = min(t, self.duration - 0.1)
        if self.mpv is not None:
            self.mpv.command("seek", t, "absolute")
        if self.engine is not None:
            self.engine.seek(t)

    def play(self):
        self._desired_playing = True
        if self.engine is not None:
            self.engine.playing = True
        if self.mpv is not None:
            self.mpv.set("pause", False)

    def pause(self):
        self._desired_playing = False
        if self.mpv is not None:
            self.mpv.set("pause", True)
        if self.engine is not None:
            self.engine.playing = False

    @property
    def playing(self):
        return self._desired_playing

    def set_screen(self, index):
        """Move active mpv playback to the given monitor index."""
        if self.mpv is None:
            return
        try:
            idx = max(0, int(index))
        except Exception:
            return
        self.screen = idx
        try:
            self.mpv.set("fs-screen", idx)
            self.mpv.set("screen", idx)
            is_fs = False
            try:
                is_fs = bool(self.mpv.get("fullscreen"))
            except Exception:
                is_fs = False
            if is_fs:
                self.mpv.command("set", "fullscreen", "no")
                time.sleep(0.05)
                self.mpv.command("set", "fullscreen", "yes")
        except Exception as e:
            print(f"[mpv-player] set_screen failed: {e}", flush=True)

    def set_sub_delay(self, sec):
        """Subtitle offset in seconds (extension offset mirror)."""
        if self.mpv is None:
            return
        try:
            self.mpv.set("sub-delay", float(sec))
        except Exception:
            pass

    def set_subtitle(self, path):
        """Replace external subtitle tracks with `path` (None = no subs)."""
        if self.mpv is None:
            return
        try:
            tracks = self.mpv.get("track-list") or []
            for tr in tracks:
                if tr.get("type") == "sub" and tr.get("external"):
                    try:
                        self.mpv.command("sub-remove", tr.get("id"))
                    except Exception:
                        pass
            if path:
                self.mpv.command("sub-add", path, "select")
        except Exception as e:
            print(f"[mpv-player] set_subtitle failed: {e}", flush=True)

    def stop(self):
        self._stop.set()
        self._cleanup_processes()

    def _cleanup_processes(self):
        try:
            if self.mpv:
                self.mpv.set("pause", True)
        except Exception:
            pass
        try:
            if self.mpv:
                self.mpv.command("quit", timeout=3)
        except Exception:
            pass
        if self.engine:
            self.engine.stop()
            self.engine = None
        if self.mpv:
            self.mpv.close()
            self.mpv = None
        if self.proc:
            try:
                self.proc.wait(timeout=3)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            self.proc = None
