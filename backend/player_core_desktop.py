"""Desktop-first player core: Spotify in desktop app, YouTube in browser."""

import os
import threading
import time

import spotipy
from spotipy.exceptions import SpotifyException
from spotipy.oauth2 import SpotifyOAuth

from backend.player_core import RandomPlayer as BrowserHybridPlayer
from backend.services.media_ids import spotify_track_id
from backend.services.spotify_audio import _pause_spotify_playback
from models import Track


class RandomPlayer(BrowserHybridPlayer):
	"""Player core that launches Spotify in desktop app and YouTube in browser."""

	def __init__(self):
		super().__init__()
		self._spotify_api: spotipy.Spotify | None = None
		self._spotify_oauth_manager: SpotifyOAuth | None = None
		self._spotify_auth_failed: bool = False
		self._spotify_device_id: str = os.getenv("SPOTIFY_DEVICE_ID", "").strip()
		self._spotify_auth_lock = threading.Lock()
		# Position poller state (Spotify API-driven advancement/seek resync
		# replacing the old wall-clock autoplay timer for Spotify tracks)
		self._spotify_poll_stop = threading.Event()
		self._spotify_expected_uri: str | None = None
		self._spotify_advanced_uri: str | None = None
		self._spotify_last_progress_ms: int | None = None
		self._spotify_last_poll_mono: float | None = None
		self._spotify_last_playing: bool | None = None
		self._spotify_poll_thread = threading.Thread(target=self._spotify_poll_loop, daemon=True, name="spotify-poller")
		self._spotify_poll_thread.start()

	def _clear_autoplay_bookkeeping(self):
		"""Cancel and clear autoplay timer and pause bookkeeping."""
		if self._autoplay_timer:
			self._autoplay_timer.cancel()
			self._autoplay_timer = None
		self._autoplay_start_time = None
		self._autoplay_duration = None
		self._autoplay_remaining = None
		self._autoplay_paused = False

	def _spotify_uri_for_track(self, track: Track) -> str:
		"""Return a spotify:track URI when possible for desktop app launching."""
		if track.uri and track.uri.startswith("spotify:track:"):
			return track.uri

		url = track.url or ""
		if "spotify.com/track/" not in url:
			return ""

		# Example: https://open.spotify.com/track/<id>?si=...
		track_id = url.split("/track/", 1)[1].split("?", 1)[0].strip("/")
		if not track_id:
			return ""
		return f"spotify:track:{track_id}"

	def _spotify_auth_cache_path(self) -> str:
		"""Return cache path for Spotify user OAuth tokens."""
		env_cache = os.getenv("SPOTIFY_USER_CACHE_PATH", "").strip()
		if env_cache:
			cache_path = env_cache
		else:
			cache_path = os.path.join(self._project_root(), ".spotify_user_token_cache")

		cache_dir = os.path.dirname(cache_path)
		if cache_dir:
			os.makedirs(cache_dir, exist_ok=True)
		return cache_path

	def _spotify_redirect_uri(self) -> str:
		"""Return OAuth redirect URI for Spotify user auth."""
		return os.getenv("SPOTIPY_REDIRECT_URI", "http://127.0.0.1:8888/callback")

	def _spotify_scope(self) -> str:
		"""Scopes required for playback control and navigation."""
		return (
			"user-read-playback-state "
			"user-modify-playback-state "
			"user-read-currently-playing"
		)

	def _build_spotify_oauth_manager(self) -> SpotifyOAuth:
		"""Build Spotify OAuth manager with playback scopes."""
		client_id = (self._spotify_client_id or os.getenv("SPOTIPY_CLIENT_ID", "")).strip()
		client_secret = (self._spotify_client_secret or os.getenv("SPOTIPY_CLIENT_SECRET", "")).strip()
		if not client_id or not client_secret:
			raise RuntimeError("Missing SPOTIPY_CLIENT_ID/SECRET")

		return SpotifyOAuth(
			client_id=client_id,
			client_secret=client_secret,
			redirect_uri=self._spotify_redirect_uri(),
			scope=self._spotify_scope(),
			open_browser=True,
			cache_path=self._spotify_auth_cache_path(),
			# show_dialog must be True for new auth: silent re-auth (dialog
			# suppressed, prior approval) returns a token WITHOUT a refresh
			# token, which then fails with "refresh_token must be supplied"
			# once the access token expires (~1h).
			show_dialog=True,
		)

	def reset_spotify_auth(self):
		"""Reset Spotify API auth state and retry on next control request."""
		self._spotify_api = None
		self._spotify_oauth_manager = None
		self._spotify_auth_failed = False
		try:
			cache_path = self._spotify_auth_cache_path()
			if os.path.exists(cache_path):
				os.remove(cache_path)
		except Exception:
			pass

	def _mark_spotify_auth_failed(self, exc: Exception):
		"""Mark Spotify auth as failed and avoid retry loops until explicit reset."""
		self._spotify_api = None
		self._spotify_oauth_manager = None
		if not self._spotify_auth_failed:
			print(f"   [DEBUG] Spotify auth/server error: {exc}")
			print(f"   [DEBUG] Redirect URI: {self._spotify_redirect_uri()}")
			print("   [DEBUG] Run reset_spotify_auth() after fixing config to retry.")
		self._spotify_auth_failed = True

	def _get_spotify_api(self) -> spotipy.Spotify | None:
		"""Return a Spotify API client using standard Spotipy OAuth flow."""
		if self._spotify_api is not None:
			return self._spotify_api
		if self._spotify_auth_failed:
			return None

		with self._spotify_auth_lock:
			if self._spotify_api is not None:
				return self._spotify_api

			try:
				auth_manager = self._spotify_oauth_manager or self._build_spotify_oauth_manager()
				self._spotify_oauth_manager = auth_manager
				self._spotify_api = spotipy.Spotify(auth_manager=auth_manager, requests_timeout=10, retries=2)
				# Triggers OAuth only when needed and verifies token is valid.
				self._spotify_api.current_user()
				self._spotify_auth_failed = False
				return self._spotify_api
			except Exception as exc:
				self._mark_spotify_auth_failed(exc)
				return None

	def _pick_spotify_device_id(self, sp: spotipy.Spotify) -> str | None:
		"""Pick an active or likely desktop-capable Spotify Connect device."""
		if self._spotify_device_id:
			return self._spotify_device_id

		try:
			devices_resp = sp.devices() or {}
			devices = devices_resp.get("devices", []) or []
			if not devices:
				return None

			active = next((d for d in devices if d.get("is_active")), None)
			if active and active.get("id"):
				self._spotify_device_id = active["id"]
				return self._spotify_device_id

			desktop = next((d for d in devices if d.get("type") == "Computer" and d.get("id")), None)
			if desktop:
				self._spotify_device_id = desktop["id"]
				return self._spotify_device_id

			first = next((d for d in devices if d.get("id")), None)
			if first:
				self._spotify_device_id = first["id"]
				return self._spotify_device_id
		except Exception as exc:
			print(f"   [DEBUG] Failed to list Spotify devices: {exc}")

		return None

	def _ensure_spotify_device(self, sp: spotipy.Spotify) -> str | None:
		"""Try to transfer playback to an available Spotify device."""
		device_id = self._pick_spotify_device_id(sp)
		if not device_id:
			return None

		try:
			sp.transfer_playback(device_id=device_id, force_play=False)
		except SpotifyException as exc:
			# Device might already be active or temporarily unavailable.
			print(f"   [DEBUG] Spotify transfer playback warning: {exc}")
		except Exception as exc:
			self._mark_spotify_auth_failed(exc)
		return device_id

	# --- Spotify position polling (API-driven advancement) ---
	# Replaces the wall-clock autoplay timer for Spotify tracks: polls
	# current_playback() sparsely (5s, tightening to 1s near track end),
	# resyncs the sync clock on seek/pause changes reported by the API,
	# and advances the queue when progress reaches the end. Rate-limit
	# aware: 429 -> honor Retry-After (spotipy already retries twice;
	# we then back off without tripping the auth-failed latch).

	def _spotify_poll_loop(self):
		fail_streak = 0
		while not self._spotify_poll_stop.is_set():
			if not self._spotify_playing or self.current_platform != "spotify":
				self._spotify_poll_stop.wait(0.5)
				continue
			sp = self._get_spotify_api()
			if sp is None:
				# Auth failed (latched until reset_spotify_auth) or transient:
				# wait and retry without spinning.
				self._spotify_poll_stop.wait(5.0)
				continue
			try:
				pb = sp.current_playback(additional_types="track")
			except SpotifyException as exc:
				if getattr(exc, "http_status", None) == 429:
					wait = 5.0
					try:
						headers = getattr(exc, "headers", None) or {}
						wait = min(60.0, max(5.0, float(headers.get("Retry-After", 5)) * 1.3))
					except Exception:
						pass
					print(f"[spotify-poll] rate limited (429), backing off {wait:.0f}s")
					self._spotify_poll_stop.wait(wait)
					continue
				fail_streak += 1
				if fail_streak == 1:
					print(f"[spotify-poll] current_playback failed: {exc}")
				self._spotify_poll_stop.wait(5.0)
				continue
			except Exception as exc:
				fail_streak += 1
				if fail_streak == 1:
					print(f"[spotify-poll] current_playback failed: {exc}")
				self._spotify_poll_stop.wait(5.0)
				continue
			fail_streak = 0
			interval = 5.0
			if pb and pb.get("item"):
				interval = self._handle_spotify_playback(pb)
			self._spotify_poll_stop.wait(interval)

	def _handle_spotify_playback(self, pb: dict) -> float:
		"""Process one current_playback payload. Returns next poll interval."""
		item = pb.get("item") or {}
		uri = item.get("uri")
		dur_ms = int(item.get("duration_ms") or 0)
		prog_ms = int(pb.get("progress_ms") or 0)
		playing = bool(pb.get("is_playing"))
		now = time.monotonic()

		if uri != self._spotify_expected_uri:
			# Item changed (our own API skip or user skip in the app):
			# adopt it as expected and resync — end-detection continues
			# against the new item's duration.
			self._spotify_expected_uri = uri
			self._spotify_advanced_uri = None
			self._spotify_last_progress_ms = prog_ms
			self._spotify_last_poll_mono = now
			self._spotify_last_playing = playing
			print(f"[spotify-poll] adopted item {uri} at {prog_ms / 1000:.1f}s")
			return 5.0

		# Seek / pause-state detection vs. expected progress.
		if self._spotify_last_poll_mono is not None and self._spotify_last_progress_ms is not None:
			expected = self._spotify_last_progress_ms
			if self._spotify_last_playing:
				expected += (now - self._spotify_last_poll_mono) * 1000.0
			seeked = abs(prog_ms - expected) > 2000
			pause_changed = playing != self._spotify_last_playing
			if seeked or pause_changed:
				print(f"[spotify-poll] transport change at {prog_ms / 1000:.1f}s (playing={playing}, seeked={seeked})")
		self._spotify_last_progress_ms = prog_ms
		self._spotify_last_poll_mono = now
		self._spotify_last_playing = playing

		# End detection: within 1.5s of the track end, advance once.
		if dur_ms and prog_ms >= dur_ms - 1500 and self._spotify_advanced_uri != uri:
			self._spotify_advanced_uri = uri
			print(f"[spotify-poll] track ended at {prog_ms / 1000:.1f}s/{dur_ms / 1000:.1f}s — advancing")
			self._on_track_end()
			return 5.0

		# Tighten polling near the end so advancement is prompt; stay
		# sparse (5s = 12 req/min) elsewhere to respect API rate limits.
		if dur_ms and (dur_ms - prog_ms) < 12000:
			return 1.0
		return 5.0

	def _spotify_bg_start_uri(self, uri: str, start_pos_ms: int = 0) -> bool:
		"""Start a background-prefetch track via Spotify Web API so the
		desktop Spotify window is not activated/brought to focus; supports
		resuming at position_ms after an interruption."""
		sp = self._get_spotify_api()
		if sp is None:
			return False
		device_id = self._ensure_spotify_device(sp)
		try:
			kwargs = {"uris": [uri]}
			if device_id:
				kwargs["device_id"] = device_id
			if start_pos_ms and int(start_pos_ms) > 0:
				kwargs["position_ms"] = int(start_pos_ms)
			sp.start_playback(**kwargs)
			return True
		except SpotifyException as exc:
			print(f"[spotify-capture] background API start failed: {exc}")
			return False
		except Exception as exc:
			self._mark_spotify_auth_failed(exc)
			return False

	def _spotify_api_pause(self, sp, context: str = "") -> bool:
		"""Pause active Spotify playback via Web API. Tries without device_id
		first (works regardless of Computer-device restriction), then with the
		cached device_id. Returns False without printing if both fail."""
		errors = []
		try:
			sp.pause_playback()
			return True
		except SpotifyException as exc:
			errors.append(exc)
		except Exception as exc:
			self._mark_spotify_auth_failed(exc)
			return False
		device_id = self._pick_spotify_device_id(sp)
		if device_id:
			try:
				sp.pause_playback(device_id=device_id)
				return True
			except SpotifyException as exc:
				errors.append(exc)
			except Exception as exc:
				self._mark_spotify_auth_failed(exc)
		if context and errors:
			print(f"[spotify-capture] {context} API pause failed: {errors[-1]}")
		return False

	def _spotify_bg_pause(self) -> bool:
		"""Pause background-prefetch playback via Spotify Web API (no focus);
		falls back to targeted WM_APPCOMMAND if the API is unavailable."""
		sp = self._get_spotify_api()
		if sp is not None:
			try:
				pb = sp.current_playback()
				if pb is not None and not pb.get("is_playing"):
					return True
			except Exception:
				pass
			if self._spotify_api_pause(sp, "background"):
				return True
		paused = _pause_spotify_playback()
		if not paused:
			print("[spotify-capture] background pause fallback found no Spotify window")
		return paused

	def _spotify_start_track(self, track: Track) -> bool:
		"""Play a specific track via Spotify Web API."""
		sp = self._get_spotify_api()
		if sp is None:
			return False

		uri = self._spotify_uri_for_track(track)
		if not uri:
			return False

		device_id = self._ensure_spotify_device(sp)
		try:
			if device_id:
				sp.start_playback(device_id=device_id, uris=[uri])
			else:
				sp.start_playback(uris=[uri])
			return True
		except SpotifyException as exc:
			print(f"   [DEBUG] Spotify API start_playback failed: {exc}")
			return False
		except Exception as exc:
			self._mark_spotify_auth_failed(exc)
			return False

	def _spotify_pause(self) -> bool:
		"""Pause Spotify playback via API (fallback: targeted window pause)."""
		sp = self._get_spotify_api()
		if sp is not None and self._spotify_api_pause(sp):
			return True
		return _pause_spotify_playback()

	def _spotify_toggle_playback(self) -> bool:
		"""Toggle Spotify playback via API (pause if playing, otherwise resume)."""
		sp = self._get_spotify_api()
		if sp is None:
			return False

		device_id = self._pick_spotify_device_id(sp)
		try:
			playback = sp.current_playback() or {}
			if playback.get("is_playing"):
				if self._spotify_api_pause(sp):
					return True
				return _pause_spotify_playback()
			if device_id:
				sp.start_playback(device_id=device_id)
			else:
				sp.start_playback()
			return True
		except SpotifyException as exc:
			print(f"   [DEBUG] Spotify API play/pause toggle failed: {exc}")
			return False
		except Exception as exc:
			self._mark_spotify_auth_failed(exc)
			return False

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
							_pause_spotify_playback()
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
		# No eager lyrics fetch (extension handles display; see player_core).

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

