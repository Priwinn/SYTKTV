"""Extracted player-core mixin: lifecycle, queue access and public facade hooks."""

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
    _is_legacy_correction_default,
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


class PlayerCoreMixin:

	def __init__(self):
		self.youtube_tracks: list[Track] = []
		self.spotify_tracks: list[Track] = []
		self.all_tracks: list[Track] = []
		# False when desktop Spotify was not launched at startup; unprocessed
		# Spotify tracks are then kept out of the queue (cached ones still play).
		self._spotify_available: bool = True
		self.played_tracks: list[Track] = []
		self.current_browser_process: Optional[subprocess.Popen] = None
		self.current_platform: Optional[str] = None

		# Playlist refresh settings
		self._refresh_thread: Optional[threading.Thread] = None
		self._stop_refresh = threading.Event()
		self._playlist_lock = threading.Lock()
		self._youtube_url: str = ""
		self._spotify_url: str = ""
		self._spotify_client_id: str = ""
		self._spotify_client_secret: str = ""
		self.refresh_interval: int = 10  # seconds
		# Reused across refreshes so caches (Spotify user names, client) survive
		self._youtube_service = None
		self._spotify_service = None
		self._spotify_service_key = None
		self._youtube_playing: bool = False
		self._spotify_playing: bool = False
		self._current_track_title: Optional[str] = None
		self._current_track = None
		# play counts keyed by track identifier
		self.play_counts: dict[str, int] = {}
		# autoplay timer
		self._autoplay_timer: Optional[threading.Timer] = None
		# Autoplay timer bookkeeping for pause/resume
		self._autoplay_start_time: Optional[float] = None
		self._autoplay_duration: Optional[float] = None
		self._autoplay_remaining: Optional[float] = None
		self._autoplay_paused: bool = False
		# queue for upcoming tracks
		self._queue: list[Track] = []
		# Persisted order in which tracks were added to the queue (newest = highest)
		self._queue_added_seq: dict[str, int] = {}
		self._queue_added_counter: int = 0
		# Next Up window handle (optional)
		self._next_up_window = None
		# Last browser window a tab was successfully focused in (tried first)
		self._last_browser_window = None
		# Extension position bridge (seek/pause/ended reports resync the
		# autoplay watchdog when the user manipulates the YouTube UI
		# directly instead of the SYTKTV UI)
		self._bridge_lock = threading.Lock()
		self._position_bridge_server = None
		# Remote preprocess cache role/settings (Advanced UI): off|server|client
		self._remote_cache_url = os.getenv("SYTKTV_REMOTE_CACHE_URL", "").strip()
		self._remote_cache_token = os.getenv("SYTKTV_REMOTE_CACHE_TOKEN", "").strip()
		self._remote_cache_host = (
			os.getenv("SYTKTV_REMOTE_CACHE_HOST", "0.0.0.0").strip() or "0.0.0.0"
		)
		try:
			self._remote_cache_port = int(
				os.getenv("SYTKTV_REMOTE_CACHE_PORT", "8790") or 8790
			)
		except Exception:
			self._remote_cache_port = 8790
		_remote_serve_env = str(
			os.getenv("SYTKTV_REMOTE_CACHE_SERVE", "0")
		).strip().lower() in ("1", "true", "yes", "on")
		self._remote_cache_role = (
			"server" if _remote_serve_env
			else ("client" if self._remote_cache_url else "off")
		)
		self._gemini_api_key_value = os.getenv("SYTKTV_GEMINI_API_KEY", "").strip()
		self._cohere_asr_model = normalize_cohere_model(
			os.getenv("SYTKTV_COHERE_MODEL", "")
		)
		self._separator_preset = normalize_separator_preset(
			os.getenv("SYTKTV_SEP_PRESET", "")
		)
		_llm_model_raw = os.getenv("SYTKTV_LLM_CORRECT_MODEL", "").strip()
		if not _llm_model_raw or (
			_is_legacy_correction_default(_llm_model_raw)
			and os.getenv("SYTKTV_LLM_CORRECT_MODEL_USER", "") != "1"
		):
			_chain = _llm_correction_models()
			_llm_model_raw = _chain[0] if _chain else DEFAULT_LLM_CORRECT_MODEL
		self._llm_correct_model = _llm_model_raw
		try:
			os.environ["SYTKTV_LLM_CORRECT_MODEL"] = _llm_model_raw
		except Exception:
			pass
		# Whether to show who added tracks in the Next Up window
		self._show_adder_nextup = False
		# Swap display roles: False = playing on primary / UI on secondary,
		# True = playing on secondary / UI on primary.
		self._swap_screens = False
		self._playing_screen_index = None
		# Optional live VR mix controller UI.
		self._vr_mix_controller = None
		self._vr_live_thread: Optional[threading.Thread] = None
		self._vr_live_harness = None
		self._vr_live_cancel: Optional[threading.Event] = None
		self._vr_live_lock = threading.Lock()
		# Vocal mix level to restore when VR is turned back on
		self._vr_last_mix: Optional[float] = None
		# Per-app output routing state (SoundVolumeView)
		self._vr_on: bool = False
		self._vr_live_active: bool = False
		self._spotify_capture = None
		self._vr_apps_routed: bool = False
		self._vr_global_routed: bool = False
		self._vr_restore_device: Optional[str] = None
		self._vr_restore_device_id: Optional[str] = None
		self._vr_restore_device_friendly: Optional[str] = None
		self._vr_restore_app_friendly: dict[str, str] = {}
		self._vr_restore_output_index: Optional[int] = None
		self._vr_output_override: Optional[int] = None
		self._vr_output_device_pref: Optional[str] = os.getenv("SYTKTV_VR_OUTPUT_DEVICE", "").strip() or None
		self._vr_devices_cache: Optional[tuple[float, list]] = None
		# Load persisted play counts and queue-addition order from disk if present
		self._load_play_counts()
		self._load_queue_added_order()
		# Start the extension position bridge (loopback HTTP, best-effort:
		# if the port is taken the extension simply keeps working standalone)
		try:
			from backend.services.position_bridge import start_position_bridge

			self._position_bridge_server, _bridge_thread = start_position_bridge(self)
		except Exception as e:
			print(f"[bridge] failed to start: {e}")
		# YouTube preprocess cache + mpv synced playback (optional path;
		# any failure falls back to browser playback)
		self._mpv_player = None
		self._via_browser = False  # True only while a browser tab owns playback
		self._mpv_generation = 0
		self._mpv_last_vid = None
		self._mpv_last_spid = None
		self._preprocess = None
		self._remote_cache_server = None
		try:
			self._preprocess = PreprocessManager(
				queue_provider=self._queue_snapshot,
				on_status_change=lambda _vid: self.update_menu_file(),
				protected_provider=self._cache_protected_ids,
			)
			self._preprocess.start()
		except Exception as e:
			print(f"[preprocess] unavailable: {e}")
		# Spotify-only cable capture + background separation cache (optional;
		# toggled in Next Up > Preprocess or SYTKTV_SPOTIFY_CAPTURE=1).
		self._spotify_capture_pref = True
		try:
			from backend.services.spotify_capture import SpotifyCaptureManager

			_sp_cache_dir = os.getenv("SYTKTV_SPOTIFY_CACHE_DIR", "").strip() or os.path.join(
				self._project_root(), "data", "spotify_cache"
			)
			self._spotify_capture = SpotifyCaptureManager(
				cache_root=_sp_cache_dir,
				settings_provider=lambda: (
					self.get_preprocess_sep_parallel(),
					self.get_preprocess_sep_batch(),
				),
				lyrics_manager=self._preprocess,
				queue_provider=self._queue_snapshot,
				busy_provider=self._spotify_background_busy,
				cache_limit_provider=self._spotify_cache_limit,
				start_uri_fn=self._spotify_bg_start_uri,
				pause_fn=self._spotify_bg_pause,
				protected_provider=self._cache_protected_ids,
			)
			self._spotify_capture_pref = bool(self._spotify_capture.get_enabled())
			# Master preprocessing off: keep the capture manager (cache
			# scanning/cached playback) but stop live capture/prefetch.
			if self._preprocess is not None and not self.get_preprocess_enabled():
				if self._spotify_capture_pref:
					self._spotify_capture.set_enabled(False)
		except Exception as e:
			print(f"[spotify-capture] unavailable: {e}")
		# Optional remote cache service hosted on this (preprocessing) machine.
		# Eviction stays centralized here because clients report played events.
		if self._remote_cache_role == "server" and self._preprocess is not None:
			try:
				# If the same .env also has a client URL, server role wins.
				self._preprocess.configure_remote_cache("", "")
			except Exception:
				pass
			if self._spotify_capture is not None:
				try:
					self._spotify_capture.configure_remote_cache("", "")
				except Exception:
					pass
			try:
				self._start_remote_cache_server()
			except Exception as e:
				print(f"[remote-cache] server failed to start: {e}", flush=True)
		# Lyrics source (auto/lrc/asr) + per-video subtitle offsets for
		# preprocessed (mpv) playback, mirroring the extension controls.
		self._lyrics_source = "auto"
		self._display_lines = 2  # current + next preview (extension mode 2)
		self._romanization_mode = "above"  # off|above|only (extension always annotates)
		self._subtitle_scale = 1.0
		self._preprocess_offsets = {}
		self._saved_voice_mix = None
		self._load_ui_settings()
		import atexit as _atexit

		_atexit.register(self.shutdown)

	def _project_root(self) -> str:
		# src/backend/core/player.py -> repository root
		return os.path.dirname(
			os.path.dirname(
				os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
			)
		)

	def _stop_remote_cache_server(self):
		server = getattr(self, "_remote_cache_server", None)
		self._remote_cache_server = None
		if server is not None:
			try:
				server.stop()
			except Exception:
				pass
			print("[remote-cache] server stopped", flush=True)

	def _start_remote_cache_server(self):
		if self._preprocess is None:
			raise RuntimeError("preprocess manager unavailable")
		self._stop_remote_cache_server()
		from backend.services.remote_cache import RemoteCacheServer

		host = str(getattr(self, "_remote_cache_host", "0.0.0.0") or "0.0.0.0")
		try:
			port = int(getattr(self, "_remote_cache_port", 8790) or 8790)
		except Exception:
			port = 8790
		token = str(getattr(self, "_remote_cache_token", "") or "").strip()
		if host not in ("127.0.0.1", "localhost", "::1") and not token:
			raise RuntimeError(
				"remote cache token is required when binding a non-loopback host"
			)
		server = RemoteCacheServer(
			self._preprocess,
			spotify_manager=getattr(self, "_spotify_capture", None),
			host=host,
			port=port,
			token=token,
		)
		server.start()
		self._remote_cache_server = server
		print(
			f"[remote-cache] serving preprocess + spotify cache on {host}:{server.port}",
			flush=True,
		)
		return server

	def shutdown(self):
		"""Stop mpv playback and the preprocess worker/POT server (app exit)."""
		try:
			self._stop_mpv_player()
		except Exception:
			pass
		# Safety: if a live desktop Spotify track was still marked playing,
		# pause it before the process exits.
		if getattr(self, "_spotify_playing", False):
			pause = getattr(self, "_spotify_pause", None)
			if callable(pause):
				try:
					pause()
				except Exception:
					pass
		self._stop_remote_cache_server()
		if getattr(self, "_spotify_capture", None) is not None:
			try:
				self._spotify_capture.shutdown()
			except Exception:
				pass
		if getattr(self, "_preprocess", None) is not None:
			try:
				self._preprocess.stop()
			except Exception:
				pass

	def start_menu_window(self):
		"""Start the PySide6 Next Up window. Call
		run_menu_window_event_loop() on the main thread after this returns."""
		if self._next_up_window:
			return
		from ui.menu_window_qt import Menu as QtMenu

		menu = QtMenu(self)
		self._next_up_window = menu
		menu.start()

	def run_menu_window_event_loop(self):
		"""Run the PySide6 Qt event loop on the main thread, if active."""
		w = self._next_up_window
		if w is not None and hasattr(w, "run_event_loop"):
			return w.run_event_loop()
		return None

	def stop_menu_window(self):
		"""Stop the Next Up (Menu) GUI window if running."""
		self._restore_app_routing()
		self.stop_vr_live_processing()
		if self._next_up_window:
			self._next_up_window.stop()
			self._next_up_window = None

	def toggle_show_adder_menu(self):
		"""Toggle displaying who added tracks in the Next Up (Menu) window."""
		self._show_adder_nextup = not getattr(self, "_show_adder_nextup", False)
		self._save_offsets()
		status = "ON" if self._show_adder_nextup else "OFF"
		print(f"Next Up: show adder {status}")
		# Force immediate refresh
		self.update_menu_file()

	def update_menu_file(self):
		"""Update the Next Up (Menu) display (GUI). This replaces the previous next_up.txt file.

		If a GUI window is running, schedule an update; otherwise do nothing.
		"""
		if not self._queue:
			return
		self._refresh_mpv_banner_if_changed()
		if self._next_up_window:
			with self._playlist_lock:
				q_copy = list(self._queue)
				self._next_up_window.schedule_update(q_copy)

	def _queue_snapshot(self):
		with self._playlist_lock:
			return list(self._queue)

	def _cache_protected_ids(self):
		"""IDs that cache eviction must not delete (current playback)."""
		ids = set()
		tr = getattr(self, "_current_track", None)
		if tr is not None:
			vid = youtube_video_id(getattr(tr, "url", "") or "")
			if vid:
				ids.add(str(vid))
			sid = spotify_track_id(
				getattr(tr, "uri", None) or getattr(tr, "url", "") or ""
			)
			if sid:
				ids.add(str(sid))
		if getattr(self, "_mpv_player", None) is not None:
			for key in ("_mpv_last_vid", "_mpv_last_spid"):
				val = getattr(self, key, None)
				if val:
					ids.add(str(val))
		return ids

	def preprocess_ready_ids(self):
		if self._preprocess is None:
			return set()
		try:
			return self._preprocess.ready_ids()
		except Exception:
			return set()

	def spotify_capture_ready_ids(self):
		if self._spotify_capture is None:
			return set()
		try:
			return self._spotify_capture.ready_ids()
		except Exception:
			return set()

	def spotify_capture_progress(self):
		"""Live (track_id, stage, fraction_or_None) for the Next Up
		Spotify progress strip, or None."""
		if self._spotify_capture is None:
			return None
		try:
			return self._spotify_capture.progress_snapshot()
		except Exception:
			return None

	def preprocess_progress(self):
		"""(video_id, stage, fraction) of the active preprocess item, or None."""
		if getattr(self, "_preprocess", None) is None:
			return None
		try:
			return self._preprocess.progress_snapshot()
		except Exception:
			return None

	def get_vr_mix_controller(self):
		"""Return a shared StemMixController instance for live voice-mix UI."""
		if self._vr_mix_controller is not None:
			return self._vr_mix_controller

		from vr.rt_audio_harness import StemMixController

		_mix = self._saved_voice_mix if getattr(self, "_saved_voice_mix", None) is not None else 0.2
		self._vr_mix_controller = StemMixController(vocal_mix=_mix, mode="add-vocals")
		return self._vr_mix_controller
