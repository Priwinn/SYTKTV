"""mpv muted-video + sounddevice stem-bus synced player.

mpv plays the (preprocessed) video file muted — it is the video clock.
Audio comes from a sounddevice engine mixing the Demucs vocal/instrumental
stems with gains from the shared StemMixController (the Next Up Voice Mix
slider), so the mix changes live. A sync thread polls mpv ``time-pos``:
small drift gets a playback-rate nudge; large drift hard-seeks the stems.
Manual transport in mpv's own UI (pause/seek bar) is followed the same way.
Seek commands issued here move both engines together.

Requires a local mpv binary (PATH or Program Files). Callers must fall back
to browser playback when mpv is unavailable or startup fails.
"""

import os
import shutil
import subprocess
import threading
import time

import numpy as np
import soundfile as sf
import sounddevice as sd

from backend.services.mpv_ipc import MpvPipeClient

HARD_DRIFT_SEC = 0.080


def find_mpv():
    """Locate mpv.exe (PATH, then standard install dirs). None if absent."""
    w = shutil.which("mpv")
    if w:
        return w
    for cand in (
        r"C:\Program Files\MPV Player\mpv.exe",
        r"C:\Program Files (x86)\MPV Player\mpv.exe",
    ):
        if os.path.exists(cand):
            return cand
    return None


