"""Extracted player-core mixin: track playback, transport and current-playing state."""

import time

from backend.playback.worker import Superseded
from backend.services.media_ids import youtube_video_id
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
		loading = getattr(self, "_loading_track", None)
		if loading is not None:
			title, artist = self.display_title_artist(loading)
			return {
				"title": f"Loading: {title}",
				"artist": artist or "",
				"platform": loading.platform,
			}
		if getattr(self, "_idle_message", None):
			return {"title": self._idle_message, "artist": "", "platform": ""}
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
		skipping = self._browser_link.unavailable
		if skipping:
			title = f"{title} · {skipping}"
		if self._autoplay_blocked_token == self._session_token:
			title = f"{title} · click the video once to start it"
		platform = getattr(self, "current_platform", None) or (
			getattr(tr, "platform", "") if tr is not None else ""
		)
		return {
			"title": title,
			"artist": artist or "",
			"platform": platform or "",
		}

	def _start_browser_youtube(self, track: Track):
		self._current_track_title = track.title
		self._current_track = track
		self.current_platform = "youtube"
		self._youtube_playing = True
		self._via_browser = True
		# State is set first: if a newer command interrupts the wait, leaving
		# this track closes the tab.
		try:
			self.browser_open(track.url)
			self.browser_present()
		except Superseded:
			raise
		except Exception:
			self._leave_current_track(keep_tab=True)
			raise
		# Advancement is extension-driven (video 'ended' report via the
		# position bridge); this timer is only a watchdog in case that
		# report gets lost (+30s grace past expected end).
		if track.duration:
			self._start_autoplay_timer(track.duration + 30)

	def _toggle_watchdog(self):
		"""Hold or re-arm the autoplay watchdog around a pause."""
		if self._autoplay_timer and not self._autoplay_paused:
			remaining = None
			if self._autoplay_start_time and self._autoplay_duration:
				remaining = self._autoplay_duration - (time.time() - self._autoplay_start_time)
			self._autoplay_timer.cancel()
			self._autoplay_timer = None
			self._autoplay_remaining = None if remaining is None else max(0.1, float(remaining))
			self._autoplay_paused = True
		elif self._autoplay_paused and self._autoplay_remaining is not None:
			self._start_autoplay_timer(self._autoplay_remaining)
			self._autoplay_remaining = None
			self._autoplay_paused = False

	def _toggle_pause(self) -> bool:
		"""Pause/resume mpv or the browser video (worker thread)."""
		player = getattr(self, "_mpv_player", None)
		if player is not None:
			self._toggle_watchdog()
			if player.playing:
				player.pause()
			else:
				player.play()
			return True
		if not (self._via_browser and self._current_track_title):
			return False
		if not self.browser_toggle_pause(self._current_track_title):
			print("[playback] pause: the browser did not respond for the song's tab")
			return False
		# The user may have paused in the browser: follow the resulting state.
		paused = getattr(self, "_browser_paused", None)
		if paused is None or paused != self._autoplay_paused:
			self._toggle_watchdog()
		return True
