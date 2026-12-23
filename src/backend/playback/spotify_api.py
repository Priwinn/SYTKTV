"""Desktop Spotify API/auth and playback polling mixin."""

import os
import sys
import threading
import time

import requests
import spotipy
from spotipy.exceptions import SpotifyException
from spotipy.oauth2 import SpotifyOAuth

from backend.playback.spotify_end import SpotifyEndTracker
from backend.services.spotify_audio import _pause_spotify_playback
from models import Track


def _pause_spotify_compat():
    """Resolve the legacy facade symbol lazily so monkeypatches keep working."""
    pcd = sys.modules.get("backend.player_core_desktop")
    if pcd is not None:
        fn = getattr(pcd, "_pause_spotify_playback", None)
        if callable(fn):
            return fn()
    return _pause_spotify_playback()


class SpotifyApiMixin:

	_AUTH_RETRY_SEC = 60.0

	def __init__(self):
		super().__init__()
		self._spotify_api: spotipy.Spotify | None = None
		self._spotify_oauth_manager: SpotifyOAuth | None = None
		self._spotify_auth_failed: bool = False
		self._spotify_auth_failed_at = 0.0
		self._spotify_auth_retried = False
		self._spotify_auth_generation = 0
		self._spotify_device_id: str = os.getenv("SPOTIFY_DEVICE_ID", "").strip()
		self._spotify_auth_lock = threading.Lock()
		# Position poller state (Spotify API-driven advancement/seek resync
		# replacing the old wall-clock autoplay timer for Spotify tracks)
		self._spotify_poll_stop = threading.Event()
		self._spotify_poll_wake = threading.Event()
		self._spotify_tracker: SpotifyEndTracker | None = None
		self._spotify_poll_thread = threading.Thread(target=self._spotify_poll_loop, daemon=True, name="spotify-poller")
		self._spotify_poll_thread.start()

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

	def reset_spotify_auth(self, clear_token: bool = True):
		"""Forget the client and any failure; the next control request
		authorises again. ``clear_token`` also drops the cached user token."""
		self._spotify_auth_generation += 1
		self._spotify_api = None
		self._spotify_oauth_manager = None
		self._spotify_auth_failed = False
		self._spotify_auth_retried = False
		self._spotify_device_id = os.getenv("SPOTIFY_DEVICE_ID", "").strip()
		if not clear_token:
			return
		try:
			cache_path = self._spotify_auth_cache_path()
			if os.path.exists(cache_path):
				os.remove(cache_path)
		except Exception:
			pass

	def _mark_spotify_auth_failed(self, exc: Exception):
		"""Disable Spotify after an auth failure; one automatic retry follows
		after a cooldown, and changing the credentials resets it.

		Network errors (timeout/offline) are transient: drop the client so the
		next request rebuilds it, but do not disable Spotify."""
		self._spotify_api = None
		if isinstance(exc, requests.exceptions.RequestException):
			print(f"   [DEBUG] Spotify network error (will retry): {exc}")
			return
		self._spotify_oauth_manager = None
		if not self._spotify_auth_failed:
			print(f"   [DEBUG] Spotify auth/server error: {exc}")
			print(f"   [DEBUG] Redirect URI: {self._spotify_redirect_uri()}")
			print("   [DEBUG] Fix the Spotify ID/secret in Advanced if they are wrong.")
		self._spotify_auth_failed = True
		self._spotify_auth_failed_at = time.monotonic()

	def _spotify_auth_retry_due(self) -> bool:
		return (
			not self._spotify_auth_retried
			and time.monotonic() - self._spotify_auth_failed_at >= self._AUTH_RETRY_SEC
		)

	def _get_spotify_api(self) -> spotipy.Spotify | None:
		"""Return a Spotify API client using standard Spotipy OAuth flow."""
		if self._spotify_api is not None:
			return self._spotify_api
		if self._spotify_auth_failed and not self._spotify_auth_retry_due():
			return None

		with self._spotify_auth_lock:
			if self._spotify_api is not None:
				return self._spotify_api
			retrying = self._spotify_auth_failed
			if retrying:
				if not self._spotify_auth_retry_due():
					return None
				self._spotify_auth_retried = True
			generation = self._spotify_auth_generation

			try:
				auth_manager = self._spotify_oauth_manager or self._build_spotify_oauth_manager()
				# The automatic retry never opens the login page again: it
				# needs a cached token that is valid or can be refreshed.
				if retrying and not auth_manager.validate_token(
					auth_manager.cache_handler.get_cached_token()
				):
					return None
				api = spotipy.Spotify(auth_manager=auth_manager, requests_timeout=10, retries=2)
				# Triggers OAuth only when needed and verifies token is valid.
				api.current_user()
			except Exception as exc:
				if generation == self._spotify_auth_generation:
					self._mark_spotify_auth_failed(exc)
				return None
			if generation != self._spotify_auth_generation:
				return None  # credentials changed while authorising
			self._spotify_oauth_manager = auth_manager
			self._spotify_api = api
			self._spotify_auth_failed = False
			self._spotify_auth_retried = False
			return api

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

	def _on_spotify_device(self, sp, device_id, call):
		"""Run ``call(device_id)``; if Spotify says the device is gone, forget
		the cached id, pick a device again and retry once."""
		try:
			call(device_id)
		except SpotifyException as exc:
			if not (
				getattr(exc, "http_status", None) == 404
				or "device not found" in str(exc).lower()
			):
				raise
			print("   [DEBUG] Spotify device not found; picking another one")
			self._spotify_device_id = ""
			call(self._ensure_spotify_device(sp))

	def _track_spotify_playback(self, track: Track):
		"""Expect ``track`` to be what Spotify plays from now on."""
		self._spotify_tracker = SpotifyEndTracker(
			self._spotify_uri_for_track(track),
			int((track.duration or 0) * 1000),
			self._session_token,
		)
		self._spotify_poll_wake.set()

	def _reset_spotify_tracking(self):
		self._spotify_tracker = None

	def _stop_spotify_poller(self):
		self._spotify_poll_stop.set()
		self._spotify_poll_wake.set()

	def _spotify_poll_loop(self):
		fail_streak = 0
		wake = self._spotify_poll_wake
		while True:
			wake.clear()
			if self._spotify_poll_stop.is_set():
				return
			if self._spotify_pause_retries > 0:
				self._dispatch("pause-retry", self._cmd_retry_spotify_pause)
				wake.wait(3.0)
				continue
			tracker = self._spotify_tracker
			if tracker is None or not self._spotify_playing:
				wake.wait(0.5)
				continue
			sp = self._get_spotify_api()
			if sp is None:
				wake.wait(tracker.next_interval())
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
					self._spotify_poll_stop.wait(wait)  # honour it
					continue
				fail_streak += 1
				if fail_streak == 1:
					print(f"[spotify-poll] current_playback failed: {exc}")
				wake.wait(tracker.next_interval())
				continue
			except Exception as exc:
				fail_streak += 1
				if fail_streak == 1:
					print(f"[spotify-poll] current_playback failed: {exc}")
				wake.wait(tracker.next_interval())
				continue
			fail_streak = 0
			wake.wait(self._handle_spotify_playback(pb, tracker))

	def _handle_spotify_playback(self, pb: dict | None, tracker: SpotifyEndTracker) -> float:
		"""Process one current_playback payload. Returns next poll interval."""
		if tracker is not self._spotify_tracker:
			return 0.0  # the track changed while the request was running
		event = tracker.observe(pb)
		if event == "ended":
			print("[spotify-poll] track ended — advancing")
			self.notify_track_ended(tracker.token)
		elif event == "adopted":
			print(f"[spotify-poll] adopted item {tracker.uri}")
		elif event == "transport":
			print(f"[spotify-poll] pause/seek at {tracker.progress / 1000:.1f}s")
			self._dispatch(
				"capture", self._invalidate_spotify_capture,
				tracker.token, "pause or seek in Spotify",
			)
		return tracker.next_interval()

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
			if start_pos_ms and int(start_pos_ms) > 0:
				kwargs["position_ms"] = int(start_pos_ms)
			self._on_spotify_device(sp, device_id, lambda d: sp.start_playback(
				**kwargs, **({"device_id": d} if d else {})
			))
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
				self._on_spotify_device(sp, device_id, lambda d: sp.pause_playback(
					**({"device_id": d} if d else {})
				))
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
		paused = _pause_spotify_compat()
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
			self._on_spotify_device(sp, device_id, lambda d: sp.start_playback(
				uris=[uri], **({"device_id": d} if d else {})
			))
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
		return _pause_spotify_compat()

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
				return _pause_spotify_compat()
			self._on_spotify_device(sp, device_id, lambda d: sp.start_playback(
				**({"device_id": d} if d else {})
			))
			return True
		except SpotifyException as exc:
			print(f"   [DEBUG] Spotify API play/pause toggle failed: {exc}")
			return False
		except Exception as exc:
			self._mark_spotify_auth_failed(exc)
			return False
