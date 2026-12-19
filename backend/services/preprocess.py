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
import urllib.error
import urllib.parse
import urllib.request

from backend.services.lyrics_llm import (
    _AsrCorrectionJob,
    _gemini_api_key,
    _llm_asr_correction_enabled,
    _llm_parse,
)
from backend.services.lyrics_metadata import (
    _detect_song_language,
    _lang_mismatch,
    _lrclib_pairs,
    _pick_caption_track,
    _reconcile_lrc_song_prefs,
    _title_match_score,
    _titles_mismatch,
    _track_base,
)
from backend.services.lyrics_render import (
    _cc_to_lines,
    _lines_to_ass_events,
    _lrc_enhanced_lines,
    _lrc_to_events,
    _pick_entry_subs,
    _render_entry_play_subs,
    _vtt_to_lines,
    _words_to_lines,
    _write_ass,
)
from backend.services.cohere_config import (
    COHERE_MODEL_2,
    GEMINI_TRANSCRIBE_MODEL,
    normalize_cohere_model,
)
from backend.services.media_ids import youtube_video_id

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("HF_HOME", os.path.join(_REPO_ROOT, "data", "hf_cache"))
FAILED_RETRY_SEC = 300.0
POT_PORT = 4416
_COHERE_CHUNK_PAUSE_SEC = 0.25

