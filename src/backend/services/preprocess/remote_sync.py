"""YouTube preprocess side of the remote cache mirror."""

from __future__ import annotations

from backend.services.remote_mirror import RemoteMirrorMixin


class RemoteCacheMixin(RemoteMirrorMixin):
    """Optional remote cache integration mixed into PreprocessManager."""

    _REQUIRED_FILES = ("video.mp4", "vocals.wav", "instrumental.wav")

    def _init_remote_cache(self):
        self._init_mirror()

    def is_ready(self, vid):
        """Ready locally or available remotely. ready_ids() stays local-only,
        so rows only show the cached colour once mirrored."""
        if self._is_local_ready(vid):
            return True
        return self._remote_has(vid)

    def clear_entry(self, vid, protected=frozenset()):
        """Delete the local mirror copy only; the remote cache entry is
        kept so the sync loop can download it again later."""
        vid = str(vid or "")
        if not vid:
            return (0, 0)
        removed, failed = super().clear_entry(vid, protected)
        with self._mu:
            self._llm_cache.pop(vid, None)
            self._llm_meta_cache.pop(vid, None)
        return removed, failed

    def _notify_entry(self, vid):
        try:
            self._notify(vid)
        except Exception:
            pass

    def _set_download_progress(self, vid, frac):
        with self._mu:
            self._progress = (str(vid), "Downloading", max(0.0, min(1.0, float(frac))))

    def _seed_remote_display_meta(self, vid, meta):
        """Apply the cleaned LLM title/artist from the remote entry metadata
        at download start so the row updates before large files finish."""
        if not isinstance(meta, dict):
            return
        llm = meta.get("llm")
        if not isinstance(llm, dict):
            return
        title = str(llm.get("title") or "").strip() or None
        artist = str(llm.get("artist") or "").strip() or None
        if not (title or artist):
            return
        vid = str(vid)
        with self._mu:
            self._llm_meta_cache[vid] = (title, artist)
        self._notify_entry(vid)

    def _after_download(self, vid):
        with self._mu:
            self._ready.add(vid)
            self._failed.pop(vid, None)
            self._llm_cache.pop(vid, None)
            self._llm_meta_cache.pop(vid, None)

    def _after_evictions(self):
        self._wake.set()
