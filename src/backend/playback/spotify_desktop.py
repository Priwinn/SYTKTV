"""Desktop Spotify playback override mixin."""

import time

from backend.playback.spotify_api import _pause_spotify_compat
from backend.services.media_ids import spotify_track_id
from models import Track


class SpotifyDesktopMixin:

	def play_track(self, track: Track):
		"""Play YouTube in browser and Spotify via cached mpv stems when
		available, else live Spotify Web API (desktop app target)."""
		# Starting a new track invalidates any old browser-YouTube watchdog.
		self._clear_autoplay_bookkeeping()
		if track.platform == "spotify":
			sp_id = spotify_track_id(
				getattr(track, "uri", None) or getattr(track, "url", "") or ""
			)
			if (
				sp_id
				and getattr(self, "_spotify_capture", None) is not None
				and self._spotify_capture.is_cached(sp_id)
			):
				# Processed track: local mpv+stems+lyrics. Ensure live desktop
				# Spotify is paused first so it doesn't keep playing alongside.
				if self._spotify_playing:
					paused = self._spotify_pause()
					if not paused:
						try:
							_pause_spotify_compat()
						except Exception:
							pass
					self._spotify_playing = False
				if self.current_platform == "spotify":
					self.current_platform = None
				self._stop_spotify_capture("cached playback", process=True)
				cached_ok = self._try_play_cached_spotify(track, sp_id)
				if cached_ok:
					print("\n▶️  Now Playing:")
					print(f"   Platform: {track.platform.upper()}")
					print(f"   Title: {track.title}")
					print(f"   Artist: {track.artist}")
					self.played_tracks.append(track)
					key = self._track_key(track)
					self.play_counts[key] = self.play_counts.get(key, 0) + 1
					print(f"   [DEBUG] Play count for '{key}': {self.play_counts[key]}")
					self._save_play_counts()
					self._sync_vr_runtime()
					return
				print("[spotify-cache] cache unavailable; falling back to live Spotify")

		if track.platform != "spotify":
			if getattr(self, "_mpv_player", None) is None and self._spotify_playing:
				paused = self._spotify_pause()
				if not paused:
					print("   [DEBUG] Failed to stop Spotify via API before switching to YouTube.")
					return
				self._stop_spotify_capture("switching to YouTube", process=True)
				self._spotify_playing = False
				self.current_platform = None
			return super().play_track(track)

		# Live desktop Spotify branch (uncached or cache fallback).
		print("\n▶️  Now Playing:")
		print(f"   Platform: {track.platform.upper()}")
		print(f"   Title: {track.title}")
		print(f"   Artist: {track.artist}")

		# Stop mpv synced playback if it was the active YouTube/cached path.
		try:
			self._stop_mpv_player()
		except Exception:
			pass
		self._mpv_last_spid = None
		self._mpv_last_vid = None

		# Ensure browser YouTube tab is closed before switching to Spotify desktop playback.
		if self._youtube_playing and self._current_track_title:
			self._close_browser_tab(self._current_track_title)

		self._youtube_playing = False
		self._spotify_playing = True
		self._via_browser = False  # Spotify API playback; no tab to close
		self.current_platform = "spotify"
		self._current_track_title = track.title
		self._current_track = track

		self._start_spotify_capture(track)
		api_ok = self._spotify_start_track(track)
		if api_ok:
			print("   → Started via Spotify Web API")
			time.sleep(0.8)
			self._focus_spotify_app()
		else:
			print("   [DEBUG] Spotify API play failed. No fallback is enabled.")
			self._stop_spotify_capture("Spotify API start failed", process=False, discard=True)
			# Reset playback state so later pause/stop/switch calls don't
			# act on a track that never started.
			self._spotify_playing = False
			self._via_browser = False
			self.current_platform = None
			self._current_track_title = None
			self._current_track = None
			self._sync_vr_runtime()
			return

		# Advancement is API-poll driven (see _spotify_poll_loop): the
		# poller watches progress/is_playing, detects end/seek/pause, and
		# advances. No wall-clock timer for Spotify tracks.
		self._spotify_expected_uri = self._spotify_uri_for_track(track)
		self._spotify_advanced_uri = None
		self._spotify_last_progress_ms = None
		self._spotify_last_poll_mono = None
		self._spotify_last_playing = None

		self.played_tracks.append(track)
		key = self._track_key(track)
		self.play_counts[key] = self.play_counts.get(key, 0) + 1
		print(f"   [DEBUG] Play count for '{key}': {self.play_counts[key]}")
		self._save_play_counts()
		self._sync_vr_runtime()

	def stop_current(self, wait_after: bool = True):
		"""Stop current track: base handles mpv/cached playback; live desktop
		Spotify pauses via API and finalizes its capture."""
		if getattr(self, "_mpv_player", None) is not None:
			return super().stop_current(wait_after=wait_after)
		if self._spotify_playing:
			self._clear_autoplay_bookkeeping()
			paused = self._spotify_pause()
			if not paused:
				print("   [DEBUG] Spotify API stop failed. No fallback is enabled.")
				return
			self._stop_spotify_capture("track stop", process=True)

			self._youtube_playing = False
			self._spotify_playing = False
			self._via_browser = False
			self._current_track_title = None
			self._current_track = None
			self.current_platform = None

			if wait_after:
				time.sleep(0.2)
			return

		return super().stop_current(wait_after=wait_after)

	def pause_playback(self) -> bool:
		"""Pause/unpause cached mpv via base; live desktop Spotify via API."""
		if getattr(self, "_mpv_player", None) is not None:
			return super().pause_playback()
		if self._spotify_playing:
			# No timer bookkeeping: API position polling is the source of
			# truth for pause/seek state (see _spotify_poll_loop).
			toggled = self._spotify_toggle_playback()
			if not toggled:
				print("   [DEBUG] Spotify API pause/play failed. No fallback is enabled.")
				return False
			return True

		return super().pause_playback()
