"""Backend player core and playback/session logic."""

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


class RandomPlayer:
	"""Main player that randomly selects and plays content."""

	def __init__(self):
		self.youtube_tracks: list[Track] = []
		self.spotify_tracks: list[Track] = []
		self.all_tracks: list[Track] = []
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
		self._gemini_api_key_value = os.getenv("SYTKTV_GEMINI_API_KEY", "").strip()
		self._cohere_asr_model = normalize_cohere_model(
			os.getenv("SYTKTV_COHERE_MODEL", "")
		)
		self._separator_preset = normalize_separator_preset(
			os.getenv("SYTKTV_SEP_PRESET", "")
		)
		_llm_model_raw = os.getenv("SYTKTV_LLM_CORRECT_MODEL", "").strip()
		if not _llm_model_raw or _llm_model_raw == _LEGACY_LLM_CORRECT_DEFAULT:
			_chain = _llm_correction_models()
			_llm_model_raw = _chain[0] if _chain else DEFAULT_LLM_CORRECT_MODEL
		self._llm_correct_model = _llm_model_raw
		try:
			os.environ["SYTKTV_LLM_CORRECT_MODEL"] = _llm_model_raw
		except Exception:
			pass
		# Whether to show who added tracks in the Next Up window
		self._show_adder_nextup = False
		# Optional Demucs live mix slider integration for the main menu UI.
		self._demucs_mix_controller = None
		self._demucs_live_thread: Optional[threading.Thread] = None
		self._demucs_live_harness = None
		self._demucs_live_lock = threading.Lock()
		# Separator prewarmed at startup (consumed by first harness build)
		self._prewarmed_separator = None
		self._demucs_sep_prewarm_started = False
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
		except Exception as e:
			print(f"[spotify-capture] unavailable: {e}")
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
		return os.path.dirname(os.path.dirname(__file__))

	def _load_ui_settings(self):
		"""Load saved UI settings/offsets from preprocess_offsets.json."""
		try:
			_op = os.path.join(self._project_root(), "preprocess_offsets.json")
			if not os.path.exists(_op):
				return
			with open(_op, encoding="utf-8") as _f:
				_data = json.load(_f)
			if not isinstance(_data, dict):
				return
			for _key in list(_data.keys()):
				if not str(_key).startswith("__"):
					continue
				_val = _data.pop(_key)
				try:
					if _key == "__subtitle_scale__":
						self._subtitle_scale = float(_val)
					elif _key == "__lyrics_source__":
						_src = str(_val or "auto").lower()
						if _src in ("auto", "lrc", "cc", "asr"):
							self._lyrics_source = _src
					elif _key == "__display_lines__":
						self._display_lines = max(1, min(3, int(_val)))
					elif _key == "__romanization_mode__":
						_rom = str(_val or "above").lower()
						if _rom in ("off", "above", "only"):
							self._romanization_mode = _rom
					elif _key == "__show_adder_nextup__":
						self._show_adder_nextup = (
							bool(_val) if isinstance(_val, bool)
							else str(_val).strip().lower() in ("1", "true", "yes", "on")
						)
					elif _key == "__voice_mix__":
						self._saved_voice_mix = max(0.0, min(1.0, float(_val)))
				except Exception:
					pass
			self._preprocess_offsets = {str(k): float(v) for k, v in _data.items()}
		except Exception:
			pass

	def _queue_added_path(self) -> str:
		return os.path.join(self._project_root(), "queue_added.json")

	def _load_queue_added_order(self):
		"""Load persisted track queue-addition order into memory."""
		self._queue_added_seq = {}
		self._queue_added_counter = 0
		try:
			path = self._queue_added_path()
			if not os.path.exists(path):
				return
			with open(path, "r", encoding="utf-8") as f:
				data = json.load(f)
			if not isinstance(data, dict):
				return
			for k, v in data.items():
				try:
					iv = int(v)
				except (TypeError, ValueError):
					continue
				if iv > 0:
					self._queue_added_seq[str(k)] = iv
					if iv > self._queue_added_counter:
						self._queue_added_counter = iv
		except Exception:
			pass

	def _save_queue_added_order(self):
		"""Atomically persist queue-addition order for tracks still in playlists."""
		try:
			seq_map = getattr(self, "_queue_added_seq", None)
			if not isinstance(seq_map, dict):
				return
			active = {
				self._track_key(track)
				for track in (getattr(self, "all_tracks", None) or [])
			}
			trimmed = {}
			for key, value in seq_map.items():
				if key not in active:
					continue
				try:
					trimmed[str(key)] = int(value)
				except (TypeError, ValueError):
					continue
			self._queue_added_seq = trimmed
			path = self._queue_added_path()
			tmp = path + ".tmp"
			with open(tmp, "w", encoding="utf-8") as f:
				json.dump(trimmed, f, indent=2, ensure_ascii=False)
			os.replace(tmp, path)
		except Exception:
			pass

	def _mark_queue_additions(self, tracks):
		"""Assign queue-addition order to newly queued tracks.

		Previously seen tracks keep their persisted sequence; new tracks get
		monotonic sequence numbers in playlist order (later = newer).
		"""
		seq_map = getattr(self, "_queue_added_seq", None)
		if not isinstance(seq_map, dict):
			seq_map = {}
			self._queue_added_seq = seq_map
		try:
			counter = int(getattr(self, "_queue_added_counter", 0) or 0)
		except Exception:
			counter = 0
		for track in tracks or []:
			if track is None:
				continue
			try:
				key = self._track_key(track)
			except Exception:
				continue
			seq = seq_map.get(key)
			if seq is None:
				counter += 1
				seq = counter
				seq_map[key] = seq
			try:
				track.queue_added_seq = int(seq)
			except Exception:
				pass
		self._queue_added_counter = counter

	def _play_counts_path(self) -> str:
		return os.path.join(self._project_root(), "play_counts.json")

	def _load_play_counts(self):
		"""Load play counts from JSON file into self.play_counts."""
		path = self._play_counts_path()
		if not os.path.exists(path):
			return
		with open(path, "r", encoding="utf-8") as f:
			data = json.load(f)
		if not isinstance(data, dict):
			return

		for k, v in data.items():
			try:
				self.play_counts[str(k)] = int(v)
			except (TypeError, ValueError):
				self.play_counts[str(k)] = 0

	def reset_play_counts(self) -> int:
		"""Clear all play counts in memory and on disk. Returns how many
		track entries were cleared."""
		cleared = len(self.play_counts)
		self.play_counts.clear()
		self._save_play_counts()
		print(f"[play-counts] reset ({cleared} entries cleared)")
		return cleared

	def _save_play_counts(self):
		"""Atomically save play_counts to JSON on disk."""
		path = self._play_counts_path()
		tmp = path + ".tmp"
		with open(tmp, "w", encoding="utf-8") as f:
			json.dump(self.play_counts, f, indent=2, ensure_ascii=False)
		os.replace(tmp, path)

	def get_demucs_mix_controller(self):
		"""Return a shared StemMixController instance for live voice-mix UI."""
		if self._demucs_mix_controller is not None:
			return self._demucs_mix_controller

		from vr.rt_audio_harness_demucs import StemMixController

		_mix = self._saved_voice_mix if getattr(self, "_saved_voice_mix", None) is not None else 0.2
		self._demucs_mix_controller = StemMixController(vocal_mix=_mix, mode="add-vocals")
		return self._demucs_mix_controller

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

	def get_preprocess_height(self):
		return self._preprocess.height if self._preprocess else 720

	def get_preprocess_cache_mb(self):
		return self._preprocess.cache_mb if self._preprocess else 2048

	def get_preprocess_sep_parallel(self):
		if self._preprocess:
			return bool(getattr(self._preprocess, "sep_parallel", True))
		return True

	def set_preprocess_sep_parallel(self, parallel):
		if self._preprocess:
			self._preprocess.set_sep_parallel(parallel)

	def get_preprocess_sep_batch(self):
		if self._preprocess:
			return int(getattr(self._preprocess, "sep_batch", 1))
		return 1

	def set_preprocess_sep_batch(self, batch):
		if self._preprocess:
			self._preprocess.set_sep_batch(batch)

	def get_preprocess_llm_asr_correct(self):
		if self._preprocess:
			return bool(getattr(self._preprocess, "llm_asr_correct", True))
		return bool(_llm_asr_correction_enabled())

	def set_preprocess_llm_asr_correct(self, enabled):
		if self._preprocess:
			self._preprocess.set_llm_asr_correct(bool(enabled))

	def get_spotify_capture_enabled(self):
		if self._spotify_capture is not None:
			try:
				return bool(self._spotify_capture.get_enabled())
			except Exception:
				pass
		return False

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
		val = self._spotify_capture.set_enabled(bool(enabled))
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

	def set_preprocess_height(self, height):
		if self._preprocess:
			self._preprocess.set_height(height)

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

	def set_preprocess_cache_mb(self, mb):
		if self._preprocess:
			protected = set()
			if getattr(self, "_mpv_last_vid", None):
				protected.add(self._mpv_last_vid)
			self._preprocess.set_cache_mb(mb, protected=protected)
		if getattr(self, "_spotify_capture", None) is not None:
			try:
				self._spotify_capture.enforce_limit()
			except Exception:
				pass

	def preprocess_progress(self):
		"""(video_id, stage, fraction) of the active preprocess item, or None."""
		if getattr(self, "_preprocess", None) is None:
			return None
		try:
			return self._preprocess.progress_snapshot()
		except Exception:
			return None

	def get_lyrics_source(self):
		return getattr(self, "_lyrics_source", "auto")

	def get_system_volume(self):
		try:
			from backend.services import app_audio

			return app_audio.get_system_volume()
		except Exception:
			return None

	def set_system_volume(self, value):
		try:
			from backend.services import app_audio

			return app_audio.set_system_volume(value)
		except Exception:
			return None

	def _banner_track_text(self, track):
		if track is None:
			return ""
		try:
			title, artist = self.display_title_artist(track)
		except Exception:
			title = getattr(track, "title", "") or ""
			artist = getattr(track, "artist", "") or ""
		parts = []
		for part in (title, artist):
			part = str(part or "").strip()
			if part:
				parts.append(part)
		return " — ".join(parts) if parts else "(unknown)"

	def _banner_texts(self, track=None):
		"""(playing_text, next_text) for the processed-video top banner."""
		playing_track = track if track is not None else getattr(self, "_current_track", None)
		playing = self._banner_track_text(playing_track)
		next_track = None
		try:
			lock = getattr(self, "_playlist_lock", None)
			if lock is not None:
				with lock:
					q = getattr(self, "_queue", None) or []
					next_track = q[0] if q else None
			else:
				q = getattr(self, "_queue", None) or []
				next_track = q[0] if q else None
		except Exception:
			next_track = None
		next_text = (
			self._banner_track_text(next_track)
			if next_track is not None else "(none)"
		)
		return playing, next_text

	def _mpv_banner_key_for(self, track=None):
		playing, next_text = self._banner_texts(track)
		return (
			getattr(self, "_mpv_last_vid", None) or "",
			getattr(self, "_mpv_last_spid", None) or "",
			playing,
			next_text,
		)

	def _resolve_play_subs(self, vid, track=None):
		if getattr(self, "_preprocess", None) is None or not vid:
			return None
		playing, next_text = self._banner_texts(track)
		try:
			return self._preprocess.render_play_subs(
				vid, getattr(self, "_lyrics_source", "auto"),
				int(getattr(self, "_display_lines", 1) or 1),
				getattr(self, "_romanization_mode", "above"),
				float(getattr(self, "_subtitle_scale", 1.0) or 1.0),
				banner_playing=playing,
				banner_next=next_text,
				duration=getattr(track, "duration", None) if track is not None else None,
			)
		except Exception:
			try:
				return self._preprocess.pick_subs(
					vid, getattr(self, "_lyrics_source", "auto")
				)
			except Exception:
				return None

	def _resolve_spotify_subs(self, sp_id, track=None):
		if getattr(self, "_spotify_capture", None) is None or not sp_id:
			return None
		playing, next_text = self._banner_texts(track)
		try:
			return self._spotify_capture.render_play_subs(
				sp_id,
				source=getattr(self, "_lyrics_source", "auto"),
				display_lines=int(getattr(self, "_display_lines", 1) or 1),
				romanize=getattr(self, "_romanization_mode", "above"),
				scale=float(getattr(self, "_subtitle_scale", 1.0) or 1.0),
				banner_playing=playing,
				banner_next=next_text,
				duration=getattr(track, "duration", None) if track is not None else None,
			)
		except Exception:
			return None

	def _refresh_current_subs(self):
		p = getattr(self, "_mpv_player", None)
		if p is None:
			return
		try:
			current_track = getattr(self, "_current_track", None)
			vid = getattr(self, "_mpv_last_vid", None)
			if vid:
				p.set_subtitle(self._resolve_play_subs(vid, current_track))
				self._mpv_banner_key = self._mpv_banner_key_for(current_track)
				return
			spid = getattr(self, "_mpv_last_spid", None)
			if spid:
				p.set_subtitle(self._resolve_spotify_subs(spid, current_track))
				self._mpv_banner_key = self._mpv_banner_key_for(current_track)
		except Exception:
			pass

	def _refresh_mpv_banner_if_changed(self):
		"""Regenerate the current mpv subtitle file when the queue's next-up
		text changes (e.g. drag/shuffle during processed playback)."""
		p = getattr(self, "_mpv_player", None)
		if p is None or not getattr(p, "video_path", None):
			return
		vid = getattr(self, "_mpv_last_vid", None)
		spid = getattr(self, "_mpv_last_spid", None)
		if not vid and not spid:
			return
		current_track = getattr(self, "_current_track", None)
		try:
			key = self._mpv_banner_key_for(current_track)
			if key == getattr(self, "_mpv_banner_key", None):
				return
			if vid:
				p.set_subtitle(self._resolve_play_subs(vid, current_track))
			else:
				p.set_subtitle(self._resolve_spotify_subs(spid, current_track))
			self._mpv_banner_key = key
		except Exception:
			pass

	def get_display_lines(self):
		return int(getattr(self, "_display_lines", 1) or 1)

	def get_romanization_mode(self):
		return getattr(self, "_romanization_mode", "above")

	def set_romanization_mode(self, mode):
		mode = (mode or "above").lower()
		if mode not in ("off", "above", "only"):
			mode = "above"
		self._romanization_mode = mode
		self._save_offsets()
		self._refresh_current_subs()

	def set_display_lines(self, n):
		try:
			n = max(1, min(3, int(n)))
		except Exception:
			return
		self._display_lines = n
		self._save_offsets()
		self._refresh_current_subs()

	def set_lyrics_source(self, src):
		src = (src or "auto").lower()
		if src not in ("auto", "lrc", "cc", "asr"):
			src = "auto"
		self._lyrics_source = src
		self._save_offsets()
		self._refresh_current_subs()

	def _current_subs_key(self):
		vid = getattr(self, "_mpv_last_vid", None)
		if vid:
			return vid
		spid = getattr(self, "_mpv_last_spid", None)
		if spid:
			return f"spotify:{spid}"
		return None

	def get_offset(self, vid=None):
		vid = vid or self._current_subs_key()
		if not vid:
			return 0.0
		try:
			return float(self._preprocess_offsets.get(vid, 0.0))
		except Exception:
			return 0.0

	def current_offset(self):
		return self.get_offset()

	def adjust_offset(self, delta):
		key = self._current_subs_key()
		if not key:
			return 0.0
		v = round(max(-60.0, min(60.0, self.get_offset(key) + float(delta))), 2)
		self._preprocess_offsets[key] = v
		self._save_offsets()
		if getattr(self, "_mpv_player", None) is not None:
			try:
				self._mpv_player.set_sub_delay(v)
			except Exception:
				pass
		return v

	def _save_offsets(self):
		try:
			path = os.path.join(self._project_root(), "preprocess_offsets.json")
			tmp = path + ".tmp"
			data = {
				str(k): v for k, v in self._preprocess_offsets.items()
				if not str(k).startswith("__")
			}
			data["__subtitle_scale__"] = round(float(getattr(self, "_subtitle_scale", 1.0)), 2)
			data["__lyrics_source__"] = str(getattr(self, "_lyrics_source", "auto"))
			data["__display_lines__"] = int(getattr(self, "_display_lines", 1) or 1)
			data["__romanization_mode__"] = str(getattr(self, "_romanization_mode", "above"))
			data["__show_adder_nextup__"] = bool(getattr(self, "_show_adder_nextup", False))
			_mix_ctrl = getattr(self, "_demucs_mix_controller", None)
			_vm = getattr(self, "_vr_last_mix", None)
			if _vm is None and _mix_ctrl is not None:
				try:
					_vm = float(_mix_ctrl.get_vocal_mix())
				except Exception:
					_vm = None
			if _vm is not None:
				data["__voice_mix__"] = round(max(0.0, min(1.0, float(_vm))), 3)
			with open(tmp, "w", encoding="utf-8") as f:
				json.dump(data, f, ensure_ascii=False, indent=1)
			os.replace(tmp, path)
		except Exception:
			pass

	def _ui_env_values(self):
		pre = getattr(self, "_preprocess", None)
		sp = getattr(self, "_spotify_capture", None)
		values = {
			"SYTKTV_COHERE_MODEL": self.get_cohere_model(),
			"SYTKTV_SEP_PRESET": self.get_separator_preset(),
			"SYTKTV_LLM_CORRECT_MODEL": self.get_llm_correct_model(),
			"SYTKTV_VR_OUTPUT_DEVICE": str(
				getattr(self, "_vr_output_device_pref", "") or ""
			).strip(),
			"SPOTIPY_CLIENT_ID": self.get_spotify_client_id(),
			"SPOTIPY_CLIENT_SECRET": self.get_spotify_client_secret(),
			"SYTKTV_GEMINI_API_KEY": self.get_gemini_api_key(),
			"YOUTUBE_PLAYLIST_URL": self.get_youtube_playlist_url(),
			"SPOTIFY_PLAYLIST_URL": self.get_spotify_playlist_url(),
		}
		if pre is not None:
			values["SYTKTV_PREPROCESS_HEIGHT"] = str(
				int(getattr(pre, "height", 720) or 720)
			)
			values["SYTKTV_PREPROCESS_CACHE_MB"] = str(
				int(getattr(pre, "cache_mb", 2048) or 2048)
			)
			values["SYTKTV_SEP_PARALLEL"] = "1" if bool(
				getattr(pre, "sep_parallel", True)
			) else "0"
			values["SYTKTV_SEP_BATCH"] = str(
				int(getattr(pre, "sep_batch", 1) or 1)
			)
			values["SYTKTV_LLM_ASR_CORRECT"] = "1" if bool(
				getattr(pre, "llm_asr_correct", True)
			) else "0"
		if sp is not None:
			try:
				enabled = bool(sp.get_enabled())
			except Exception:
				enabled = False
			values["SYTKTV_SPOTIFY_CAPTURE"] = "1" if enabled else "0"
		return values

	def save_ui_config(self):
		"""Persist UI settings and .env-backed runtime options on quit."""
		try:
			self._save_offsets()
		except Exception:
			pass
		try:
			from backend.services.env_config import update_env_file

			env_path = os.getenv("SYTKTV_ENV_PATH", "").strip() or os.path.join(
				self._project_root(), ".env"
			)
			update_env_file(env_path, self._ui_env_values())
		except Exception as e:
			print(f"[config] failed to save .env settings: {e}")

	def get_spotify_client_id(self):
		return str(getattr(self, "_spotify_client_id", "") or "")

	def set_spotify_client_id(self, value):
		self._spotify_client_id = str(value or "").strip()
		return self._spotify_client_id

	def get_spotify_client_secret(self):
		return str(getattr(self, "_spotify_client_secret", "") or "")

	def set_spotify_client_secret(self, value):
		self._spotify_client_secret = str(value or "").strip()
		return self._spotify_client_secret

	def get_gemini_api_key(self):
		return str(
			getattr(self, "_gemini_api_key_value", os.getenv("SYTKTV_GEMINI_API_KEY", ""))
			or ""
		)

	def set_gemini_api_key(self, value):
		self._gemini_api_key_value = str(value or "").strip()
		try:
			os.environ["SYTKTV_GEMINI_API_KEY"] = self._gemini_api_key_value
		except Exception:
			pass
		return self._gemini_api_key_value

	def get_youtube_playlist_url(self):
		return str(getattr(self, "_youtube_url", "") or "")

	def set_youtube_playlist_url(self, url):
		self._youtube_url = str(url or "").strip()
		return self._youtube_url

	def get_spotify_playlist_url(self):
		return str(getattr(self, "_spotify_url", "") or "")

	def set_spotify_playlist_url(self, url):
		self._spotify_url = str(url or "").strip()
		return self._spotify_url

	def get_cohere_model(self):
		raw = getattr(self, "_cohere_asr_model", None)
		if raw is None:
			raw = os.getenv("SYTKTV_COHERE_MODEL", "")
		return normalize_cohere_model(raw)

	def set_cohere_model(self, model):
		mid = normalize_cohere_model(model)
		self._cohere_asr_model = mid
		try:
			os.environ["SYTKTV_COHERE_MODEL"] = mid
		except Exception:
			pass
		return mid

	def get_separator_preset(self):
		raw = getattr(self, "_separator_preset", None)
		if raw is None:
			raw = os.getenv("SYTKTV_SEP_PRESET", "")
		return normalize_separator_preset(raw)

	def set_separator_preset(self, preset):
		key = normalize_separator_preset(preset)
		self._separator_preset = key
		try:
			os.environ["SYTKTV_SEP_PRESET"] = key
		except Exception:
			pass
		return key

	def get_llm_correct_model(self):
		return str(
			getattr(self, "_llm_correct_model", "") or ""
		).strip() or DEFAULT_LLM_CORRECT_MODEL

	def set_llm_correct_model(self, model):
		model = str(model or "").strip() or DEFAULT_LLM_CORRECT_MODEL
		self._llm_correct_model = model
		try:
			os.environ["SYTKTV_LLM_CORRECT_MODEL"] = model
		except Exception:
			pass
		return model

	def get_subtitle_scale(self):
		return float(getattr(self, "_subtitle_scale", 1.0) or 1.0)

	def adjust_subtitle_scale(self, delta):
		v = round(max(0.5, min(2.5, self.get_subtitle_scale() + float(delta))), 2)
		self._subtitle_scale = v
		self._save_offsets()
		self._refresh_current_subs()
		return v

	def _stem_output_device(self):
		"""Sounddevice output index for stems (VR-resolved speakers), or None."""
		try:
			idx = int(self.resolve_vr_output_index())
			import sounddevice as sd

			devs = sd.query_devices()
			if 0 <= idx < len(devs) and devs[idx].get("max_output_channels", 0) > 0:
				return idx
		except Exception:
			pass
		return None

	def _stop_mpv_player(self):
		self._mpv_generation = getattr(self, "_mpv_generation", 0) + 1
		p = getattr(self, "_mpv_player", None)
		self._mpv_player = None
		self._mpv_banner_key = None
		if p is not None:
			try:
				p.stop()
			except Exception:
				pass

	def shutdown(self):
		"""Stop mpv playback and the preprocess worker/POT server (app exit)."""
		try:
			self._stop_mpv_player()
		except Exception:
			pass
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

	def _try_play_preprocessed(self, track, vid) -> bool:
		"""Attempt mpv+stems playback for a preprocessed YouTube track.

		Returns True on success (caller skips the browser path). Any
		failure cleans up and returns False so playback falls back to
		the browser.
		"""
		try:
			from backend.services.mpv_sync_player import SyncPlayer, find_mpv

			if not find_mpv():
				print("[preprocess] mpv not found; using browser playback")
				return False
			paths = self._preprocess.entry_paths(vid)
			self._stop_mpv_player()
			gen = self._mpv_generation

			def _eof(gen=gen):
				if gen == self._mpv_generation and self._mpv_player is not None:
					self._on_track_end()

			subs = self._resolve_play_subs(vid, track)
			# Loudness-match: scale this track's peak to the cache mean peak.
			gain_scale = 1.0
			_ref_peak = None
			try:
				mean_peak = self._preprocess.mean_peak()
				track_peak = self._preprocess.track_peak(vid)
				_ref_peak = track_peak
				if mean_peak and track_peak:
					gain_scale = max(0.25, min(4.0, mean_peak / track_peak))
					print(
						f"[preprocess] loudness scale x{gain_scale:.2f} "
						f"(peak {track_peak:.3f} vs mean {mean_peak:.3f})"
					)
			except Exception:
				pass
			_disp_title, _disp_artist = self.display_title_artist(track)
			_mpv_title = " — ".join(
				p for p in ("SYTKTV", _disp_title, _disp_artist) if p
			)
			player = SyncPlayer(
				controller=self.get_demucs_mix_controller(),
				video_path=paths["video"],
				vocals_path=paths["vocals"],
				inst_path=paths["instrumental"],
				subtitle_path=subs,
				output_device=self._stem_output_device(),
				on_eof=_eof,
				title=_mpv_title,
				gain_scale=gain_scale,
				ref_peak=_ref_peak,
			)
			# Close the tab of any browser-based previous track before mpv
			# takes over (matches the cached-Spotify path).
			if (
				(self._youtube_playing or self._spotify_playing)
				and getattr(self, "_via_browser", False)
				and self._current_track_title
			):
				try:
					self._close_browser_tab(self._current_track_title)
				except Exception:
					pass
				self._youtube_playing = False
				self._spotify_playing = False
				self._via_browser = False
			player.start()
			self._mpv_player = player
			self._mpv_last_vid = vid
			self._mpv_last_spid = None
			self._current_track_title = track.title
			self._current_track = track
			self._mpv_banner_key = self._mpv_banner_key_for(track)
			self.current_platform = "youtube"
			self._youtube_playing = True
			self._via_browser = False  # mpv owns playback; no tab to close
			# Advancement is EOF-driven (SyncPlayer end-file/position ->
			# _eof -> _on_track_end); no wall-clock watchdog for mpv —
			# it cannot be paused/seek-synced reliably and only caused
			# advances during mpv-UI pauses.
			try:
				player.set_sub_delay(self.get_offset(vid))
			except Exception:
				pass
			player.play()
			print(f"   → Preprocessed playback (mpv+stems): {track.url}")
			return True
		except Exception as e:
			print(f"[preprocess] mpv playback failed ({e}); falling back to browser")
			self._stop_mpv_player()
			self._mpv_last_vid = None
			return False

	def _try_play_cached_spotify(self, track, sp_id: str) -> bool:
		"""Play cached Spotify stems via mpv when a display video/lyrics are
		available (black video + ASS subtitles, matching preprocessed
		YouTube), or audio-only if the video is missing. Voice Mix remains
		live. Returns True on success; failures fall back to live Spotify."""
		try:
			from backend.services.mpv_sync_player import SyncPlayer

			if self._spotify_capture is None:
				return False
			paths = self._spotify_capture.cache_entry_paths(sp_id)
			for key in ("vocals", "instrumental"):
				if not (os.path.exists(paths[key]) and os.path.getsize(paths[key]) > 0):
					return False
			video_path = None
			try:
				if os.path.exists(paths["video"]) and os.path.getsize(paths["video"]) > 0:
					video_path = paths["video"]
			except Exception:
				video_path = None
			subs = self._resolve_spotify_subs(sp_id, track) if video_path else None
			# Stop any previous source (browser tab / desktop Spotify / old
			# stem player) so it doesn't overlap the cached playback.
			if (
				(self._youtube_playing or self._spotify_playing)
				and getattr(self, "_via_browser", False)
				and self._current_track_title
			):
				try:
					self._close_browser_tab(self._current_track_title)
				except Exception:
					pass
			self._stop_mpv_player()
			gen = self._mpv_generation

			def _eof(gen=gen):
				if gen == self._mpv_generation and self._mpv_player is not None:
					self._on_track_end()

			_disp_title, _disp_artist = self.display_title_artist(track)
			_mpv_title = " — ".join(
				p for p in ("SYTKTV", _disp_title, _disp_artist) if p
			)
			player = SyncPlayer(
				controller=self.get_demucs_mix_controller(),
				video_path=video_path,
				vocals_path=paths["vocals"],
				inst_path=paths["instrumental"],
				subtitle_path=subs,
				output_device=self._stem_output_device(),
				on_eof=_eof,
				title=_mpv_title,
				gain_scale=1.0,
				ref_peak=None,
			)
			player.start()
			self._mpv_player = player
			self._mpv_last_vid = None  # not a YouTube preprocess entry
			self._mpv_last_spid = sp_id
			self._current_track_title = track.title
			self._current_track = track
			self._mpv_banner_key = self._mpv_banner_key_for(track)
			self.current_platform = "spotify"
			self._youtube_playing = False
			self._spotify_playing = False
			self._via_browser = False
			try:
				player.set_sub_delay(self.get_offset(f"spotify:{sp_id}"))
			except Exception:
				pass
			player.play()
			lyr_txt = "lyrics" if subs else "no lyrics"
			mpv_txt = "mpv+stems" if video_path else "stems audio-only"
			print(f"   → Cached Spotify playback ({mpv_txt}, {lyr_txt}): {track.title}")
			return True
		except Exception as e:
			print(f"[spotify-cache] cached playback unavailable ({e}); falling back to live Spotify")
			self._stop_mpv_player()
			self._mpv_last_vid = None
			self._mpv_last_spid = None
			return False

	def prewarm_demucs_model(self):
		"""Load the live karaoke separator (+ one warmup inference) in a
		background thread so the first VR activation is fast. Called once
		at startup. (Live path now uses the karaoke bs model instead of
		Demucs; method name kept for callers.)"""
		if self._demucs_sep_prewarm_started:
			return
		self._demucs_sep_prewarm_started = True

		def _prewarm():
			try:
				from backend.services.karaoke_sep import KaraokeStreamSeparator

				separator = KaraokeStreamSeparator(
					model_name="bs", samplerate=48000, window_sec=1.0, hop_sec=0.25
				)
				# Warmup: feed one full window so CUDA kernels are compiled,
				# then reset streaming state for clean live use.
				import numpy as _np

				for _ in range(4):
					separator.separate(_np.zeros((12000, 2), dtype=_np.float32))
				reset_stream = getattr(separator, "reset_stream", None)
				if callable(reset_stream):
					reset_stream()
				self._prewarmed_separator = separator
				print("[karaoke-live] separator prewarmed and ready")
			except Exception as exc:
				print(f"[karaoke-live] prewarm failed (will load lazily on VR activation): {exc}")

		threading.Thread(target=_prewarm, daemon=True, name="karaoke-prewarm").start()

	def _route_apps_to_cable(self):
		"""Point Spotify/browsers at the VB-CABLE input so their audio enters
		the Demucs pipeline. Captures the pre-route default device once for
		later restore. No-op when already routed."""
		if self._vr_apps_routed:
			return
		svv = app_audio.find_soundvolumeview()
		if not svv:
			print("[app-audio] SoundVolumeView.exe not found (set SYTKTV_SVV_PATH or place it in tools/); routing skipped, route audio manually")
			return
		cable = app_audio.find_cable_input_name(svv)
		cable_friendly = app_audio.find_cable_input_friendly_id(svv) or cable
		if not cable:
			print("[app-audio] no CABLE Input output device found; routing skipped")
			return
		if self._vr_restore_device is None:
			self._vr_restore_device = app_audio.current_default_output_name(svv)
			self._vr_restore_device_id = app_audio.current_default_output_id(svv)
			self._vr_restore_device_friendly = app_audio.find_default_output_friendly_id(svv)
		if self._vr_restore_output_index is None:
			# Pin playback to the pre-route default endpoint, resolved by its
			# endpoint GUID (unambiguous) -> friendly name -> WASAPI index.
			# (System default may differ from PortAudio's MME default, and
			# several endpoints share the friendly name 'Altavoces'.)
			pinned = None
			try:
				import sounddevice as sd

				# Capture per-app restore devices using SoundVolumeView
				# Command-Line Friendly IDs (what /SetAppDefault actually
				# accepts). Prefer the row on the pre-route default endpoint,
				# else first non-cable row.
				rows = app_audio.svv_all_rows(svv)
				render = app_audio.svv_render_devices(svv)
				endpoint_friendly = {}
				cable_guid = None
				for r in render:
					item = (r.get("Item ID") or "").lower()
					fid = (r.get("Command-Line Friendly ID") or "").strip()
					if item and fid:
						endpoint_friendly[item] = fid
					if "cable" in (r.get("Name") or "").lower():
						cable_guid = item
				for proc, app_name in (("Spotify.exe", "Spotify"), ("chrome.exe", "Google Chrome"),
				                       ("msedge.exe", "Microsoft Edge"), ("firefox.exe", "Firefox")):
					cands = []
					for r in rows:
						if r.get("Type") == "Application" and r.get("Name") == app_name:
							guid = (r.get("Item ID") or "").split("|")[0].lower()
							if guid and guid != cable_guid:
								cands.append(guid)
					chosen = next((g for g in cands if g == (self._vr_restore_device_id or "").lower()), cands[0] if cands else None)
					if chosen:
						self._vr_restore_app_friendly[proc] = (
							endpoint_friendly.get(chosen)
							or self._vr_restore_device_friendly
							or self._vr_restore_device
							or "DefaultRenderDevice"
						)
				friendly = app_audio.endpoint_friendly_name(self._vr_restore_device_id)
				if friendly:
					hostnames = [h["name"] for h in sd.query_hostapis()]
					pinned = app_audio.match_wasapi_output_index(friendly, sd.query_devices(), hostnames)
				if pinned is None:
					from vr.rt_audio_harness_demucs import get_system_default_output_index

					pinned = int(get_system_default_output_index())
			except Exception:
				pinned = None
			if pinned is not None:
				self._vr_restore_output_index = pinned
		for proc in ("Spotify.exe", "chrome.exe", "msedge.exe", "firefox.exe"):
			app_audio.set_app_default_output(proc, cable_friendly, svv)
		self._vr_apps_routed = True
		# Spotify/browser existing sessions may keep their current endpoint
		# for per-app changes alone; switching the system default forces them
		# to reopen (VR mode routes all system audio through the cable).
		if app_audio.set_default_device(cable_friendly, svv):
			self._vr_global_routed = True

	def _restore_app_routing(self):
		if not self._vr_apps_routed and not self._vr_global_routed:
			return
		target = self._vr_restore_device_friendly or self._vr_restore_device
		svv = app_audio.find_soundvolumeview()
		if target:
			for proc in ("Spotify.exe", "chrome.exe", "msedge.exe", "firefox.exe"):
				friendly = (
					self._vr_restore_app_friendly.get(proc)
					or self._vr_restore_device_friendly
					or target
				)
				app_audio.set_app_default_output(proc, friendly, svv)
			if self._vr_global_routed:
				app_audio.set_default_device(
					self._vr_restore_device_id or self._vr_restore_device_friendly or target,
					svv,
				)
		self._vr_apps_routed = False
		self._vr_global_routed = False

	def list_vr_output_devices(self):
		"""WASAPI output devices [(index, name)], cached for 5s."""
		now = time.monotonic()
		cache = self._vr_devices_cache
		if cache is not None and now - cache[0] < 5.0:
			return cache[1]
		devices = app_audio.list_wasapi_outputs()
		self._vr_devices_cache = (now, devices)
		return devices

	def resolve_vr_output_index(self) -> int:
		"""Playback device for the Demucs harness: GUI override, else env
		name pref, else pre-route captured device, else WASAPI default."""
		if self._vr_output_override is not None:
			return int(self._vr_output_override)
		if self._vr_output_device_pref:
			try:
				import sounddevice as sd

				hostnames = [h["name"] for h in sd.query_hostapis()]
				idx = app_audio.match_wasapi_output_index(self._vr_output_device_pref, sd.query_devices(), hostnames)
				if idx is not None:
					return idx
			except Exception:
				pass
		if self._vr_restore_output_index is not None:
			return int(self._vr_restore_output_index)
		from vr.rt_audio_harness_demucs import get_system_default_output_index

		return int(get_system_default_output_index())

	def _restart_demucs_if_running(self):
		if self._demucs_live_thread and self._demucs_live_thread.is_alive():
			self.stop_demucs_live_processing()
			self.start_demucs_live_processing()

	def set_vr_output_override(self, idx):
		"""Pin harness playback to a sounddevice index (None = auto)."""
		self._vr_output_override = int(idx) if idx is not None else None
		self._restart_demucs_if_running()

	def set_vr_output_by_name(self, name: str):
		"""Pin harness playback to the first WASAPI output whose name
		contains `name` (case-insensitive). Returns (index, full_name)."""
		needle = (name or "").strip().lower()
		if not needle:
			return None
		for idx, dev_name in self.list_vr_output_devices():
			if needle in dev_name.lower():
				self.set_vr_output_override(idx)
				self._vr_output_device_pref = dev_name
				return idx, dev_name
		return None

	def set_vr_output_selection(self, name: str):
		"""Select 'Default' or a named VR output and remember it for .env."""
		label = str(name or "").strip()
		if not label or label.lower() == "default":
			self._vr_output_device_pref = None
			self._vr_output_override = None
			self._restart_demucs_if_running()
			return None
		res = self.set_vr_output_by_name(label)
		if res:
			self._vr_output_device_pref = res[1]
		return res

	def _vr_playback_needs_live(self):
		"""True only for unprocessed external playback (browser YouTube/
		Spotify or live desktop Spotify). Cached mpv+stems playback is
		already separated and uses the Voice Mix directly."""
		if getattr(self, "_mpv_player", None) is not None:
			return False
		return bool(
			getattr(self, "_youtube_playing", False)
			or getattr(self, "_spotify_playing", False)
		)

	def _sync_vr_runtime(self):
		"""Start/stop live VR routing+stream+gating based on VR toggle and
		current playback type."""
		want_live = bool(getattr(self, "_vr_on", False)) and self._vr_playback_needs_live()
		if want_live:
			if getattr(self, "_vr_live_active", False):
				return
			self._vr_live_active = True
			# Hand off: hold background prefetch so the VR harness owns
			# CABLE Output/speakers. Keep foreground Spotify capture running
			# when desktop Spotify is playing; just silence its monitor while
			# the VR live output is active.
			if self._spotify_capture is not None:
				try:
					self._spotify_capture.suspend_background("VR ON")
				except Exception:
					pass
			spotify_desktop = bool(
				getattr(self, "_spotify_playing", False)
				and not getattr(self, "_via_browser", False)
			)
			if not spotify_desktop:
				self._stop_spotify_capture("VR ON", process=False, discard=True)
			elif self._spotify_capture is not None:
				try:
					self._spotify_capture.set_active_monitor(False)
				except Exception:
					pass
			self._route_apps_to_cable()
			self.start_demucs_live_processing()
			return
		if getattr(self, "_vr_live_active", False):
			self._vr_live_active = False
			self.stop_demucs_live_processing()
			self._restore_app_routing()
			if self._spotify_capture is not None:
				try:
					self._spotify_capture.resume_active_after_vr(monitor=True)
				except Exception:
					pass
				try:
					self._spotify_capture.resume_background("VR ON")
				except Exception:
					pass

	def activate_demucs_vr(self):
		"""VR ON: enable VR. For unprocessed browser/desktop playback, route
		apps to CABLE and start live karaoke separation; for processed mpv+
		stems playback only restore the saved Voice Mix."""
		self._vr_on = True
		controller = self.get_demucs_mix_controller()
		if self._vr_last_mix is not None:
			controller.set_vocal_mix(self._vr_last_mix)
		self._sync_vr_runtime()
		mode = "live" if self._vr_live_active else "processed-only"
		print(
			f"[demucs-vr] ON ({mode}, vocal mix "
			f"{controller.get_vocal_mix():.2f})"
		)

	def deactivate_demucs_vr(self):
		"""VR OFF: save mix, set passthrough 1.0, stop live VR streaming and
		restore routing/background prefetch."""
		controller = self._demucs_mix_controller
		if controller is None:
			print("[demucs-vr] OFF (was not active)")
			self._vr_on = False
			self._sync_vr_runtime()
			return
		self._vr_last_mix = controller.get_vocal_mix()
		controller.set_vocal_mix(1.0)
		print("[demucs-vr] OFF (passthrough)")
		self._vr_on = False
		self._sync_vr_runtime()

	def _build_demucs_live_harness(self):
		"""Create a configured LiveLoopbackHarness connected to shared mix controller."""
		if sys.platform != "win32":
			raise RuntimeError("Live Demucs harness currently targets Windows WASAPI.")

		from vr import rt_audio_harness_demucs as demucs_live

		if "Windows WASAPI" not in [api["name"] for api in demucs_live.sd.query_hostapis()]:
			raise RuntimeError("Windows WASAPI host API was not found.")

		# Playback device: GUI override > env pref > pre-route captured
		# device > WASAPI system default. Never blindly use the current
		# system default: VR routing may have switched it to CABLE Input.
		output_index = self.resolve_vr_output_index()
		preferred_input_host = demucs_live.hostapi_name_for_device(output_index)
		input_index = demucs_live.find_vb_cable_input(preferred_host_name=preferred_input_host)
		if input_index is None:
			input_index = demucs_live.find_wasapi_loopback_input(output_index)
		if input_index is None:
			raise RuntimeError("No VB-CABLE input or WASAPI loopback input found.")

		devices = demucs_live.sd.query_devices()
		print(
			f"[demucs-live] input [{input_index}]: {devices[input_index]['name']} "
			f"({demucs_live.hostapi_name_for_device(input_index)})"
		)
		print(
			f"[demucs-live] output [{output_index}]: {devices[output_index]['name']} "
			f"({demucs_live.hostapi_name_for_device(output_index)})"
		)

		# Latency tuning: streaming mode, 1s windows, 0.25s hops, center-emit
		# (same protocol as before, now with the karaoke bs model instead of
		# Demucs). Every sample keeps full 1s context; output delay is ~0.375s
		# lookahead + inference. Queues are sized in hops (4 hops = 1s max
		# capture depth).
		segment_sec = 1.0
		hop_sec = 0.25
		separator = self._prewarmed_separator
		self._prewarmed_separator = None
		if separator is None:
			from backend.services.karaoke_sep import KaraokeStreamSeparator

			separator = KaraokeStreamSeparator(
				model_name="bs", samplerate=48000, window_sec=segment_sec, hop_sec=hop_sec
			)

		return demucs_live.LiveLoopbackHarness(
			samplerate=48000,
			channels=2,
			blocksize=int(48000 * hop_sec),
			latency_buffers=4,
			gain=1.0,
			input_device=input_index,
			output_device=output_index,
			separator=separator,
			mix_controller=self.get_demucs_mix_controller(),
			output_delay_sec=0.0,
			bypass_high_watermark=3,
			bypass_low_watermark=1,
			bypass_enabled=True,
		)

	def start_demucs_live_processing(self):
		"""Start the live Demucs processing harness on a background thread."""
		with self._demucs_live_lock:
			if self._demucs_live_thread and self._demucs_live_thread.is_alive():
				return

		def _runner():
			com_initialized = False
			ole32 = None
			try:
				# WASAPI stream setup can fail in worker threads if COM is not initialized.
				if os.name == "nt":
					try:
						ole32 = ctypes.windll.ole32
						hr = int(ole32.CoInitializeEx(None, 0x0))  # COINIT_MULTITHREADED
						if hr in (0, 1):  # S_OK / S_FALSE
							com_initialized = True
					except Exception as exc:
						print(f"[demucs-live] COM init warning: {exc}")

				harness = self._build_demucs_live_harness()
				with self._demucs_live_lock:
					self._demucs_live_harness = harness
				print("[demucs-live] started")
				harness.run(duration=0.0, verbose_interval=2.0)
			except Exception as exc:
				print(f"[demucs-live] failed: {exc}")
			finally:
				if com_initialized and ole32 is not None:
					try:
						ole32.CoUninitialize()
					except Exception:
						pass
				with self._demucs_live_lock:
					self._demucs_live_harness = None
					self._demucs_live_thread = None

		thread = threading.Thread(target=_runner, daemon=True)
		self._demucs_live_thread = thread
		thread.start()

	def stop_demucs_live_processing(self):
		"""Stop the live Demucs processing harness if it's running."""
		with self._demucs_live_lock:
			harness = self._demucs_live_harness
			thread = self._demucs_live_thread

		if harness is not None:
			harness.stop_event.set()

		if thread is not None and thread.is_alive():
			thread.join(timeout=2.0)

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

	def _focus_tab_by_title(self, search_title: str) -> Optional[gw.Window]:
		"""Find and focus a browser tab containing the track title.

		Polls for window activation/tab switches instead of fixed sleeps,
		remembers the last-used browser window, and stops after one full
		tab cycle instead of always pressing ctrl+tab up to 15 times.
		"""

		pyautogui.FAILSAFE = False

		# Get first few words of title to match (more reliable)
		# Split title and take first 3 words or first 20 chars
		search_words = search_title.lower().split()[:3]
		search_partial = " ".join(search_words) if search_words else search_title[:20].lower()

		def _matches(title) -> bool:
			if not title:
				return False
			title_lower = title.lower()
			return search_partial in title_lower or any(word in title_lower for word in search_words if len(word) > 3)

		browser_windows = []
		for win in gw.getAllWindows() or []:
			try:
				title = win.title
			except Exception:
				continue
			if not title or not title.strip():
				continue
			if any(b in title.lower() for b in ["chrome", "edge", "firefox", "brave", "opera"]):
				browser_windows.append(win)

		# Try the browser window that worked last time first
		cached = getattr(self, "_last_browser_window", None)
		if cached is not None and browser_windows:
			cached_hwnd = getattr(cached, "_hWnd", None)
			for idx, win in enumerate(browser_windows):
				if cached_hwnd is not None and getattr(win, "_hWnd", None) == cached_hwnd:
					browser_windows.insert(0, browser_windows.pop(idx))
					break

		for browser_win in browser_windows:
			try:
				browser_win.activate()
			except Exception:
				continue

			target_hwnd = getattr(browser_win, "_hWnd", None)

			def _is_active():
				active = gw.getActiveWindow()
				if active is None:
					return None
				if target_hwnd is not None and getattr(active, "_hWnd", None) != target_hwnd:
					return None
				return active

			if self._wait_until(_is_active, timeout=0.5) is None:
				continue

			visited_titles = set()
			for _ in range(15):
				active = gw.getActiveWindow()
				if active is not None and _matches(active.title):
					self._last_browser_window = browser_win
					return active

				current_title = active.title if active else None
				if current_title:
					visited_titles.add(current_title)

				pyautogui.hotkey("ctrl", "tab")

				def _title_changed():
					new_active = gw.getActiveWindow()
					if new_active is not None and new_active.title and new_active.title != current_title:
						return new_active
					return None

				new_active = self._wait_until(_title_changed, timeout=0.3)
				if new_active is None:
					break  # Tab did not switch (likely the only tab)
				if _matches(new_active.title):
					self._last_browser_window = browser_win
					return new_active
				if new_active.title in visited_titles:
					break  # Full cycle through this browser's tabs

		return None

	def _close_browser_tab(self, search_title: str) -> bool:
		"""Find and close a browser tab containing the track title.

		Only runs when the current playback is actually in the browser;
		mpv (preprocessed) and Spotify-API playback have no tab to close.
		"""
		if not getattr(self, "_via_browser", True):
			return False
		pyautogui.FAILSAFE = False

		focused = self._focus_tab_by_title(search_title)
		if not focused:
			return False

		focused_title = focused.title
		pyautogui.hotkey("ctrl", "w")

		def _tab_closed():
			active = gw.getActiveWindow()
			return active is None or active.title != focused_title

		self._wait_until(_tab_closed, timeout=0.5)
		return True

	def _navigate_in_same_tab(self, search_title: str, new_url: str) -> bool:
		"""Find a browser tab containing search_title, activate it, press F11,
		focus the address bar, type `new_url` and press Enter. Returns True
		if navigation was attempted on an existing tab, False otherwise.
		"""
		pyautogui.FAILSAFE = False

		# Try to focus the tab via helper
		focused = self._focus_tab_by_title(search_title)

		if not focused:
			return False

		# Attempt fullscreen/address bar navigation on the focused tab
		if focused is not None:
			if self.is_window_fullscreen(focused):
				pyautogui.press("f11")
				time.sleep(0.2)
				pyautogui.press("f")
				time.sleep(0.2)
				pyautogui.press("f")
				time.sleep(0.2)

		time.sleep(0.2)
		pyautogui.hotkey("ctrl", "l")
		pyautogui.hotkey("alt", "d")
		time.sleep(0.1)
		pyautogui.typewrite(new_url, interval=0.01)
		pyautogui.press("enter")
		time.sleep(0.5)
		pyautogui.press("f11")

		return True

	def _focus_spotify_app(self):
		"""Find and focus the Spotify desktop app by process name."""
		import ctypes
		from ctypes import wintypes

		# Windows API functions
		user32 = ctypes.windll.user32
		kernel32 = ctypes.windll.kernel32
		psapi = ctypes.windll.psapi

		# Get window handle by enumerating all windows and checking process name
		EnumWindows = user32.EnumWindows
		EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
		GetWindowThreadProcessId = user32.GetWindowThreadProcessId
		OpenProcess = kernel32.OpenProcess
		CloseHandle = kernel32.CloseHandle
		GetModuleBaseNameW = psapi.GetModuleBaseNameW
		IsWindowVisible = user32.IsWindowVisible
		SetForegroundWindow = user32.SetForegroundWindow
		ShowWindow = user32.ShowWindow

		PROCESS_QUERY_INFORMATION = 0x0400
		PROCESS_VM_READ = 0x0010
		SW_SHOW = 5

		spotify_hwnd = None

		def enum_callback(hwnd, lParam):
			nonlocal spotify_hwnd
			if not IsWindowVisible(hwnd):
				return True

			# Get process ID for this window
			pid = wintypes.DWORD()
			GetWindowThreadProcessId(hwnd, ctypes.byref(pid))

			# Open process to get its name
			hProcess = OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid.value)
			if hProcess:
				try:
					buffer = ctypes.create_unicode_buffer(260)
					if GetModuleBaseNameW(hProcess, None, buffer, 260) > 0:
						process_name = buffer.value.lower()
						if process_name == "spotify.exe":
							spotify_hwnd = hwnd
							return False  # Stop enumeration
				finally:
					CloseHandle(hProcess)
			return True

		EnumWindows(EnumWindowsProc(enum_callback), 0)

		if spotify_hwnd:
			ShowWindow(spotify_hwnd, SW_SHOW)
			time.sleep(0.1)
			SetForegroundWindow(spotify_hwnd)

	def is_window_fullscreen(self, win, tol: int = 2) -> bool:
		"""Return True if the given pygetwindow Window appears fullscreen.

		Checks the native window rect against its monitor rect (multi-monitor
		aware). If HWND is not available or Win32 calls fail, falls back to
		comparing the window size to the primary screen size with a small
		tolerance.
		"""
		try:
			if not win:
				return False

			# Try to get native HWND from pygetwindow Window
			hwnd = getattr(win, "_hWnd", None)
			if hwnd:
					import ctypes
					from ctypes import wintypes

					MONITOR_DEFAULTTONEAREST = 2

					class MONITORINFO(ctypes.Structure):
						_fields_ = (
							("cbSize", wintypes.DWORD),
							("rcMonitor", wintypes.RECT),
							("rcWork", wintypes.RECT),
							("dwFlags", wintypes.DWORD),
						)

					user32 = ctypes.windll.user32

					rect = wintypes.RECT()
					if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
						hmon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
						mi = MONITORINFO()
						mi.cbSize = ctypes.sizeof(mi)
						if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
							wr, mr = rect, mi.rcMonitor
							# Compare window rect to monitor rect with tolerance
							return (
								abs(wr.left - mr.left) <= tol
								and abs(wr.top - mr.top) <= tol
								and abs(wr.right - mr.right) <= tol
								and abs(wr.bottom - mr.bottom) <= tol
							)

			# Fallback: compare window size to primary screen size
			screen_w, screen_h = pyautogui.size()
			w_w = getattr(win, "width", 0)
			w_h = getattr(win, "height", 0)
			return w_w >= screen_w - tol and w_h >= screen_h - tol
		except Exception:
			return False

	def _track_key(self, track: Track) -> str:
		"""Return a stable key identifying a track for counting plays."""
		if track.uri:
			return track.uri
		if track.url:
			return track.url
		return f"{track.platform}:{track.title} - {track.artist}"

	def _insert_track_by_tier(self, track: Track, count: int):
		"""Insert track at the end of its play-count tier (least played first).

		Caller must hold self._playlist_lock."""
		insert_at = len(self._queue)
		for i, queued in enumerate(self._queue):
			if self.play_counts.get(self._track_key(queued), 0) > count:
				insert_at = i
				break
		self._queue.insert(insert_at, track)

	def _fill_queue(self, platform: Optional[str] = None):
		"""Fill the queue ordered by play-count tier (least played first).

		Tracks within each tier are shuffled; higher tiers follow after.
		"""
		with self._playlist_lock:
			tracks = self.all_tracks if platform is None else (self.youtube_tracks if platform == "youtube" else self.spotify_tracks)
			if not tracks:
				return
			untracked = [
				t for t in tracks
				if getattr(t, "queue_added_seq", None) is None
			]
			if untracked:
				self._mark_queue_additions(untracked)
				self._save_queue_added_order()
			tiers: dict[int, list[Track]] = {}
			for track in tracks:
				count = self.play_counts.get(self._track_key(track), 0)
				tiers.setdefault(count, []).append(track)
			for count in sorted(tiers):
				group = tiers[count]
				random.shuffle(group)
				self._queue.extend(group)
			print(f"   [DEBUG] Filled queue with {len(self._queue)} tracks ({platform or 'all'})")

	def shuffle_queue_within_tiers(self):
		"""Shuffle the queue within each play-count tier only.

		Each position keeps its tier (play count); which track occupies it
		is shuffled among tracks of the same tier.
		"""
		with self._playlist_lock:
			positions_by_tier: dict[int, list[int]] = {}
			for idx, track in enumerate(self._queue):
				count = self.play_counts.get(self._track_key(track), 0)
				positions_by_tier.setdefault(count, []).append(idx)
			for positions in positions_by_tier.values():
				if len(positions) < 2:
					continue
				group = [self._queue[idx] for idx in positions]
				random.shuffle(group)
				for idx, track in zip(positions, group):
					self._queue[idx] = track

	# ---- extension position bridge ----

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
			self._resync_to_position(float(current_time or 0.0), bool(paused), track)
			return True

	def _resync_to_position(self, pos: float, paused: bool, track):
		"""Reset autoplay watchdog from a known media position.

		YouTube advancement is driven by the extension's 'ended' report;
		the timer re-armed here is only a watchdog (expected remaining
		time + 30s grace) in case the extension never reports.
		"""
		dur = float(getattr(track, "duration", 0) or 0)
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

	def refresh_current_tab(self) -> bool:
		"""Find the currently playing browser tab (by title) and refresh it.

		Returns True if a refresh keypress was attempted, False otherwise.
		"""
		pyautogui.FAILSAFE = False
		if getattr(self, "_mpv_player", None) is not None:
			print("[preprocess] Reset Tab is a no-op during mpv playback")
			return True
		title = self._current_track_title
		if not title:
			return False

		# Try to focus the tab for the current track
		focused = self._focus_tab_by_title(title)

		if not focused:
			return False

		# Attempt Ctrl+R then fall back to F5. If successful, reset autoplay timer
		pyautogui.hotkey("ctrl", "r")

		# Reset autoplay timer based on the currently playing track (last played)
		last = self.played_tracks[-1] if self.played_tracks else None
		if last and getattr(last, "duration", None):
			dur = float(last.duration)
			if last.platform == "spotify":
				# trigger a few seconds early for Spotify like in play_track
				timer_dur = dur - 4 if dur > 4 else dur
				if timer_dur < 1:
					timer_dur = max(0.5, dur * 0.9)
			else:
				# YouTube: extension-driven advancement; watchdog only (+30s)
				timer_dur = dur + 30
			# start a fresh autoplay timer
			self._start_autoplay_timer(timer_dur)

		# give a short moment for the refresh to apply
		time.sleep(0.15)

		# Press F if youTube to restore fullscreen
		if self.current_platform == "youtube":
			time.sleep(2)
			pyautogui.press("f")

		return True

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
		self.stop_demucs_live_processing()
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

	def _play_next_from_queue(self):
		"""Play the next track from the queue, keeping it in the queue.

		The played song stays visible in Next Up, reinserted at the end of
		its post-play play-count tier (least-played songs stay ahead)."""
		if not self._queue:
			self._fill_queue()
		if not self._queue:
			print("No tracks in queue!")
			return
		with self._playlist_lock:
			track = self._queue.pop(0)
			key = self._track_key(track)
			# play_track() increments the count; reserve the new tier now so
			# the treeview keeps showing this song in its updated position.
			self._insert_track_by_tier(
				track, self.play_counts.get(key, 0) + 1
			)
		self.update_menu_file()
		self.play_track(track)

	def load_playlists(
		self,
		youtube_url: str,
		spotify_url: str,
		spotify_client_id: str,
		spotify_client_secret: str,
		silent: bool = False,
	):
		"""Load both playlists."""
		# Store URLs for refresh
		self._youtube_url = youtube_url
		self._spotify_url = spotify_url
		self._spotify_client_id = spotify_client_id
		self._spotify_client_secret = spotify_client_secret

		if not silent:
			print("\n🎵 Loading playlists...\n")

		new_youtube_tracks: list[Track] = []
		new_spotify_tracks: list[Track] = []

		# Load YouTube playlist (service reused across refreshes)
		if youtube_url:
			if self._youtube_service is None or self._youtube_service.playlist_url != youtube_url:
				self._youtube_service = YouTubePlaylist(youtube_url)
			known_durations = {t.url: t.duration for t in self.youtube_tracks if t.duration}
			new_youtube_tracks = self._youtube_service.fetch_videos(quiet=silent, known_durations=known_durations)
			if silent and not new_youtube_tracks:
				new_youtube_tracks = list(self.youtube_tracks)  # Keep existing on refresh failure

		# Load Spotify playlist (service reused across refreshes)
		if spotify_url and spotify_client_id and spotify_client_secret:
			service_key = (spotify_url, spotify_client_id, spotify_client_secret)
			if self._spotify_service is None or self._spotify_service_key != service_key:
				self._spotify_service = SpotifyPlaylist(spotify_url, spotify_client_id, spotify_client_secret)
				self._spotify_service_key = service_key
			new_spotify_tracks = self._spotify_service.fetch_tracks(quiet=silent)
			if silent and not new_spotify_tracks:
				new_spotify_tracks = list(self.spotify_tracks)  # Keep existing on refresh failure

		# All fetched tracks stay in the pool; ordering (least-played first,
		# more-played after) is applied when filling/maintaining the queue.

		# Update tracks with lock
		with self._playlist_lock:
			old_all_tracks = self.all_tracks.copy()
			old_count = len(self.all_tracks)
			self.youtube_tracks = new_youtube_tracks
			self.spotify_tracks = new_spotify_tracks
			self.all_tracks = self.youtube_tracks + self.spotify_tracks
			new_count = len(self.all_tracks)

			# Remove tracks no longer in playlists
			new_url_set = {a.url for a in self.all_tracks}
			removed_tracks = [t for t in self._queue if t.url not in new_url_set]
			if removed_tracks:
				self._queue = [t for t in self._queue if t.url in new_url_set]

			# Find new tracks
			old_url_set = {o.url for o in old_all_tracks}
			new_tracks = [t for t in self.all_tracks if t.url not in old_url_set]
			if new_tracks:
				# Add new tracks to the queue, avoiding duplicates, inserted
				# at their play-count tier position (least-played first)
				queue_url_set = {q.url for q in self._queue}
				new_unique = [t for t in new_tracks if t.url not in queue_url_set]
				# Record addition-order before play-count tier insertion so
				# "latest added" is independent of the queue's current order.
				self._mark_queue_additions(new_unique)
				def _count(track):
					return self.play_counts.get(self._track_key(track), 0)
				for track in sorted(new_unique, key=_count):
					insert_at = next(
						(i for i, queued in enumerate(self._queue) if _count(queued) > _count(track)),
						len(self._queue),
					)
					self._queue.insert(insert_at, track)
			else:
				new_unique = []
			if new_unique or removed_tracks:
				self._save_queue_added_order()

		if not silent:
			print(f"\n📊 Total tracks available: {len(self.all_tracks)}")
			print(f"   - YouTube: {len(self.youtube_tracks)}")
			print(f"   - Spotify: {len(self.spotify_tracks)}")
			if new_unique:
				print(f"   - Added {len(new_unique)} new tracks to queue")
			if removed_tracks:
				print(f"   - Removed {len(removed_tracks)} tracks from queue")
		elif new_count != old_count:
			print(f"\n🔄 Playlists refreshed: {new_count} tracks (was {old_count})")
			if new_unique:
				print(f"   - Added {len(new_unique)} new tracks to queue")
			if removed_tracks:
				print(f"   - Removed {len(removed_tracks)} tracks from queue")

		if new_unique or removed_tracks:
			self.update_menu_file()

	def _refresh_loop(self):
		"""Background thread that refreshes playlists periodically."""
		print("🔄 Refresh thread started")
		while not self._stop_refresh.wait(self.refresh_interval):
			self.load_playlists(
				self._youtube_url,
				self._spotify_url,
				self._spotify_client_id,
				self._spotify_client_secret,
				silent=True,
			)

	def start_auto_refresh(self):
		"""Start the background playlist refresh thread."""
		self._stop_refresh.clear()
		self._refresh_thread = threading.Thread(target=self._refresh_loop, daemon=True)
		self._refresh_thread.start()
		print(f"\n🔄 Auto-refresh enabled (every {self.refresh_interval}s)")

	def stop_auto_refresh(self):
		"""Stop the background refresh thread."""
		self._stop_refresh.set()
		if self._refresh_thread:
			self._refresh_thread.join(timeout=1)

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
		# No eager lyrics fetch: the extension handles lyrics display.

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