class StemEngine:
    """Streams vocals/instrumental stems mixed by StemMixController gains."""

    def __init__(self, controller, vocals_path, inst_path, output_device=None,
                 loudness_scale=1.0, ref_peak=None):
        # Final gain = pre_gain (peak-matched to the original unity mix at
        # the current slider position) x loudness_scale (cache mean peak
        # matching). No fixed master headroom.
        self.loudness_scale = float(loudness_scale)
        self._pre_gain = 1.0
        self._ref_peak = float(ref_peak) if ref_peak else None
        self._watch_stop = threading.Event()
        self._watcher = None
        self.controller = controller
        voc, self.sr = sf.read(vocals_path, always_2d=True, dtype="float32")
        inst, sr2 = sf.read(inst_path, always_2d=True, dtype="float32")
        if sr2 != self.sr:
            raise ValueError(f"stem sample rates differ: {self.sr} vs {sr2}")
        n = min(len(voc), len(inst))
        self.voc = np.ascontiguousarray(voc[:n])
        self.inst = np.ascontiguousarray(inst[:n])
        self.n = n
        self.duration = n / self.sr
        self._pos = 0.0  # fractional sample position (audio-thread owned)
        self._pending_seek = None
        self._fade_left = 0
        self.rate = 1.0
        self.playing = False
        self.eof = False
        self.output_device = output_device
        self.stream = None

    def seek(self, t_sec):
        self._pending_seek = float(t_sec) * self.sr
        self.rate = 1.0
        self.eof = False

    def time(self):
        if self._pending_seek is not None:
            return self._pending_seek / self.sr
        return self._pos / self.sr

    def _mix_peak(self, gv, gi):
        peak = 0.0
        step = 1 << 20
        for s in range(0, self.n, step):
            mix = self.voc[s:s + step] * gv + self.inst[s:s + step] * gi
            if mix.size:
                peak = max(peak, float(abs(mix).max()))
        return peak

    def _compute_pre_gain(self, gv, gi):
        """Scale so this mix position's peak matches the original
        unity-mix peak (before cache loudness scaling)."""
        ref = self._ref_peak
        if ref is None:
            ref = self._mix_peak(1.0, 1.0)
            self._ref_peak = ref
        peak = self._mix_peak(gv, gi)
        if peak <= 1e-9 or not ref:
            return 1.0
        return max(0.25, min(4.0, ref / peak))

    def _norm_watcher(self):
        last = None
        while not self._watch_stop.is_set():
            try:
                gv, gi = self.controller.get_gains()
                if last is None or abs(gv - last[0]) > 0.005 or abs(gi - last[1]) > 0.005:
                    self._pre_gain = self._compute_pre_gain(gv, gi)
                    last = (gv, gi)
            except Exception:
                pass
            time.sleep(0.1)

    def start(self):
        # Initial pre-gain from the current slider position, then watch
        # for slider moves (recompute off the audio thread).
        try:
            gv0, gi0 = self.controller.get_gains()
            self._pre_gain = self._compute_pre_gain(gv0, gi0)
        except Exception:
            self._pre_gain = 1.0
        self._watch_stop.clear()
        self._watcher = threading.Thread(
            target=self._norm_watcher, daemon=True, name="stem-norm-watch"
        )
        self._watcher.start()
        # Some endpoints reject the stem sample rate; fall back to the
        # device default rate (callback advances by the sr ratio).
        device_candidates = []
        if self.output_device is not None:
            device_candidates.append(self.output_device)
        device_candidates.append(None)
        last_error = None
        for dev in device_candidates:
            rates = [self.sr]
            try:
                if dev is not None:
                    default_sr = int(sd.query_devices(dev)["default_samplerate"])
                else:
                    default_sr = int(sd.query_default_device(kind="output")["default_samplerate"])
                if default_sr and default_sr not in rates:
                    rates.append(default_sr)
            except Exception:
                pass
            for sr_try in rates:
                kwargs = dict(
                    samplerate=sr_try, channels=2, callback=self._cb,
                    blocksize=1024, latency="high",
                )
                if dev is not None:
                    kwargs["device"] = dev
                try:
                    stream = sd.OutputStream(**kwargs)
                    stream.start()
                except Exception as e:  # PortAudioError: try next combo
                    last_error = e
                    continue
                self.stream = stream
                # Stem samples consumed per output frame at rate 1.0.
                self._out_ratio = float(self.sr) / float(sr_try)
                return
        raise RuntimeError(f"could not open stem output stream: {last_error}")

    def stop(self):
        self._watch_stop.set()
        if self.stream:
            try:
                self.stream.stop()
            except Exception:
                pass
            try:
                self.stream.close()
            except Exception:
                pass
            self.stream = None

    def _cb(self, outdata, frames, time_info, status):
        if not self.playing:
            outdata[:] = 0
            return
        if self._pending_seek is not None:
            self._pos = min(max(self._pending_seek, 0.0), float(self.n - 1))
            self._pending_seek = None
            self._fade_left = int(0.02 * self.sr)  # 20ms anti-click fade
        step = frames * self.rate * getattr(self, "_out_ratio", 1.0)
        end = self._pos + step
        if end >= self.n - 2:
            self.eof = True
        idx = self._pos + np.arange(frames, dtype=np.float64) * (self.rate * getattr(self, "_out_ratio", 1.0))
        i0 = np.floor(idx).astype(np.int64)
        frac = (idx - i0).astype(np.float32)[:, None]
        i0c = np.clip(i0, 0, self.n - 2)
        gv, gi = self.controller.get_gains()
        v = self.voc[i0c] * (1.0 - frac) + self.voc[i0c + 1] * frac
        i = self.inst[i0c] * (1.0 - frac) + self.inst[i0c + 1] * frac
        out = (v * gv + i * gi) * (self._pre_gain * self.loudness_scale)
        valid = (idx <= self.n - 2)[:, None]
        out = np.where(valid, out, 0.0).astype(np.float32)
        if self._fade_left > 0:
            f = min(frames, self._fade_left)
            if self._fade_left <= frames:
                ramp = (np.arange(f, dtype=np.float32) / max(1, f))[:, None]
            else:
                ramp = (np.arange(frames, dtype=np.float32) / float(self._fade_left))[:, None]
            out[:f] *= ramp
            self._fade_left -= f
        outdata[:] = np.clip(out, -1.0, 1.0)
        self._pos = end


class SyncPlayer:
    """Owns one mpv subprocess + one StemEngine; transport is unified.

    With video_path=None it runs audio-only (cached Spotify stems): no mpv
    window/subtitles, the StemEngine is the clock and EOF comes from the
    engine itself.
    """

    def __init__(self, controller, video_path, vocals_path, inst_path,
                 subtitle_path=None, output_device=None, on_eof=None,
                 title="SYTKTV", gain_scale=1.0, ref_peak=None):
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
        self.engine = None
        self.mpv = None
        self.proc = None
        self.duration = None
        self._desired_playing = False
        self._stop = threading.Event()
        self._sync_thread = None
        self._eof_notified = False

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

    def _sync_loop(self):
        while not self._stop.is_set():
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
                # Pipe hiccup: brief backoff, keep trying until stopped.
                time.sleep(0.2)
            time.sleep(0.1)

    def _notify_eof(self):
        if self._eof_notified:
            return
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
