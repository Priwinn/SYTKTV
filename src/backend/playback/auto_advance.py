"""Extracted player-core mixin: autoplay timers, extension position resync and track end."""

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


class AutoAdvanceMixin:

	def handle_external_position(self, video_id: str, current_time: float, duration, paused: bool, ended: bool) -> bool:
		"""Handle a transport report from the browser extension (user seeked,
		paused/resumed, or the YouTube video ended outside the SYTKTV UI).

		Re-arms the autoplay watchdog from the *actual* video position
		instead of the wall-clock estimate made at track start. Only
		applies to the currently playing YouTube track; reports for any
		other video are ignored. Returns True if handled.
		"""
		if getattr(self, "_mpv_player", None) is not None:
			return False  # mpv synced playback owns transport advancement
		if not video_id:
			return False
		with self._bridge_lock:
			track = self.played_tracks[-1] if self.played_tracks else None
			if track is None or getattr(track, "platform", None) != "youtube":
				return False
			m = re.search(r"[?&]v=([\w-]{6,})", track.url or "")
			if not m or m.group(1) != video_id:
				return False
			if ended:
				print(f"[bridge] video ended reported at {current_time:.1f}s — advancing")
				self._on_track_end()
				return True
			if not getattr(track, "duration", None):
				try:
					track.duration = float(duration) if duration else None
				except (TypeError, ValueError):
					pass
			self._resync_to_position(float(current_time or 0.0), bool(paused), track)
			return True

	def _resync_to_position(self, pos: float, paused: bool, track):
		"""Reset autoplay watchdog from a known media position.

		YouTube advancement is driven by the extension's 'ended' report;
		the timer re-armed here is only a watchdog (expected remaining
		time + 30s grace) in case the extension never reports.
		"""
		dur = float(getattr(track, "duration", 0) or 0)
		if dur <= 0:
			# Unknown length: a watchdog would fire mid-song; wait for 'ended'.
			return
		remaining = max(5.0, (dur - pos) + 30.0)
		if paused:
			if self._autoplay_timer:
				self._autoplay_timer.cancel()
				self._autoplay_timer = None
			self._autoplay_start_time = None
			self._autoplay_duration = None
			self._autoplay_remaining = remaining
			self._autoplay_paused = True
			print(f"[bridge] paused at {pos:.1f}s — watchdog held ({remaining:.1f}s left)")
		else:
			self._start_autoplay_timer(remaining)
			print(f"[bridge] resynced to {pos:.1f}s — watchdog in {remaining:.1f}s (ended-driven)")

	def _on_track_end(self):
		"""Callback when a track finishes playing."""
		print("\n⏭️  Track finished — auto-playing next track")
		try:
			# clear autoplay bookkeeping (timer already fired)
			if self._autoplay_timer:
				self._autoplay_timer.cancel()
			self._autoplay_timer = None
			self._autoplay_start_time = None
			self._autoplay_duration = None
			self._autoplay_remaining = None
			self._autoplay_paused = False

			# stop current (ensure tabs closed)
			self.stop_current(wait_after=False)
			# play next from queue
			self._play_next_from_queue()
			self._sync_vr_runtime()

		except Exception as e:
			print(f"   [DEBUG] Error in _on_track_end: {e}")

	def _start_autoplay_timer(self, duration: float):
		"""Start a timer to auto-play next track after duration seconds."""
		try:
			if duration is None or duration <= 0:
				return
			# cancel previous
			if self._autoplay_timer:
				self._autoplay_timer.cancel()
			# reset bookkeeping for a new timer
			self._autoplay_start_time = time.time()
			self._autoplay_duration = float(duration)
			self._autoplay_remaining = None
			self._autoplay_paused = False
			self._autoplay_timer = threading.Timer(duration, self._on_track_end)
			self._autoplay_timer.daemon = True
			self._autoplay_timer.start()
			print(f"   [DEBUG] Autoplay timer started for {duration} seconds")
		except Exception as e:
			print(f"   [DEBUG] Failed to start autoplay timer: {e}")

	def _fetch_youtube_duration(self, url: str) -> Optional[float]:
		"""Fetch one video's duration (lazy; flat playlist entries often lack it)."""
		try:
			import yt_dlp

			ydl_opts = {"quiet": True, "no_warnings": True, "skip_download": True}
			with yt_dlp.YoutubeDL(ydl_opts) as ydl:
				info = ydl.extract_info(url, download=False)
			duration = info.get("duration") if info else None
			return float(duration) if duration else None
		except Exception:
			return None

	def _wait_until(self, predicate, timeout: float = 0.5, interval: float = 0.02):
		"""Poll predicate until it returns truthy or timeout expires.

		Returns the predicate's truthy result, or None on timeout. Replaces
		fixed sleeps: fast paths return almost immediately.
		"""
		deadline = time.monotonic() + timeout
		while True:
			result = predicate()
			if result:
				return result
			if time.monotonic() >= deadline:
				return None
			time.sleep(interval)
