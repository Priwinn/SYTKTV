"""Extracted player-core mixin: autoplay timers, extension position resync and track end."""

import threading
import time
from typing import Optional

from backend.services.media_ids import youtube_video_id


class AutoAdvanceMixin:

	def handle_external_position(self, video_id: str, current_time: float, duration, paused: bool, ended: bool,
	                              failed: bool = False, closed: bool = False) -> bool:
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
		token = self._session_token
		track = self._current_track
		if (
			track is None or getattr(track, "platform", None) != "youtube"
			or not self._via_browser
		):
			return False
		if youtube_video_id(track.url or "") != video_id:
			return False
		if closed:
			# The user closed or left the song tab. While a song is loading,
			# the app's own close/open wins: a late report must not end it.
			if getattr(self, "_loading_track", None) is not None:
				return False
			print("[bridge] song tab closed — advancing")
			self.notify_track_ended(token, player_died=True)
		elif ended or failed:
			reason = "cannot be played" if failed else f"ended at {current_time:.1f}s"
			print(f"[bridge] video {reason} — advancing")
			self.notify_track_ended(token)
		else:
			self._dispatch(
				"bridge", self._apply_position, token,
				float(current_time or 0.0), bool(paused), duration,
			)
		return True

	def _apply_position(self, token: int, position: float, paused: bool, duration):
		track = self._current_track
		if token != self._session_token or track is None:
			return
		if not paused:
			self._autoplay_blocked_token = None  # the video is playing
		if not getattr(track, "duration", None):
			try:
				track.duration = float(duration) if duration else None
			except (TypeError, ValueError):
				pass
		self._resync_to_position(position, paused, track)

	def _clear_autoplay_bookkeeping(self):
		"""Cancel and clear autoplay timer and pause bookkeeping."""
		if self._autoplay_timer:
			self._autoplay_timer.cancel()
			self._autoplay_timer = None
		self._autoplay_start_time = None
		self._autoplay_duration = None
		self._autoplay_remaining = None
		self._autoplay_paused = False

	def _resync_to_position(self, pos: float, paused: bool, track):
		"""Reset autoplay watchdog from a known media position.

		YouTube advancement is driven by the extension's 'ended' report;
		the timer re-armed here is only a watchdog (expected remaining
		time + 30s grace) in case the report never arrives.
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
			self._autoplay_timer = threading.Timer(
				duration, self.notify_track_ended, args=(self._session_token,)
			)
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
