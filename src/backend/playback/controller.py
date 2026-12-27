"""Extracted player-core mixin: track playback, transport and current-playing state."""

from backend.playback.worker import Superseded
from backend.lyrics.asr_text import _zh_to_simplified
from backend.services.media_ids import spotify_track_id, youtube_video_id
from models import Track


class PlaybackControllerMixin:

	def display_title_artist(self, track):
		"""Title/artist for display, in the chosen Chinese characters."""
		names = self._identified_title_artist(track)
		if self.get_chinese_script() != "simplified":
			return names
		simplified = tuple(_zh_to_simplified(name) for name in names)
		if simplified != names and self._is_chinese_song(track):
			return simplified
		return names

	def _is_chinese_song(self, track):
		"""True when the song's language is known to be Chinese. Japanese
		names use many of the same characters (東京), so the characters alone
		don't tell."""
		try:
			if getattr(track, "platform", None) == "spotify":
				source = self._spotify_capture
				key = spotify_track_id(
					getattr(track, "uri", None) or getattr(track, "url", "") or ""
				)
			else:
				source = self._preprocess
				key = youtube_video_id(getattr(track, "url", "") or "")
			return bool(source is not None and key and source.is_chinese(key))
		except Exception:
			return False

	def _identified_title_artist(self, track):
		"""YouTube rows prefer the LLM-identified title/artist when
		available, falling back to the raw YouTube metadata per field."""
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
