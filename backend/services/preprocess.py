"""YouTube preprocess cache: download video + Demucs stems + LRCLIB subs.

Tracks are processed by a background worker strictly in current queue
order (re-read every iteration), so GUI reordering/shuffling is honored
for the next pick. Processed entries live under
``data/preprocess_cache/<video_id>/``; eviction (oldest last-played
first) runs after playback ends and after each successful preprocess
when the cache exceeds the configured size limit.

The bgutil POT server (needed for full-length YouTube downloads) is
managed here: reused if already responding on 127.0.0.1:4416, otherwise
spawned lazily from ``tools/bgutil-pot-provider/server`` via Deno and
owned by this process. On Windows the owned server is placed in a Job
Object with kill-on-close, so it cannot outlive the app even if the app
exits via ``os._exit``; ``stop()`` also terminates it explicitly.
"""

import glob
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_VIDEO_ID_PATTERNS = [
    re.compile(r"[?&]v=([\w-]{6,})"),
    re.compile(r"youtu\.be/([\w-]{6,})"),
    re.compile(r"/(?:shorts|live|embed|v)/([\w-]{6,})"),
]
FAILED_RETRY_SEC = 300.0
POT_PORT = 4416


def youtube_video_id(url):
    """Extract a YouTube video id from common URL shapes, or None."""
    if not url:
        return None
    for pat in _VIDEO_ID_PATTERNS:
        m = pat.search(url)
        if m:
            return m.group(1)
    return None