def _peak_of_mix(vocals_path, inst_path):
    """Peak amplitude of the full mix (vocals + instrumental at unity)."""
    try:
        import soundfile as sf

        voc, _sr1 = sf.read(vocals_path, always_2d=True, dtype="float32")
        inst, _sr2 = sf.read(inst_path, always_2d=True, dtype="float32")
        n = min(len(voc), len(inst))
        if n == 0:
            return None
        return float(abs(voc[:n] + inst[:n]).max())
    except Exception:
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
    def __init__(self, queue_provider, on_status_change=None, protected_provider=None):
        """queue_provider() -> list of Track-like objects in current order."""
        self._queue_provider = queue_provider
        self._on_status_change = on_status_change
        self._protected_provider = protected_provider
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
        # Separator runtime options (editable in Next Up > Preprocess):
        # parallel = run ensemble members concurrently; batch = windows per
        # model forward pass (higher = faster/more VRAM).
        self.sep_parallel = os.getenv("SYTKTV_SEP_PARALLEL", "1").strip().lower() not in (
            "0", "false", "no", "off", ""
        )
        try:
            self.sep_batch = max(1, min(16, int(os.getenv("SYTKTV_SEP_BATCH", "1") or 1)))
        except ValueError:
            self.sep_batch = 1
        self.llm_asr_correct = _llm_asr_correction_enabled()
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
        self._cohere_model = None
        self._cohere_processor = None
        self._cohere_model_id = None
        self._asr_lock = threading.Lock()
        self._llm_cache = {}
        self._llm_meta_cache = {}
        self._progress = None  # (video_id, stage_label, fraction 0..1)
        self._cleanup_stale_tmp()
        self._scan_ready()

    # ---------- cache bookkeeping ----------
    def _entry_dir(self, vid):
        return os.path.join(self.root, vid)

    def _cache_entries(self):
        """Real cache entry directories (excludes staging and dot files)."""
        out = []
        try:
            names = os.listdir(self.root)
        except Exception:
            return out
        for name in names:
            if name.startswith("."):
                continue
            path = os.path.join(self.root, name)
            try:
                if os.path.isdir(path) and not os.path.islink(path):
                    out.append(name)
            except Exception:
                pass
        return out

    def _cleanup_stale_tmp(self, keep=()):
        """Remove leftover staging directories from interrupted runs."""
        keep = {str(k) for k in (keep or ()) if k}
        removed = 0
        try:
            names = os.listdir(self.root)
        except Exception:
            return 0
        for name in names:
            if not name.startswith(".tmp-"):
                continue
            if any(name.startswith(f".tmp-{k}-") for k in keep):
                continue
            path = os.path.join(self.root, name)
            try:
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
                removed += 1
            except Exception:
                pass
        if removed:
            print(f"[preprocess] cleaned {removed} leftover temp folder(s)", flush=True)
        return removed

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

    def clear_entry(self, vid, protected=frozenset()):
        """Delete one cached entry (for the Next Up per-row delete).
        Returns (removed, failed)."""
        vid = str(vid or "")
        if not vid:
            return (0, 0)
        if vid in set(protected or ()) or vid == self._processing:
            return (0, 0)
        dest = self._entry_dir(vid)
        if not os.path.exists(dest):
            return (0, 0)
        removed = failed = 0
        try:
            if os.path.isdir(dest):
                shutil.rmtree(dest)
            else:
                os.remove(dest)
            removed = 1
        except Exception:
            failed = 1
        if removed:
            with self._mu:
                self._ready.discard(vid)
                self._failed.pop(vid, None)
                self._llm_meta_cache.pop(vid, None)
            self._wake.set()
        return removed, failed

    def clear_cache(self, protected=frozenset()):
        """Delete all cache entries (tracks reprocess on demand).
        Skips protected vids (e.g. currently playing), the in-flight
        staging dir, and the POT server log. Returns (removed, failed)."""
        protected = set(protected or ())
        if self._processing:
            protected.add(self._processing)
        with self._mu:
            self._ready.clear()
            self._failed.clear()
            self._llm_meta_cache.clear()
        removed = self._cleanup_stale_tmp(
            keep=({self._processing} if self._processing else ())
        )
        failed = 0
        try:
            names = os.listdir(self.root)
        except Exception:
            return removed, failed
        for name in names:
            if name in protected or name == "pot_server.log" or name.startswith(".tmp-"):
                continue
            path = os.path.join(self.root, name)
            try:
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
                removed += 1
            except Exception:
                failed += 1
        self._wake.set()
        return removed, failed

    # ---------- progress (for GUI overlay bar) ----------
    def progress_snapshot(self):
        """(video_id, stage_label, fraction) for the active item, or None."""
        with self._mu:
            return self._progress

    def _set_progress(self, vid, stage, frac):
        with self._mu:
            self._progress = (vid, stage, max(0.0, min(1.0, float(frac))))

    def _clear_progress(self, vid):
        with self._mu:
            if self._progress and self._progress[0] == vid:
                self._progress = None

    def _play_width(self, vid):
        """PlayResX matching the video aspect at height 720 (uniform
        subtitle scaling; mismatched PlayRes distorts glyph widths vs
        ruby positions). From meta dims, ffprobe fallback, else 1280."""
        meta = self._read_meta(vid)
        vw, vh = meta.get("width"), meta.get("video_height")
        if not (vw and vh):
            try:
                out = subprocess.run(
                    ["ffprobe", "-v", "error", "-select_streams", "v:0",
                     "-show_entries", "stream=width,height", "-of", "csv=p=0",
                     self.entry_paths(vid)["video"]],
                    capture_output=True, text=True, timeout=20,
                ).stdout.strip().splitlines()
                parts = out[0].split(",")
                vw, vh = int(parts[0]), int(parts[1])
            except Exception:
                vw = vh = None
        if vw and vh:
            return max(640, min(1920, int(round(float(vw) * 720.0 / float(vh)))))
        return 1280

    def _script_family(self, vid):
        """Song script family (ja|ko|zh|None) from meta or stored lines."""
        meta = self._read_meta(vid)
        fam = meta.get("script_family")
        if fam:
            return fam
        base = _track_base(meta.get("song_language") or "")
        if base in ("ja", "ko", "zh"):
            return base
        texts = []
        for fn, key in (("lines_lrc.json", None), ("lines_asr.json", None), ("lines_cc.json", "manual")):
            data = self._load_lines(vid, fn)
            if not data:
                continue
            seq = data.get(key) if key else data
            if seq:
                texts += [l.get("text", "") for l in seq[:40]]
        sample = "".join(texts)
        if any(0x3040 <= ord(c) <= 0x30FF or 0xFF66 <= ord(c) <= 0xFF9D for c in sample):
            return "ja"
        if any(0xAC00 <= ord(c) <= 0xD7A3 for c in sample):
            return "ko"
        if any(0x3400 <= ord(c) <= 0x9FFF or 0xF900 <= ord(c) <= 0xFAFF for c in sample):
            return "zh"
        return None

    def _load_lines(self, vid, filename):
        try:
            with open(os.path.join(self._entry_dir(vid), filename), encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    def render_play_subs(self, vid, source="auto", display_lines=1, romanize="off", scale=1.0,
                         banner_playing=None, banner_next=None, duration=None):
        """Generate subs_play.ass for the requested source + display-lines
        mode from stored structured lines; falls back to static subtitle
        files (pick_subs) for entries without structured data. Optional
        banner_playing/banner_next render the top info line."""
        if not vid:
            return None
        return _render_entry_play_subs(
            self._entry_dir(vid),
            self._read_meta(vid),
            source=source,
            display_lines=display_lines,
            romanize=romanize,
            scale=scale,
            play_w=self._play_width(vid),
            script_family=self._script_family(vid),
            banner_playing=banner_playing,
            banner_next=banner_next,
            duration=duration,
        )

    def pick_subs(self, vid, source="auto"):
        """Subtitle file for playback per lyrics-source selection.

        Auto order: word-synced LRCLIB (<=1s duration diff), then Cohere
        ASR, manual CC, LRCLIB, auto-captions CC, then the no-lyrics
        notice. Explicit lrc/cc/asr restrict to that family
        (cc = manual CC then auto-captions CC).
        """
        if not vid:
            return None
        return _pick_entry_subs(self._entry_dir(vid), self._read_meta(vid), source)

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
            return sum(self._entry_size(n) for n in self._cache_entries())
        except Exception:
            return 0

    def _read_meta(self, vid):
        try:
            with open(self.entry_paths(vid)["meta"], encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def llm_display_meta(self, vid):
        """(title, artist) identified by the LLM parse for a YouTube video,
        or (None, None) when unavailable. Uses the in-memory parse cache
        first, then the stored entry meta so cached entries work after
        restart."""
        vid = str(vid or "")
        if not vid:
            return None, None
        with self._mu:
            if vid in self._llm_cache:
                llm = self._llm_cache[vid]
                if isinstance(llm, dict):
                    title = str(llm.get("title") or "").strip() or None
                    artist = str(llm.get("artist") or "").strip() or None
                    if title or artist:
                        return title, artist
            if vid in self._llm_meta_cache:
                return self._llm_meta_cache[vid]
        meta = self._read_meta(vid)
        llm = meta.get("llm") if isinstance(meta, dict) else None
        if isinstance(llm, dict):
            title = str(llm.get("title") or "").strip() or None
            artist = str(llm.get("artist") or "").strip() or None
        else:
            title = artist = None
        out = (title, artist)
        with self._mu:
            if len(self._llm_meta_cache) >= 500:
                self._llm_meta_cache.clear()
            self._llm_meta_cache[vid] = out
        return out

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

    def track_peak(self, vid):
        """Cached peak amplitude for an entry (computed + stored if missing)."""
        if not vid:
            return None
        meta = self._read_meta(vid)
        peak = meta.get("peak_amplitude")
        if peak is None:
            p = self.entry_paths(vid)
            peak = _peak_of_mix(p["vocals"], p["instrumental"])
            if peak is not None:
                meta["peak_amplitude"] = peak
                try:
                    with open(p["meta"], "w", encoding="utf-8") as f:
                        json.dump(meta, f, ensure_ascii=False, indent=1)
                except Exception:
                    pass
        return float(peak) if peak is not None else None

    def mean_peak(self):
        """Mean peak amplitude across all ready cache entries (or None)."""
        peaks = []
        for vid in self.ready_ids():
            p = self.track_peak(vid)
            if p:
                peaks.append(p)
        return (sum(peaks) / len(peaks)) if peaks else None

    def _upcoming_order(self):
        """video_id -> queue position for songs still coming up."""
        order = {}
        try:
            queue = self._queue_provider() or []
        except Exception:
            queue = []
        for idx, track in enumerate(queue):
            if getattr(track, "platform", None) != "youtube":
                continue
            vid = youtube_video_id(getattr(track, "url", "") or "")
            if vid and vid not in order:
                order[vid] = idx
        return order

    def _protected_ids(self, protected=()):
        ids = {str(x) for x in (protected or ()) if x}
        if self._processing:
            ids.add(str(self._processing))
        provider = getattr(self, "_protected_provider", None)
        if provider is not None:
            try:
                ids.update(str(x) for x in (provider() or ()) if x)
            except Exception:
                pass
        return ids

    def _evict_entry(self, vid, reason="over cache limit"):
        size = self._entry_size(vid)
        try:
            shutil.rmtree(self._entry_dir(vid), ignore_errors=True)
        finally:
            with self._mu:
                self._ready.discard(vid)
                self._failed.pop(vid, None)
                self._llm_meta_cache.pop(vid, None)
        print(f"[preprocess] evicted {vid} ({size/1e6:.0f}MB) {reason}", flush=True)
        return size

    def enforce_limit(self, protected=()):
        """Delete already-played/stale entries until under the size cap.

        Upcoming queued songs are kept. If the cache is already full of
        upcoming songs, they stay until played or until a more urgent
        (earlier-queued) song needs room."""
        limit = int(self.cache_mb or 0) * 1024 * 1024
        if limit <= 0:
            return 0
        skipped = self._protected_ids(protected)
        upcoming = self._upcoming_order()
        entries = self._cache_entries()
        total = sum(self._entry_size(v) for v in entries)
        if total <= limit:
            return 0

        def sort_key(vid):
            if vid in upcoming:
                return (2, float(upcoming[vid]), 0.0)
            meta = self._read_meta(vid)
            played_at = meta.get("last_played_at")
            try:
                ts = (
                    float(played_at)
                    if played_at is not None
                    else float(meta.get("processed_at") or 0)
                )
            except Exception:
                ts = 0.0
            return (0, ts, 0.0)

        evicted = 0
        for vid in sorted(entries, key=sort_key):
            if total <= limit:
                break
            if vid in skipped or vid in upcoming:
                continue
            total -= self._evict_entry(vid, "over cache limit")
            evicted += 1
        return evicted

    def _ensure_cache_room(self, next_vid):
        """True if next_vid can be cached without dropping earlier upcoming songs."""
        limit = int(self.cache_mb or 0) * 1024 * 1024
        if limit <= 0:
            return True
        entries = self._cache_entries()
        total = sum(self._entry_size(v) for v in entries)
        if total < limit:
            return True
        self.enforce_limit()
        entries = self._cache_entries()
        total = sum(self._entry_size(v) for v in entries)
        if total < limit:
            return True
        upcoming = self._upcoming_order()
        next_idx = upcoming.get(next_vid)
        if next_idx is None:
            return False
        skipped = self._protected_ids()
        while total >= limit:
            later = [
                v for v in entries
                if v in upcoming and upcoming[v] > next_idx and v not in skipped
            ]
            if not later:
                return False
            victim = max(later, key=lambda v: upcoming[v])
            total -= self._evict_entry(
                victim, "cache full; prioritising upcoming songs"
            )
            entries = self._cache_entries()
        return total < limit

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

    def set_sep_parallel(self, parallel):
        self.sep_parallel = bool(parallel)

    def set_sep_batch(self, batch):
        try:
            self.sep_batch = max(1, min(16, int(batch)))
        except Exception:
            pass

    def set_llm_asr_correct(self, enabled):
        self.llm_asr_correct = bool(enabled)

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
            self._set_progress(vid, "Downloading", 0.02)
            self._download(track, tmp, vid)
            self._set_progress(vid, "Downloading", 0.40)
            # Extension-mirrored deterministic selection (no racing):
            # LLM parse first (when keyed), then every source is fetched;
            # the Auto choice per title is manual CC > accepted LRCLIB >
            # ASR CC > Cohere ASR > low-confidence LRCLIB > none.
            self._set_progress(vid, "Lyrics", 0.42)
            llm = self._llm_parse_cached(track) if _gemini_api_key() else None
            if llm and llm.get("language"):
                song_prefs = [llm["language"]]
            else:
                song_prefs = _detect_song_language(
                    f"{getattr(track, 'title', '') or ''} {getattr(track, 'artist', '') or ''}"
                )
            song_base = _track_base(song_prefs[0]) if song_prefs else ""
            self._set_progress(vid, "Lyrics", 0.42)
            lrc_result = self._make_lrc_subs(track, tmp, llm, song_base)
            song_prefs, lrc_usable = self._reconcile_language_with_lrc(
                lrc_result, tmp, song_prefs, llm
            )
            song_base = _track_base(song_prefs[0]) if song_prefs else ""
            has_cc, has_asrcc = self._make_cc_subs(track, tmp, song_prefs)
            # Run ASR on mixed audio, then start optional LLM correction in
            # background (with LRC/manual-CC reference and auto audio) so it
            # overlaps separation.
            self._set_progress(vid, "ASR", 0.44)
            raw_asr_words, asr_job = self._begin_asr(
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
            self._make_stems(tmp)
            self._set_progress(vid, "Separator", 0.85)
            self._set_progress(vid, "Lyrics", 0.90)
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
                _write_ass(
                    [(0.0, float(getattr(track, "duration", 0) or 30.0),
                      "♪ No lyrics found for this video")],
                    os.path.join(tmp, "subs_none.ass"),
                )
                selected_subs, selected_source = "subs_none.ass", "none"
            _base_lang = _track_base(song_prefs[0]) if song_prefs else ""
            _sample = ""
            if lrc_result:
                _sample += lrc_result.get("text") or ""
            if _asr_words:
                _sample += " ".join(w["text"] for w in _asr_words)
            if _base_lang in ("ja", "ko", "zh"):
                script_family = _base_lang
            elif any(0x3040 <= ord(c) <= 0x30FF or 0xFF66 <= ord(c) <= 0xFF9D for c in _sample):
                script_family = "ja"
            elif any(0xAC00 <= ord(c) <= 0xD7A3 for c in _sample):
                script_family = "ko"
            elif any(0x3400 <= ord(c) <= 0x9FFF or 0xF900 <= ord(c) <= 0xFAFF for c in _sample):
                script_family = "zh"
            else:
                script_family = None
            peak_amplitude = _peak_of_mix(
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
            self._clear_progress(vid)
        with self._mu:
            self._ready.add(vid)
        print(f"[preprocess] ready {vid} in {time.time()-t0:.0f}s", flush=True)

    def _download(self, track, tmp, vid=None):
        import yt_dlp

        def _hook(d):
            if vid and d.get("status") == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate")
                if total:
                    frac = 0.05 + 0.35 * (d.get("downloaded_bytes", 0) / total)
                    self._set_progress(vid, "Downloading", frac)

        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        opts = {
            "format": (
                f"bv*[height<={self.height}]+ba/"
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
            "progress_hooks": [_hook],
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(track.url, download=True)
        if getattr(track, "duration", None) is None and info and info.get("duration"):
            try:
                track.duration = float(info["duration"])
            except Exception:
                pass
        if info and info.get("description"):
            try:
                track._yt_description = str(info["description"])[:1500]
            except Exception:
                pass
        if info and info.get("width") and info.get("height"):
            try:
                track._yt_width = int(info["width"])
                track._yt_height = int(info["height"])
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
        # Primary: karaoke RoFormer (lead vs instrumental+backing).
        # Fallback: Demucs 4-stem sum (existing behavior).
        try:
            from backend.services.karaoke_sep import separate_file

            separate_file(
                wav,
                os.path.join(tmp, "vocals.wav"),
                os.path.join(tmp, "instrumental.wav"),
                parallel=getattr(self, "sep_parallel", True),
                batch_size=getattr(self, "sep_batch", 1),
            )
            print("[preprocess] karaoke separation ok", flush=True)
            try:
                os.remove(wav)
            except Exception:
                pass
            return
        except Exception as e:
            print(f"[preprocess] karaoke separator failed ({e}); falling back to Demucs", flush=True)
        import torch
        import soundfile as sf
        from demucs.pretrained import get_model
        from demucs.apply import apply_model
        from backend.services.gpu_queue import gpu_slot

        try:
            from backend.services.karaoke_sep import _wait_for_live_idle

            _wait_for_live_idle()
        except Exception:
            pass
        with gpu_slot("demucs-fallback"):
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

    def _make_lrc_subs(self, track, tmp, llm, song_base, duration_override=None):
        """LRCLIB (extension fetchLrclib port) -> subs_lrc.ass.

        Returns the result dict {kind, low} or None. Synced results map
        to timed ASS events; plain-only results become proportional cues.
        """
        try:
            result = self._fetch_lrclib(track, llm, song_base, duration_override=duration_override)
            if not result:
                return None
            duration = float(
                duration_override
                if duration_override is not None
                else (getattr(track, "duration", 0) or 0)
            )
            if result["kind"] == "synced":
                lines = _lrc_enhanced_lines(result["text"])
                if lines is None:
                    lines = [
                        {"start": s, "end": e, "text": t, "words": None}
                        for s, e, t in _lrc_to_events(result["text"], duration)
                    ]
            else:
                texts = [l.strip() for l in result["text"].splitlines() if l.strip()]
                if not texts:
                    return None
                step = (duration / len(texts)) if duration else 4.0
                lines = [
                    {"start": i * step,
                     "end": (i + 1) * step if i + 1 < len(texts) else max(duration, (i + 1) * step),
                     "text": t, "words": None}
                    for i, t in enumerate(texts)
                ]
            if not lines:
                return None
            with open(os.path.join(tmp, "lines_lrc.json"), "w", encoding="utf-8") as f:
                json.dump(lines, f, ensure_ascii=False)
            _write_ass(_lines_to_ass_events(lines, 1), os.path.join(tmp, "subs_lrc.ass"))
            return result
        except Exception as e:
            print(f"[preprocess] LRCLIB subs unavailable for {track.title}: {e}", flush=True)
            return None

    def _llm_parse_cached(self, track):
        vid = youtube_video_id(getattr(track, "url", "") or "") or (getattr(track, "title", "") or "")
        with self._mu:
            if vid in self._llm_cache:
                return self._llm_cache[vid]
        result = _llm_parse(track, getattr(track, "_yt_description", "") or "")
        with self._mu:
            if len(self._llm_cache) >= 50:
                self._llm_cache.pop(next(iter(self._llm_cache)))
            self._llm_cache[vid] = result
        return result

    def _fetch_lrclib(self, track, llm, song_base, duration_override=None):
        """Extension fetchLrclib port: candidate pairs (<=4, 350ms spaced,
        429 retry once), duration-first acceptance with title/language
        mismatch guards, best-fallback ranking with lowConfidence flag.
        Returns {kind: synced|plain, text, low} or None."""
        dur = duration_override if duration_override is not None else getattr(track, "duration", None)
        duration = round(float(dur)) if dur else None
        pairs = _lrclib_pairs(track.title or "", track.artist or "", llm)
        best = None  # (key, result_dict)
        for pi, (t_name, a_name) in enumerate(pairs):
            if pi > 0:
                time.sleep(0.35)
            params = {"track_name": t_name, "artist_name": a_name}
            if duration:
                params["duration"] = str(duration)
            results = self._lrclib_search(params)
            if not results:
                continue
            ranked = []
            for rec in results:
                res = self._lrclib_record_result(rec)
                if not res:
                    continue
                if res["kind"] == "synced":
                    texts = [t for _s, _e, t in _lrc_to_events(res["text"], 0)]
                else:
                    texts = [l.strip() for l in res["text"].splitlines() if l.strip()]
                diff = None
                if duration and rec.get("duration"):
                    try:
                        diff = abs(float(rec["duration"]) - duration)
                    except Exception:
                        diff = None
                miss = _titles_mismatch(track.title or "", rec.get("trackName") or "") or _lang_mismatch(song_base, texts)
                ranked.append({
                    "res": res, "diff": diff, "miss": miss,
                    "score": _title_match_score(track.title or "", rec.get("trackName") or ""),
                })
            accepts = [
                x for x in ranked
                if x["res"]["kind"] == "synced" and not x["miss"] and (x["diff"] is None or x["diff"] <= 10)
            ]
            accepts.sort(key=lambda x: (-x["score"], x["diff"] if x["diff"] is not None else 1e18))
            if accepts:
                out = dict(accepts[0]["res"])
                out["low"] = False
                out["duration_diff"] = accepts[0]["diff"]
                return out
            for x in ranked:
                key = (0 if x["res"]["kind"] == "synced" else 1, 1 if x["miss"] else 0,
                       -x["score"], x["diff"] if x["diff"] is not None else 9999)
                if best is None or key < best[0]:
                    out = dict(x["res"])
                    out["low"] = bool(x["miss"])
                    out["duration_diff"] = x["diff"]
                    best = (key, out)
        return best[1] if best else None

    def _lrclib_record_result(self, rec):
        synced = (rec.get("syncedLyrics") or "").strip()
        if synced and _lrc_to_events(synced, 0):
            return {
                "kind": "synced", "text": synced,
                "word_sync": bool(re.search(r"<\d+:\d+(?:\.\d+)?>", synced)),
            }
        plain = (rec.get("plainLyrics") or "").strip()
        if plain:
            return {"kind": "plain", "text": plain}
        return None

    def _lrclib_search(self, params):
        url = "https://lrclib.net/api/search?" + urllib.parse.urlencode(params)
        headers = {"User-Agent": "SYTKTV/1.0 (preprocess)", "Accept": "application/json"}
        for attempt in range(2):
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=20) as r:
                    data = json.loads(r.read().decode("utf-8"))
                return data if isinstance(data, list) else []
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt == 0:
                    ra = e.headers.get("Retry-After") if e.headers else None
                    try:
                        ra_ms = float(ra) * 1000 if ra else 1000.0
                    except Exception:
                        ra_ms = 1000.0
                    time.sleep(min(6000, max(1000, ra_ms * 1.3)) / 1000.0)
                    continue
                return []
            except Exception:
                return []
        return []

    def _make_cc_subs(self, track, tmp, song_prefs):
        """YouTube CC via yt-dlp timedtext, mirroring extension
        fetchYouTubeCC gating: manual pick must match the song-language
        prefs (base match) or it is rejected; auto-caption pick uses the
        same scoring over ASR tracks. Returns (has_manual, has_auto)."""
        has_manual = has_auto = False
        cc_collected = {}
        try:
            import yt_dlp

            deno = _find_deno()
            base = {
                "quiet": True,
                "no_warnings": True,
                "js_runtimes": {"deno": {"path": deno}} if deno else {"deno": {}},
                "remote_components": {"ejs:github"},
            }
            with yt_dlp.YoutubeDL({**base, "skip_download": True}) as ydl:
                info = ydl.extract_info(track.url, download=False)
            tracks = [
                {"languageCode": lang, "kind": "manual"}
                for lang in (info.get("subtitles") or {}).keys()
            ] + [
                {"languageCode": lang, "kind": "asr"}
                for lang in (info.get("automatic_captions") or {}).keys()
            ]
            manual_pick = _pick_caption_track(tracks, song_prefs, "manual")
            if manual_pick and song_prefs:
                bases = [_track_base(p) for p in song_prefs]
                if _track_base(manual_pick.get("languageCode")) not in bases:
                    manual_pick = None  # wrong-language manual must not preempt
            asr_pick = _pick_caption_track(tracks, song_prefs, "asr")
            for kind, pick, flag, outname in (
                ("manual", manual_pick, "writesubtitles", "subs_cc.ass"),
                ("auto", asr_pick, "writeautomaticsub", "subs_asrcc.ass"),
            ):
                if not pick:
                    continue
                lang = pick.get("languageCode")
                opts = {
                    **base,
                    "skip_download": True,
                    flag: True,
                    "subtitleslangs": [lang],
                    "subtitlesformat": "json3",
                    "outtmpl": os.path.join(tmp, f"cc_{kind}.%(ext)s"),
                }
                with yt_dlp.YoutubeDL(opts) as ydl:
                    ydl.download([track.url])
                # yt-dlp inserts the track language id before the extension;
                # auto-caption tracks may only offer vtt instead of json3.
                cands = sorted(
                    glob.glob(os.path.join(tmp, f"cc_{kind}*.json3"))
                    + glob.glob(os.path.join(tmp, f"cc_{kind}*.vtt")),
                    key=lambda p: os.path.getsize(p), reverse=True,
                )
                if not cands:
                    continue
                src = cands[0]
                if src.endswith(".json3"):
                    with open(src, encoding="utf-8") as f:
                        data = json.load(f)
                    cc_lines = _cc_to_lines(data)
                else:
                    with open(src, encoding="utf-8") as f:
                        cc_lines = _vtt_to_lines(f.read())
                if cc_lines:
                    _write_ass(_lines_to_ass_events(cc_lines, 1), os.path.join(tmp, outname))
                    cc_collected[kind] = cc_lines
                    if kind == "manual":
                        has_manual = True
                    else:
                        has_auto = True
                try:
                    os.remove(src)
                except Exception:
                    pass
            if cc_collected:
                with open(os.path.join(tmp, "lines_cc.json"), "w", encoding="utf-8") as f:
                    json.dump(cc_collected, f, ensure_ascii=False)
        except Exception as e:
            print(f"[preprocess] CC subs unavailable for {track.title}: {e}", flush=True)
        return has_manual, has_auto

    @staticmethod
    def _lrc_reference_text(lrc_result, tmp):
        """Extract clean newline-joined plain lyrics from an accepted LRCLIB result."""
        if not lrc_result or lrc_result.get("low"):
            return None
        try:
            lrc_path = os.path.join(tmp, "lines_lrc.json")
            if os.path.exists(lrc_path):
                with open(lrc_path, "r", encoding="utf-8") as f:
                    items = json.load(f)
                lines = [
                    str(it.get("text") or "").strip()
                    for it in (items or [])
                    if isinstance(it, dict) and str(it.get("text") or "").strip()
                ]
                if lines:
                    return "\n".join(lines)
        except Exception:
            pass
        raw_txt = str(lrc_result.get("text") or "")
        if not raw_txt.strip():
            return None
        cleaned = []
        for raw in raw_txt.splitlines():
            s = re.sub(r"\[\d+:\d+(?:\.\d+)?\]", "", raw)
            s = re.sub(r"<\d+:\d+(?:\.\d+)?>", "", s).strip()
            if s:
                cleaned.append(s)
        return "\n".join(cleaned) if cleaned else None

    @staticmethod
    def _cc_reference_text(tmp):
        """Extract plain lyric lines from language-matched manual YouTube CC
        (never auto-generated captions)."""
        if not tmp:
            return None
        try:
            cc_path = os.path.join(tmp, "lines_cc.json")
            if not os.path.exists(cc_path):
                return None
            with open(cc_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            manual = data.get("manual") if isinstance(data, dict) else None
            lines = [
                str(it.get("text") or "").strip()
                for it in (manual or [])
                if isinstance(it, dict) and str(it.get("text") or "").strip()
            ]
            return "\n".join(lines) if lines else None
        except Exception:
            return None

    def _reconcile_language_with_lrc(self, lrc_result, tmp_dir, song_prefs, llm):
        """Use accepted LRC text to refine/detect song_prefs with safeguards."""
        if not lrc_result or lrc_result.get("low"):
            return list(song_prefs or []), False
        lrc_text = self._lrc_reference_text(lrc_result, tmp_dir) if tmp_dir else None
        if not lrc_text:
            return list(song_prefs or []), False
        llm_lang = (llm or {}).get("language") if isinstance(llm, dict) else None
        new_prefs, usable = _reconcile_lrc_song_prefs(
            lrc_text, song_prefs, llm_lang=llm_lang
        )
        if not usable:
            try:
                lrc_result["low"] = True
            except Exception:
                pass
        return new_prefs, usable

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
        if not raw_words or not bool(getattr(self, "llm_asr_correct", True)):
            return None
        if not _gemini_api_key():
            return None
        lrc_text = self._lrc_reference_text(lrc_result, tmp_dir) if tmp_dir else None
        cc_text = (
            self._cc_reference_text(tmp_dir)
            if (has_cc and not lrc_text and tmp_dir)
            else None
        )
        lang_override = (
            _track_base(song_prefs[0]) if song_prefs else None
        )
        return _AsrCorrectionJob(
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
        """Run selected ASR (before separation) and start optional LLM
        correction on a background thread. Returns (raw_words, job)."""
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
        return words, self._start_asr_correction(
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

    def _finish_asr_subs(self, track, tmp, raw_words, corr_job=None):
        """Wait for optional LLM correction and write transcript/lines/ASS."""
        try:
            if not raw_words:
                return False, []
            words = raw_words
            lines = None
            if corr_job is not None:
                corrected = corr_job.wait()
                if corrected:
                    try:
                        with open(os.path.join(tmp, "transcript_raw.json"), "w", encoding="utf-8") as f:
                            json.dump({"words": raw_words}, f, ensure_ascii=False)
                    except Exception:
                        pass
                    words = corrected
                    lines = getattr(corr_job, "lines_result", None) or None
            with open(os.path.join(tmp, "transcript.json"), "w", encoding="utf-8") as f:
                json.dump({"words": words}, f, ensure_ascii=False)
            if not lines:
                lines = _words_to_lines(words)
            if not lines:
                return False, words
            with open(os.path.join(tmp, "lines_asr.json"), "w", encoding="utf-8") as f:
                json.dump(lines, f, ensure_ascii=False)
            _write_ass(_lines_to_ass_events(lines, 1), os.path.join(tmp, "subs_asr.ass"))
            return True, words
        except Exception as e:
            print(f"[preprocess] ASR subs unavailable for {track.title}: {e}", flush=True)
            return False, []

    def _make_asr_subs(self, track, tmp, audio_path=None, llm=None, duration_hint=None):
        """Synchronous ASR helper kept for callers/tests: selected ASR +
        optional LLM correction -> transcript/lines/ASS."""
        raw_words, job = self._begin_asr(
            track, tmp, audio_path=audio_path, llm=llm, duration_hint=duration_hint
        )
        return self._finish_asr_subs(track, tmp, raw_words, job)

    def _cohere_transcribe_rows(self, model, proc, raw_inputs, device, dtype, pause_sec=None):
        """Run Cohere generate one audio chunk at a time, with a short pause
        between chunks. Processing all chunks as one big GPU batch can briefly
        starve mpv/audio rendering and stutter processed-video playback."""
        import torch

        def _to_device(value):
            if torch.is_tensor(value):
                if value.is_floating_point():
                    return value.to(device=device, dtype=dtype)
                return value.to(device=device)
            return value

        chunk_index = list(raw_inputs.get("audio_chunk_index") or [(0, None)])
        num_rows = len(chunk_index)
        try:
            hop = (
                float(proc.feature_extractor.hop_length)
                / float(proc.feature_extractor.sampling_rate)
            )
            durations = (
                raw_inputs["attention_mask"].detach().cpu().double().sum(-1) * hop
            ).tolist()
        except Exception:
            durations = []
        if pause_sec is None:
            pause_sec = _COHERE_CHUNK_PAUSE_SEC
        words = []
        offset = 0.0
        for row in range(num_rows):
            markers = [chunk_index[row]]
            row_inputs = {}
            for key, value in raw_inputs.items():
                if key == "audio_chunk_index":
                    continue
                if torch.is_tensor(value) and value.ndim > 0 and int(value.shape[0]) == num_rows:
                    row_inputs[key] = _to_device(value[row:row + 1])
                else:
                    row_inputs[key] = _to_device(value)
            try:
                from backend.services.karaoke_sep import _wait_for_live_idle

                _wait_for_live_idle()
            except Exception:
                pass
            with torch.inference_mode():
                out = model.generate(**row_inputs, return_alignment_logits=True)
            seqs = out.sequences if hasattr(out, "sequences") else out
            texts = proc.decode(
                seqs, skip_special_tokens=True, audio_chunk_index=markers,
            )
            aligned = proc.align_word_timestamps(
                texts, out.alignment_logits, row_inputs["attention_mask"],
                language=None, audio_chunk_index=markers,
            )
            item = aligned[0] if isinstance(aligned, list) else aligned
            for chunk in item.get("chunks", []):
                if chunk.get("text", "").strip():
                    words.append({
                        "text": chunk["text"],
                        "start": round(offset + float(chunk["timestamp"][0]), 3),
                        "end": round(offset + float(chunk["timestamp"][1]), 3),
                    })
            if row < len(durations):
                offset += float(durations[row])
            del out, seqs, aligned, item, row_inputs
            if row + 1 < num_rows:
                try:
                    if str(device).startswith("cuda") and torch.cuda.is_available():
                        torch.cuda.synchronize()
                except Exception:
                    pass
                if pause_sec > 0:
                    time.sleep(float(pause_sec))
        return words

    def _transcribe_words(self, track, tmp, audio_path=None, song_prefs=None):
        """Whole-file ASR with word timestamps (mixed audio).

        Uses the ASR model selected in Advanced / SYTKTV_COHERE_MODEL:
        Cohere 2, Cohere 2 Nano, or Gemini Transcribe 1. Gemini Transcribe 1
        falls back to Cohere 2 if the API call fails or returns no words.
        Uses video.mp4 by default or audio_path for audio-only entries
        (Spotify cable captures). Serialized by _asr_lock so YouTube and
        Spotify workers don't run ASR concurrently.
        """
        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        wav = os.path.join(tmp, "asr.wav")
        audio_src = audio_path or os.path.join(tmp, "video.mp4")
        ffmpeg_kwargs = {}
        if os.name == "nt":
            # Extract audio without competing with video/UI playback.
            ffmpeg_kwargs["creationflags"] = getattr(
                subprocess, "IDLE_PRIORITY_CLASS", 0x00000040
            )
        subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-i", audio_src,
             "-vn", "-ar", "44100", "-ac", "2", wav],
            check=True, **ffmpeg_kwargs,
        )
        try:
            mid = normalize_cohere_model(os.getenv("SYTKTV_COHERE_MODEL", ""))
            if mid == GEMINI_TRANSCRIBE_MODEL:
                try:
                    from backend.services.gemini_transcribe import (
                        transcribe_words as gemini_transcribe_words,
                    )

                    try:
                        from backend.services.karaoke_sep import _wait_for_live_idle

                        _wait_for_live_idle()
                    except Exception:
                        pass
                    lang_hints = None
                    if song_prefs:
                        _bases = []
                        for _p in song_prefs:
                            _b = _track_base(_p)
                            if _b and _b not in _bases:
                                _bases.append(_b)
                        if _bases and not (_bases == ["en"]):
                            if "en" not in _bases:
                                _bases.append("en")
                            lang_hints = _bases
                    with self._asr_lock:
                        words = gemini_transcribe_words(
                            wav, language_codes=lang_hints
                        )
                    if not words:
                        raise RuntimeError("Gemini Transcribe 1 returned no words")
                    return words
                except Exception as e:
                    print(
                        f"[preprocess] Gemini Transcribe 1 unavailable ({e}); "
                        "falling back to Cohere 2",
                        flush=True,
                    )
                    mid = COHERE_MODEL_2

            hf_home = os.environ.setdefault(
                "HF_HOME", os.path.join(_REPO_ROOT, "data", "hf_cache")
            )
            hf_hub = os.path.join(hf_home, "hub")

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
                    if self._cohere_model is None or getattr(self, "_cohere_model_id", None) != mid:
                        if self._cohere_model is not None:
                            # Release the previous Cohere variant before loading
                            # the newly selected one (Advanced > ASR Model).
                            self._cohere_model = None
                            self._cohere_processor = None
                            self._cohere_model_id = None
                            try:
                                torch.cuda.empty_cache()
                            except Exception:
                                pass
                        print(f"[preprocess] loading Cohere model {mid} (first run downloads weights)", flush=True)
                        self._cohere_processor = AutoProcessor.from_pretrained(
                            mid, cache_dir=hf_hub
                        )
                        self._cohere_model = AutoModelForSpeechSeq2Seq.from_pretrained(
                            mid, torch_dtype=torch.bfloat16, cache_dir=hf_hub
                        ).eval()
                        self._cohere_model_id = mid
                    model = self._cohere_model
                    proc = self._cohere_processor
                    device = "cuda" if torch.cuda.is_available() else "cpu"
                    model = model.to(device)
                    raw_inputs = proc.apply_transcription_request(wav, language=None)
                    return self._cohere_transcribe_rows(
                        model, proc, raw_inputs, device, model.dtype
                    )
        finally:
            try:
                os.remove(wav)
            except Exception:
                pass

    def prepare_audio_lyrics(self, track, tmp, audio_path, duration_hint=None):
        """Phase 1 of audio-only lyrics (Spotify captures): LLM metadata +
        Cohere ASR run first, then optional LLM correction starts in a
        background thread so it overlaps the caller's separation phase.
        Returns state for finish_audio_lyrics()."""
        try:
            duration = None
            for _cand in (getattr(track, "duration", None), duration_hint):
                if _cand:
                    try:
                        duration = float(_cand)
                        break
                    except Exception:
                        pass
            llm = self._llm_parse_cached(track) if _gemini_api_key() else None
            if llm and llm.get("language"):
                song_prefs = [llm["language"]]
            else:
                song_prefs = _detect_song_language(
                    f"{getattr(track, 'title', '') or ''} {getattr(track, 'artist', '') or ''}"
                )
            song_base = _track_base(song_prefs[0]) if song_prefs else ""
            lrc_result = self._make_lrc_subs(
                track, tmp, llm, song_base, duration_override=duration
            )
            song_prefs, lrc_usable = self._reconcile_language_with_lrc(
                lrc_result, tmp, song_prefs, llm
            )
            song_base = _track_base(song_prefs[0]) if song_prefs else ""
            raw_words, corr_job = self._begin_asr(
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
                "raw_words": raw_words,
                "correction_job": corr_job,
            }
        except Exception as e:
            print(f"[preprocess] audio lyrics prep unavailable for {track.title}: {e}", flush=True)
            return {"track": track, "tmp": tmp, "error": str(e)}

    def finish_audio_lyrics(self, state):
        """Phase 2 of audio-only lyrics: after separation, wait for optional
        LLM correction, select source and write lyrics assets."""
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
            has_asr, asr_words = self._finish_asr_subs(
                track, tmp, state.get("raw_words") or [], state.get("correction_job")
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
                _write_ass(
                    [(0.0, float(duration or 30.0), "♪ No lyrics found for this song")],
                    os.path.join(tmp, "subs_none.ass"),
                )
                selected_subs, selected_source = "subs_none.ass", "none"
            base_lang = _track_base(song_prefs[0]) if song_prefs else ""
            sample = ""
            if lrc_result:
                sample += lrc_result.get("text") or ""
            if asr_words:
                sample += " ".join(w["text"] for w in asr_words)
            if base_lang in ("ja", "ko", "zh"):
                script_family = base_lang
            elif any(0x3040 <= ord(c) <= 0x30FF or 0xFF66 <= ord(c) <= 0xFF9D for c in sample):
                script_family = "ja"
            elif any(0xAC00 <= ord(c) <= 0xD7A3 for c in sample):
                script_family = "ko"
            elif any(0x3400 <= ord(c) <= 0x9FFF or 0xF900 <= ord(c) <= 0xFAFF for c in sample):
                script_family = "zh"
            else:
                script_family = None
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
