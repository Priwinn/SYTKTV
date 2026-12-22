"""PreprocessManager facade/lifecycle and configuration state."""

import os
import threading

from . import common
from .asr import AsrMixin
from .cache import CacheMixin
from .download import DownloadMixin
from .entries import EntryMixin
from .lyrics_pipeline import LyricsPipelineMixin
from .pot_server import PotServerMixin
from .remote_sync import RemoteCacheMixin
from .stems import StemsMixin
from .worker import WorkerMixin


class PreprocessManager(
    RemoteCacheMixin,
    CacheMixin,
    EntryMixin,
    PotServerMixin,
    DownloadMixin,
    StemsMixin,
    LyricsPipelineMixin,
    AsrMixin,
    WorkerMixin,
):
    def __init__(self, queue_provider, on_status_change=None, protected_provider=None):
        """queue_provider() -> list of Track-like objects in current order."""
        f = common.facade()
        self._queue_provider = queue_provider
        self._on_status_change = on_status_change
        self._protected_provider = protected_provider
        self.root = os.getenv("SYTKTV_PREPROCESS_CACHE_DIR", "").strip() or os.path.join(
            common._REPO_ROOT, "data", "preprocess_cache"
        )
        os.makedirs(self.root, exist_ok=True)
        # Master preprocessing switch (SYTKTV_PREPROCESS=0): keep scanning
        # and playing existing cache entries, but do not start the
        # background download/ASR/separation worker.
        self.enabled = os.getenv("SYTKTV_PREPROCESS", "1").strip().lower() not in (
            "0", "false", "no", "off"
        )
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
        self.llm_asr_correct = f._llm_asr_correction_enabled()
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
        self._cohere_model = None
        self._cohere_processor = None
        self._cohere_model_id = None
        self._asr_lock = threading.Lock()
        self._llm_cache = {}
        self._llm_meta_cache = {}
        self._progress = None  # (video_id, stage_label, fraction 0..1)
        self._init_remote_cache()
        self._cleanup_stale_tmp()
        self._scan_ready()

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

    # ---------- worker lifecycle ----------
    def get_enabled(self):
        return bool(getattr(self, "enabled", True))

    def set_enabled(self, enabled):
        """Enable/disable background preprocessing at runtime. Existing cache
        entries remain available for playback either way."""
        enabled = bool(enabled)
        if enabled == self.get_enabled():
            return
        self.enabled = enabled
        if enabled:
            self._stop.clear()
            self.start()
            print("[preprocess] ON (background worker resumed)", flush=True)
            return
        self._stop.set()
        self._wake.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
            if self._thread.is_alive():
                print(
                    "[preprocess] OFF; current track will stop after it finishes",
                    flush=True,
                )
            else:
                self._thread = None
        with self._mu:
            self._progress = None
        print("[preprocess] OFF (cache-only; no new downloads/ASR/separation)", flush=True)

    def start(self):
        self._start_remote_sync()
        if not self.get_enabled():
            print("[preprocess] disabled (cache-only mode)", flush=True)
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._worker_loop, daemon=True, name="preprocess-worker"
        )
        self._thread.start()
        print("[preprocess] worker started", flush=True)

    def wake(self):
        if not self.get_enabled():
            return
        self._wake.set()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None
        self._stop_remote_sync()
        self.stop_pot_server()
