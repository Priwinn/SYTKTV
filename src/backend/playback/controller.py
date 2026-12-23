"""Extracted player-core mixin: track playback, transport and current-playing state."""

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


class PlaybackControllerMixin:

	def display_title_artist(self, track):
		"""Title/artist for Next Up display. YouTube rows prefer the
		LLM-identified title/artist when available, falling back to the
		raw YouTube metadata per field."""
		title = getattr(track, "title", "") or ""
		artist = getattr(track, "artist", "") or ""
		if getattr(track, "platform", None) != "youtube" or self._preprocess is None:
			return title, artist
		try:
			vid = youtube_video_id(getattr(track, "url", "") or "")
			if vid:
				llm_title, llm_artist = self._preprocess.llm_display_meta(vid)
				if llm_title:
					title = llm_title
				if llm_artist:
					artist = llm_artist
		except Exception:
			pass
		return title, artist

	def current_playing_info(self):
		"""Info for the Next Up 'Currently Playing' line, or None when idle.
		Uses the LLM-identified title/artist when available."""
		raw_title = getattr(self, "_current_track_title", None)
		tr = getattr(self, "_current_track", None)
		if not raw_title and tr is None:
			return None
		if tr is not None:
			title, artist = self.display_title_artist(tr)
			title = title or raw_title or ""
		else:
			title, artist = raw_title, ""
		if not title:
			return None
		platform = getattr(self, "current_platform", None) or (
			getattr(tr, "platform", "") if tr is not None else ""
		)
		return {
			"title": title,
			"artist": artist or "",
			"platform": platform or "",
		}

	def play_track(self, track: Track):
		"""Play a track based on its platform."""
		# Switching tracks invalidates any previous browser-YouTube watchdog.
		if self._autoplay_timer:
			try:
				self._autoplay_timer.cancel()
			except Exception:
				pass
			self._autoplay_timer = None
		self._autoplay_start_time = None
		self._autoplay_duration = None
		self._autoplay_remaining = None
		self._autoplay_paused = False
		if track.platform == "youtube" and not track.duration:
			track.duration = self._fetch_youtube_duration(track.url)
		# Cached Spotify stems play locally (audio-only, with Voice Mix);
		# missing/unusable cache falls back to live Spotify playback.
		_cached_sp = False
		if track.platform == "spotify":
			_sp_id = spotify_track_id(track.uri or track.url)
			if _sp_id and self._spotify_capture is not None and self._spotify_capture.is_cached(_sp_id):
				self._stop_spotify_capture("cached playback", process=True)
				_cached_sp = self._try_play_cached_spotify(track, _sp_id)
				if not _cached_sp:
					print("[spotify-cache] cache unavailable; falling back to live Spotify")
			if not _cached_sp:
				# Spotify-only cable capture starts before the app opens the
				# track so per-app routing is already in place.
				self._start_spotify_capture(track)
		else:
			self._stop_spotify_capture("switching track", process=True)
		# Preprocessed YouTube tracks play via the mpv synced player;
		# any failure falls back to the browser path below.
		_preprocessed = False
		if track.platform == "youtube":
			_vid = youtube_video_id(track.url or "")
			if _vid and getattr(self, "_preprocess", None) is not None and self._preprocess.is_ready(_vid):
				_preprocessed = self._try_play_preprocessed(track, _vid)
		if not _preprocessed and not _cached_sp:
			self._stop_mpv_player()
			self._mpv_last_spid = None
			self._mpv_last_vid = None
		# For YouTube, try to reuse the existing browser tab instead of closing it.
		# For Spotify, we handle closing inline to prevent title change issues.
		if track.platform == "youtube" and not _preprocessed:
			reused = False
			if self._current_track_title and getattr(self, "_via_browser", False):
				reused = self._navigate_in_same_tab(self._current_track_title, track.url)

		print("\n▶️  Now Playing:")
		print(f"   Platform: {track.platform.upper()}")
		print(f"   Title: {track.title}")
		print(f"   Artist: {track.artist}")

		if track.platform == "youtube" and not _preprocessed:
			# Store track title for later tab identification
			self._current_track_title = track.title
			self._current_track = track
			self.current_platform = "youtube"
			self._youtube_playing = True
			self._via_browser = True
			if not locals().get("reused", False):
				# Open YouTube video in a new browser tab
				webbrowser.open(track.url)
				print(f"   → Opened in browser: {track.url}")
				# If this is the first played track overall, press F11 after opening
				pyautogui.FAILSAFE = False
				if len(self.played_tracks) == 0:
					time.sleep(0.5)
					pyautogui.press("f11")
			else:
				print(f"   → Reused existing browser tab for: {track.url}")
			# Wait for video to load, then press 'f' for YouTube fullscreen toggle
			time.sleep(5)
			pyautogui.press("f")
			print("   → Fullscreen activated")
			# Advancement is extension-driven (video 'ended' report via
			# the position bridge); this timer is only a watchdog in
			# case the extension is absent (+30s grace past expected end).
			if track.duration:
				self._start_autoplay_timer(track.duration + 30)

		elif track.platform == "spotify" and not _cached_sp:
			# Try to reuse the existing browser tab (YouTube or Spotify) before closing
			reused = False
			if self._current_track_title and getattr(self, "_via_browser", False):
				reused = self._navigate_in_same_tab(self._current_track_title, track.url)

			if reused:
				# Reused tab for Spotify URL
				self._current_track_title = track.title
				self._current_track = track
				self.current_platform = "spotify"
				self._spotify_playing = True
				self._via_browser = True
				print(f"   → Reused existing browser tab for: {track.url}")
				# Give page some time to load and then focus desktop Spotify app if desired
				time.sleep(3.5)
				self._focus_spotify_app()
				# start autoplay timer if duration known — trigger 3s early for Spotify
				if track.duration:
					timer_dur = track.duration - 5 if track.duration > 5 else track.duration
					if timer_dur < 1:
						timer_dur = max(0.5, track.duration * 0.9)
					self._start_autoplay_timer(timer_dur)
			else:
				# Close previous YouTube tab if there was one
				if self._youtube_playing and self._current_track_title:
					print(f"   [DEBUG] Closing YouTube tab: '{self._current_track_title}'")
					self._close_browser_tab(self._current_track_title)
					self._youtube_playing = False

				# Close previous Spotify tab first (before it changes title)
				if self._spotify_playing and self._current_track_title:
					print(f"   [DEBUG] Closing Spotify tab: '{self._current_track_title}'")
					result = self._close_browser_tab(self._current_track_title)
					print(f"   [DEBUG] Close result: {result}")
					self._spotify_playing = False
					time.sleep(0.5)  # Wait for tab to close before opening new one
				else:
					print(
						f"   [DEBUG] No Spotify tab to close. "
						f"Playing={self._spotify_playing}, Title={self._current_track_title}"
					)

				# Now update title and open new tab
				self._current_track_title = track.title
				self._current_track = track

				# Open Spotify in browser, then focus the desktop app
				if track.url:
					webbrowser.open(track.url)
					self.current_platform = "spotify"
					self._spotify_playing = True
					self._via_browser = True
					print(f"   → Opened in browser: {track.url}")
					# If this is the first played track overall, press F11 after opening
					pyautogui.FAILSAFE = False
					if len(self.played_tracks) == 0:
						time.sleep(0.5)
						pyautogui.press("f11")
						print("   → F11 pressed (first track)")

					# Focus the Spotify desktop app by finding its process
					time.sleep(3)
					self._focus_spotify_app()
					# start autoplay timer if duration known — trigger 3s early for Spotify
					if track.duration:
						timer_dur = track.duration - 4 if track.duration > 4 else track.duration
						# ensure at least 1 second
						if timer_dur < 1:
							timer_dur = max(0.5, track.duration * 0.9)
						self._start_autoplay_timer(timer_dur)

		self.played_tracks.append(track)

		# increment play count
		key = self._track_key(track)
		self.play_counts[key] = self.play_counts.get(key, 0) + 1
		print(f"   [DEBUG] Play count for '{key}': {self.play_counts[key]}")
		# persist updated counts
		self._save_play_counts()
		self._sync_vr_runtime()

	def stop_current(self, wait_after: bool = True):
		"""Stop the currently playing track - closes the tab by searching for the track title."""
		# cancel any autoplay timer
		if self._autoplay_timer:
			self._autoplay_timer.cancel()
			self._autoplay_timer = None
		# clear bookkeeping
		self._autoplay_start_time = None
		self._autoplay_duration = None
		self._autoplay_remaining = None
		self._autoplay_paused = False
		# Finalize any active Spotify cable capture (queues separation/cache)
		self._stop_spotify_capture("track stop", process=True)
		# Stop mpv synced playback if active; record the play for cache
		# eviction (already-played entries give way to upcoming songs).
		self._stop_mpv_player()
		_played_spid = getattr(self, "_mpv_last_spid", None)
		_played_vid = getattr(self, "_mpv_last_vid", None)
		self._mpv_last_spid = None
		self._mpv_last_vid = None
		self._current_track = None
		if _played_vid and getattr(self, "_preprocess", None) is not None:
			try:
				self._preprocess.mark_played(_played_vid)
				_protected = set()
				if self._queue:
					_nv = youtube_video_id(self._queue[0].url or "")
					if _nv:
						_protected.add(_nv)
				self._preprocess.enforce_limit(protected=_protected)
			except Exception:
				pass
		if _played_spid and getattr(self, "_spotify_capture", None) is not None:
			try:
				self._spotify_capture.mark_played(_played_spid)
				self._spotify_capture.enforce_limit()
			except Exception:
				pass
		if not self._current_track_title:
			return

		closed = False

		if (self._youtube_playing or self._spotify_playing) and getattr(self, "_via_browser", False):
			if self._close_browser_tab(self._current_track_title):
				print("   ⏹️  Closed track tab")
				closed = True

		self._youtube_playing = False
		self._spotify_playing = False
		self._via_browser = False
		self._current_track_title = None
		self.current_platform = None

		if closed and wait_after:
			time.sleep(0.3)

	def pause_playback(self) -> bool:
		"""Pause/unpause playback by focusing the relevant browser tab or app and pressing Space.

		Returns True if the keypress was attempted, False otherwise.
		"""
		pyautogui.FAILSAFE = False

		# mpv synced playback: toggle transport + watchdog bookkeeping
		if getattr(self, "_mpv_player", None) is not None:
			if self._autoplay_timer and not self._autoplay_paused:
				if self._autoplay_start_time and self._autoplay_duration:
					remaining = self._autoplay_duration - (time.time() - self._autoplay_start_time)
				else:
					remaining = None
				self._autoplay_timer.cancel()
				self._autoplay_timer = None
				self._autoplay_remaining = None if remaining is None else max(0.1, float(remaining))
				self._autoplay_paused = True
			elif self._autoplay_paused and (self._autoplay_remaining is not None):
				self._start_autoplay_timer(self._autoplay_remaining)
				self._autoplay_remaining = None
				self._autoplay_paused = False
			if self._mpv_player.playing:
				self._mpv_player.pause()
			else:
				self._mpv_player.play()
			return True

		# Try to focus the browser tab for the current track title
		if self._current_track_title:
			self._focus_tab_by_title(self._current_track_title)

		# Manage autoplay timer bookkeeping: if a timer is active, pause it
		if self._autoplay_timer and not self._autoplay_paused:
			# compute elapsed and remaining
			if self._autoplay_start_time and self._autoplay_duration:
				elapsed = time.time() - self._autoplay_start_time
				remaining = self._autoplay_duration - elapsed
			else:
				remaining = None
			self._autoplay_timer.cancel()
			self._autoplay_timer = None
			self._autoplay_remaining = None if remaining is None else max(0.1, float(remaining))
			self._autoplay_paused = True
		elif self._autoplay_paused and (self._autoplay_remaining is not None):
			# resume with remaining time
			self._start_autoplay_timer(self._autoplay_remaining)
			self._autoplay_remaining = None
			self._autoplay_paused = False

		pyautogui.press("space")
		# If playing spotify, focus the app
		if self._spotify_playing or (self.current_platform == "spotify"):
			self._focus_spotify_app()
		return True

	def play_random(self) -> Optional[Track]:
		"""Play the next track from the queue (randomly filled)."""
		self._play_next_from_queue()
		return None  # Since we don't return the track here

	def play_random_from_platform(self, platform: str) -> Optional[Track]:
		"""Play the next track from the queue, refilling with platform-specific if needed."""
		if not self._queue:
			self._fill_queue(platform)
		self._play_next_from_queue()
		return None
