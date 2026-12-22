"""Extracted player-core mixin: Spotify capture, background prefetch and cache controls."""

import json
import os
import random
import re
import subprocess
import sys
import threading
import time
import webbrowser
import ctypes
from typing import Optional

import pyautogui
import pygetwindow as gw

from backend.services import app_audio
from backend.services.cohere_config import normalize_cohere_model
from backend.services.separator_config import normalize_separator_preset
from backend.services.lyrics_llm import (
    _llm_asr_correction_enabled,
    _llm_correction_models,
    DEFAULT_LLM_CORRECT_MODEL,
    _LEGACY_LLM_CORRECT_DEFAULT,
)
from backend.services.media_ids import spotify_track_id, youtube_video_id
from backend.services.preprocess import PreprocessManager
from backend.services.spotify_audio import (
    _pause_spotify_playback,
    _start_spotify_uri,
)
from backend.services.spotify_playlist import SpotifyPlaylist
from backend.services.youtube_playlist import YouTubePlaylist
from models import Track


class CaptureControllerMixin:

	def _spotify_background_busy(self):
		"""True while desktop Spotify is needed for foreground playback or
		VR live separation. Idle prefetch is allowed; its audio always stays
		on CABLE Input (monitor off) and never reaches the speakers."""
		if getattr(self, "_vr_live_active", False):
			return True
		if getattr(self, "_spotify_playing", False):
			return True
		if (
			getattr(self, "_via_browser", False)
			and getattr(self, "current_platform", None) == "spotify"
		):
			return True
		return False

	def _spotify_cache_limit(self):
		"""Byte cap for background Spotify prefetch (reuses Preprocess Cache MB)."""
		try:
			if self._preprocess is not None:
				return max(0, int(self._preprocess.cache_mb)) * 1024 * 1024
		except Exception:
			pass
		return 0

	def _spotify_bg_start_uri(self, uri: str, start_pos_ms: int = 0) -> bool:
		"""Start background-prefetch playback in desktop Spotify. Base
		(browser-hybrid) implementation uses the URI handler and cannot seek
		to a resume position; the desktop player overrides this with Spotify
		Web API to avoid focusing the app and support resume positions."""
		if start_pos_ms and int(start_pos_ms) > 0:
			return False
		return _start_spotify_uri(uri)

	def _spotify_bg_pause(self) -> bool:
		"""Pause background-prefetch playback. Base implementation uses
		targeted WM_APPCOMMAND (no focus change); desktop overrides with API."""
		return _pause_spotify_playback()

	def set_spotify_capture_enabled(self, enabled):
		if self._spotify_capture is None:
			return False
		enabled = bool(enabled)
		self._spotify_capture_pref = enabled
		master_on = True
		if getattr(self, "_preprocess", None) is not None:
			master_on = bool(getattr(self._preprocess, "enabled", True))
		val = self._spotify_capture.set_enabled(enabled and master_on)
		print(
			f"[spotify-capture] {'ON' if val else 'OFF'} "
			"(live capture + silent background prefetch)"
		)
		return val

	def _start_spotify_capture(self, track) -> bool:
		if self._spotify_capture is None or not self._spotify_capture.get_enabled():
			return False
		if getattr(self, "_vr_on", False):
			print("[spotify-capture] VR ON active; skipping track capture")
			return False
		try:
			return bool(self._spotify_capture.start_track(track))
		except Exception as exc:
			print(f"[spotify-capture] start error: {exc}")
			return False

	def _stop_spotify_capture(self, reason="stop", process=True, discard=False):
		if self._spotify_capture is None:
			return None
		try:
			return self._spotify_capture.stop_track(
				reason=reason, process=process, discard=discard
			)
		except Exception as exc:
			print(f"[spotify-capture] stop error: {exc}")
			return None

	def delete_track_cache(self, track):
		"""Delete the cached preprocess entry for a single track (YouTube
		preprocess cache or Spotify capture cache). Returns (removed, failed)."""
		removed = failed = 0
		platform = getattr(track, "platform", None)
		if platform == "youtube":
			vid = youtube_video_id(getattr(track, "url", "") or "")
			if vid and self._preprocess is not None:
				protected = set()
				if getattr(self, "_mpv_last_vid", None) == vid:
					protected.add(vid)
				try:
					r, f = self._preprocess.clear_entry(vid, protected=protected)
					removed += int(r)
					failed += int(f)
				except Exception:
					failed += 1
		elif platform == "spotify":
			sid = spotify_track_id(
				getattr(track, "uri", None) or getattr(track, "url", "") or ""
			)
			if (
				sid
				and self._spotify_capture is not None
				and getattr(self, "_mpv_last_spid", None) != sid
			):
				try:
					r, f = self._spotify_capture.clear_entry(sid)
					removed += int(r)
					failed += int(f)
				except Exception:
					failed += 1
		try:
			self.update_menu_file()
		except Exception:
			pass
		return (removed, failed)

	def reset_preprocess_cache(self):
		"""Delete all preprocess cache entries (reprocess on demand), plus
		cached Spotify capture entries. Returns (removed, failed)."""
		removed = 0
		failed = 0
		if self._preprocess is not None:
			protected = set()
			if getattr(self, "_mpv_last_vid", None):
				protected.add(self._mpv_last_vid)
			r, f = self._preprocess.clear_cache(protected=protected)
			removed += int(r)
			failed += int(f)
		if getattr(self, "_spotify_capture", None) is not None:
			try:
				r, f = self._spotify_capture.clear_cache()
				removed += int(r)
				failed += int(f)
			except Exception:
				pass
		return (removed, failed)