def _find_deno():
    env = os.getenv("SYTKTV_DENO_PATH", "").strip()
    if env and os.path.exists(env):
        return env
    w = shutil.which("deno")
    if w:
        return w
    for cand in glob.glob(os.path.expandvars(
            r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\DenoLand.Deno_*\deno.exe")):
        return cand
    return None


class _KillOnCloseJob:
    """Windows Job Object with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE (best effort)."""

    def __init__(self):
        self.handle = None
        try:
            import ctypes

            class BASIC_LIMIT(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTime", ctypes.c_int64),
                    ("PerJobUserTime", ctypes.c_int64),
                    ("LimitFlags", ctypes.c_ulong),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", ctypes.c_ulong),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", ctypes.c_ulong),
                    ("SchedulingClass", ctypes.c_ulong),
                ]

            k32 = ctypes.windll.kernel32
            k32.CreateJobObjectW.restype = ctypes.c_void_p
            job = k32.CreateJobObjectW(None, None)
            if not job:
                return
            info = BASIC_LIMIT()
            info.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k32.SetInformationJobObject(job, 2, ctypes.byref(info), ctypes.sizeof(info)):
                k32.CloseHandle(job)
                return
            self.handle = job
            self._k32 = k32
        except Exception:
            self.handle = None

    def assign(self, popen):
        if not self.handle:
            return False
        try:
            h = getattr(popen, "_handle", None)
            if not h:
                return False
            return bool(self._k32.AssignProcessToJobObject(self.handle, h))
        except Exception:
            return False

    def close(self):
        if self.handle:
            try:
                self._k32.CloseHandle(self.handle)
            except Exception:
                pass
            self.handle = None


class PreprocessManager:
    def __init__(self, queue_provider, on_status_change=None):
        """queue_provider() -> list of Track-like objects in current order."""
        self._queue_provider = queue_provider
        self._on_status_change = on_status_change
        self.root = os.getenv("SYTKTV_PREPROCESS_CACHE_DIR", "").strip() or os.path.join(
            _REPO_ROOT, "data", "preprocess_cache"
        )
        os.makedirs(self.root, exist_ok=True)
        try:
            self.height = int(os.getenv("SYTKTV_PREPROCESS_HEIGHT", "720") or 720)
        except ValueError:
            self.height = 720
        try:
            self.cache_mb = int(os.getenv("SYTKTV_PREPROCESS_CACHE_MB", "2048") or 2048)
        except ValueError:
            self.cache_mb = 2048
        self._mu = threading.Lock()
        self._ready = set()
        self._failed = {}  # video_id -> epoch of last failure
        self._processing = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self._pot_proc = None
        self._pot_owned = False
        self._pot_job = None
        self._pot_log = None
        self._demucs_model = None
        self._scan_ready()

    # ---------- cache bookkeeping ----------
    def _entry_dir(self, vid):
        return os.path.join(self.root, vid)

    def _scan_ready(self):
        try:
            for name in os.listdir(self.root):
                if self.is_ready(name):
                    self._ready.add(name)
        except Exception:
            pass

    def entry_paths(self, vid):
        d = self._entry_dir(vid)
        return {
            "dir": d,
            "video": os.path.join(d, "video.mp4"),
            "vocals": os.path.join(d, "vocals.wav"),
            "instrumental": os.path.join(d, "instrumental.wav"),
            "subs": os.path.join(d, "subs.ass"),
            "meta": os.path.join(d, "meta.json"),
        }

    def is_ready(self, vid):
        if not vid:
            return False
        p = self.entry_paths(vid)
        return all(
            os.path.exists(p[k]) and os.path.getsize(p[k]) > 0
            for k in ("video", "vocals", "instrumental")
        )

    def ready_ids(self):
        with self._mu:
            # cheap external-change reconciliation
            fresh = {v for v in list(self._ready) if self.is_ready(v)}
            self._ready = fresh
            return set(fresh)

    def is_processing(self, vid):
        return self._processing == vid

    def _entry_size(self, vid):
        d = self._entry_dir(vid)
        total = 0
        try:
            for fn in os.listdir(d):
                fp = os.path.join(d, fn)
                if os.path.isfile(fp):
                    total += os.path.getsize(fp)
        except Exception:
            pass
        return total

    def total_size(self):
        try:
            return sum(self._entry_size(n) for n in os.listdir(self.root))
        except Exception:
            return 0

    def _read_meta(self, vid):
        try:
            with open(self.entry_paths(vid)["meta"], encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def mark_played(self, vid):
        if not vid or not self.is_ready(vid):
            return
        meta = self._read_meta(vid)
        meta["last_played_at"] = time.time()
        try:
            with open(self.entry_paths(vid)["meta"], "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=1)
        except Exception:
            pass

    def enforce_limit(self, protected=()):
        """Delete oldest entries (by last played) until under the size cap."""
        limit = int(self.cache_mb or 0) * 1024 * 1024
        if limit <= 0:
            return
        protected = set(protected or ())
        try:
            names = [n for n in os.listdir(self.root) if os.path.isdir(self._entry_dir(n))]
        except Exception:
            return
        total = sum(self._entry_size(n) for n in names)

        def sort_key(vid):
            meta = self._read_meta(vid)
            return float(meta.get("last_played_at") or meta.get("processed_at") or 0)

        for vid in sorted(names, key=sort_key):
            if total <= limit:
                break
            if vid in protected or vid == self._processing:
                continue
            size = self._entry_size(vid)
            try:
                shutil.rmtree(self._entry_dir(vid), ignore_errors=True)
                print(f"[preprocess] evicted {vid} ({size/1e6:.0f}MB) over cache limit", flush=True)
            finally:
                total -= size
                with self._mu:
                    self._ready.discard(vid)

    # ---------- settings (called from GUI thread) ----------
    def set_height(self, height):
        try:
            self.height = int(height)
        except Exception:
            pass

    def set_cache_mb(self, mb, protected=()):
        try:
            self.cache_mb = max(100, int(mb))
        except Exception:
            return
        self.enforce_limit(protected=protected)

    # ---------- worker ----------
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._worker_loop, daemon=True, name="preprocess-worker"
        )
        self._thread.start()
        print("[preprocess] worker started", flush=True)

    def wake(self):
        self._wake.set()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None
        self.stop_pot_server()

    def _pick_next(self, queue):
        now = time.time()
        for track in queue:
            if getattr(track, "platform", None) != "youtube":
                continue
            vid = youtube_video_id(getattr(track, "url", "") or "")
            if not vid or vid == self._processing or self.is_ready(vid):
                continue
            failed_at = self._failed.get(vid)
            if failed_at and now - failed_at < FAILED_RETRY_SEC:
                continue
            return track, vid
        return None, None

    def _worker_loop(self):
        while not self._stop.is_set():
            track = vid = None
            try:
                queue = self._queue_provider() or []
                track, vid = self._pick_next(queue)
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

    # ---------- POT server (bgutil) ----------
    def _pot_responding(self, timeout=0.5):
        try:
            with socket.create_connection(("127.0.0.1", POT_PORT), timeout=timeout):
                return True
        except Exception:
            return False

    def _pot_server_home(self):
        env = os.getenv("SYTKTV_BGUTIL_HOME", "").strip()
        candidates = []
        if env:
            candidates.append(env)
        candidates.append(os.path.join(_REPO_ROOT, "tools", "bgutil-pot-provider", "server"))
        for cand in candidates:
            if os.path.exists(os.path.join(cand, "src", "main.ts")):
                return cand
        return None

    def ensure_pot_server(self):
        """Reuse a responding server, else spawn our own (owned, job-killed)."""
        if self._pot_responding():
            return True
        if self._pot_proc and self._pot_proc.poll() is None:
            for _ in range(30):
                if self._pot_responding():
                    return True
                time.sleep(0.5)
            return False
        deno = _find_deno()
        home = self._pot_server_home()
        node_modules = os.path.join(home, "node_modules") if home else None
        if not deno or not home or not os.path.isdir(node_modules):
            print("[preprocess] POT server unavailable (deno or bgutil server not found)", flush=True)
            return False
        try:
            self._pot_log = open(os.path.join(self.root, "pot_server.log"), "ab")
            self._pot_proc = subprocess.Popen(
                [deno, "run", "--allow-env", "--allow-net", "--allow-ffi=.", "--allow-read=.", "../src/main.ts"],
                cwd=node_modules,
                stdout=self._pot_log, stderr=self._pot_log,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
            self._pot_owned = True
            self._pot_job = _KillOnCloseJob()
            if self._pot_job.handle:
                self._pot_job.assign(self._pot_proc)
            print(f"[preprocess] POT server spawning (pid {self._pot_proc.pid})", flush=True)
        except Exception as e:
            print(f"[preprocess] POT server spawn failed: {e}", flush=True)
            return False
        for _ in range(40):
            if self._pot_responding():
                print("[preprocess] POT server ready on 4416", flush=True)
                return True
            if self._pot_proc.poll() is not None:
                break
            time.sleep(0.5)
        print("[preprocess] POT server did not come up", flush=True)
        return False

    def stop_pot_server(self):
        if self._pot_log:
            try:
                self._pot_log.close()
            except Exception:
                pass
            self._pot_log = None
        if self._pot_owned and self._pot_proc:
            try:
                self._pot_proc.terminate()
                self._pot_proc.wait(timeout=3)
            except Exception:
                try:
                    self._pot_proc.kill()
                except Exception:
                    pass
            self._pot_proc = None
        self._pot_owned = False
        if self._pot_job:
            self._pot_job.close()
            self._pot_job = None

    # ---------- per-track pipeline ----------
    def _process_track(self, track, vid):
        print(f"[preprocess] {vid}: {track.title} — {track.artist}", flush=True)
        t0 = time.time()
        self.ensure_pot_server()
        tmp = os.path.join(self.root, f".tmp-{vid}-{os.getpid()}")
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp, exist_ok=True)
        try:
            self._download(track, tmp)
            self._make_stems(tmp)
            self._make_subs(track, tmp)
            meta = {
                "video_id": vid,
                "title": getattr(track, "title", ""),
                "artist": getattr(track, "artist", ""),
                "height": self.height,
                "duration": getattr(track, "duration", None),
                "processed_at": time.time(),
                "last_played_at": None,
            }
            with open(os.path.join(tmp, "meta.json"), "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=1)
            dest = self._entry_dir(vid)
            shutil.rmtree(dest, ignore_errors=True)
            os.replace(tmp, dest)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        with self._mu:
            self._ready.add(vid)
        print(f"[preprocess] ready {vid} in {time.time()-t0:.0f}s", flush=True)

    def _download(self, track, tmp):
        import yt_dlp

        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        opts = {
            "format": (
                f"bv*[height<={self.height}]+ba[ext=m4a]/"
                f"bv*[height<={self.height}]+ba/best[height<={self.height}]"
            ),
            "merge_output_format": "mp4",
            "outtmpl": os.path.join(tmp, "video.%(ext)s"),
            "postprocessors": [{
                "key": "FFmpegVideoRemuxer",
                "preferedformat": "mp4",
            }],
            "ffmpeg_location": os.path.dirname(ffmpeg),
            "quiet": True,
            "no_warnings": True,
            "js_runtimes": (
                {"deno": {"path": _find_deno()}} if _find_deno() else {"deno": {}}
            ),
            "remote_components": {"ejs:github"},
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(track.url, download=True)
        if getattr(track, "duration", None) is None and info and info.get("duration"):
            try:
                track.duration = float(info["duration"])
            except Exception:
                pass
        video = os.path.join(tmp, "video.mp4")
        if not (os.path.exists(video) and os.path.getsize(video) > 0):
            raise RuntimeError("download produced no video.mp4")

    def _make_stems(self, tmp):
        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        video = os.path.join(tmp, "video.mp4")
        wav = os.path.join(tmp, "audio.wav")
        subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-i", video, "-vn",
             "-ar", "44100", "-ac", "2", wav],
            check=True,
        )
        import torch
        import soundfile as sf
        from demucs.pretrained import get_model
        from demucs.apply import apply_model

        if self._demucs_model is None:
            self._demucs_model = get_model("htdemucs").eval()
        model = self._demucs_model
        device = "cuda" if torch.cuda.is_available() else "cpu"
        model = model.to(device)
        data, sr = sf.read(wav, always_2d=True)
        audio = torch.from_numpy(data.T.copy()).float()
        if audio.shape[0] == 1:
            audio = audio.repeat(2, 1)
        audio = audio[:2]
        with torch.no_grad():
            stems = apply_model(
                model, audio[None].to(device), device=device, progress=False
            )[0].cpu()
        vi = model.sources.index("vocals")
        inst = sum(stems[i] for i in range(len(model.sources)) if i != vi)
        sf.write(os.path.join(tmp, "vocals.wav"), stems[vi].numpy().T, sr)
        sf.write(os.path.join(tmp, "instrumental.wav"), inst.numpy().T, sr)
        try:
            os.remove(wav)
        except Exception:
            pass

    def _make_subs(self, track, tmp):
        """Best-effort LRCLIB synced lyrics -> ASS subtitles. Non-fatal."""
        try:
            synced = self._fetch_synced_lyrics(track)
            if not synced:
                return
            events = _lrc_to_events(synced, float(getattr(track, "duration", 0) or 0))
            if not events:
                return
            _write_ass(events, os.path.join(tmp, "subs.ass"))
        except Exception as e:
            print(f"[preprocess] subs unavailable for {track.title}: {e}", flush=True)

    def _fetch_synced_lyrics(self, track):
        headers = {"User-Agent": "SYTKTV/1.0 (preprocess)", "Accept": "application/json"}
        dur = getattr(track, "duration", None)
        urls = []
        base = "https://lrclib.net/api/"
        if dur:
            q = urllib.parse.urlencode({
                "track_name": track.title or "",
                "artist_name": track.artist or "",
                "duration": int(float(dur)),
            })
            urls.append(base + "get?" + q)
        q = urllib.parse.urlencode({
            "track_name": track.title or "",
            "artist_name": track.artist or "",
        })
        urls.append(base + "search?" + q)
        for url in urls:
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=20) as r:
                    data = json.loads(r.read().decode("utf-8"))
                records = data if isinstance(data, list) else [data]
                for rec in records:
                    synced = (rec.get("syncedLyrics") or "").strip()
                    if synced:
                        return synced
            except Exception:
                continue
        return ""


_LRC_RE = re.compile(r"\[(\d+):(\d{1,2})(?:\.(\d{1,3}))?\](.*)")


def _lrc_to_events(lrc_text, duration):
    events = []
    for line in lrc_text.splitlines():
        m = _LRC_RE.match(line.strip())
        if not m:
            continue
        text = m.group(4).strip()
        if not text:
            continue
        start = int(m.group(1)) * 60 + int(m.group(2))
        frac = (m.group(3) or "0").ljust(3, "0")[:3]
        start += int(frac) / 1000.0
        events.append([start, None, text])
    events.sort(key=lambda e: e[0])
    for i, ev in enumerate(events):
        if i + 1 < len(events):
            ev[1] = events[i + 1][0]
        elif duration and duration > ev[0]:
            ev[1] = min(duration, ev[0] + 6.0)
        else:
            ev[1] = ev[0] + 6.0
    return [(s, e, t) for s, e, t in events if e > s]


def _ass_time(sec):
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    cs = int(round((sec - int(sec)) * 100))
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _write_ass(events, path):
    header = (
        "[Script Info]\nTitle: SYTKTV\nScriptType: v4.00+\n"
        "PlayResX: 1280\nPlayResY: 720\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, "
        "SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, "
        "MarginV, Encoding\n"
        "Style: Default,Arial,52,&H00FFFFFF,&H0000FFFF,&H00000000,&H64000000,"
        "-1,0,0,0,100,100,0,0,1,3,1,2,20,20,80,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, "
        "MarginR, MarginV, Effect, Text\n"
    )
    lines = [header]
    for start, end, text in events:
        clean = text.replace("{", "(").replace("}", ")").replace("\n", " ")
        lines.append(
            f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Default,,0,0,0,,{clean}\n"
        )
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(lines)
