"""Entry metadata, script/lines inspection, and play-subtitle helpers."""

import json
import os
import subprocess

from . import common


class EntryMixin:
    """Entry metadata and subtitle helpers mixed into PreprocessManager."""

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
        base = common.facade()._track_base(meta.get("song_language") or "")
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

    def is_chinese(self, vid):
        """Whether the song is known to be Chinese; before it is prepared,
        the language identified from its title counts."""
        with self._mu:
            llm = self._llm_cache.get(vid)
        family = self._script_family(vid)
        if family:
            return family == "zh"
        language = str((llm or {}).get("language") or "").lower().split("-")[0]
        return language in ("zh", "yue")

    def _load_lines(self, vid, filename):
        try:
            with open(os.path.join(self._entry_dir(vid), filename), encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    def render_play_subs(self, vid, source="auto", display_lines=1, romanize="off", scale=1.0,
                         simplify=False, banner_playing=None, banner_next=None, duration=None):
        """Generate subs_play.ass for the requested source + display-lines
        mode from stored structured lines; falls back to static subtitle
        files (pick_subs) for entries without structured data. Optional
        banner_playing/banner_next render the top info line."""
        if not vid:
            return None
        return common.facade()._render_entry_play_subs(
            self._entry_dir(vid),
            self._read_meta(vid),
            source=source,
            display_lines=display_lines,
            romanize=romanize,
            scale=scale,
            play_w=self._play_width(vid),
            script_family=self._script_family(vid),
            simplify=simplify,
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
        return common.facade()._pick_entry_subs(
            self._entry_dir(vid), self._read_meta(vid), source
        )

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
