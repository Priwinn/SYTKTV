"""Extracted player-core mixin: settings, env persistence and model/preset accessors."""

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


class SettingsMixin:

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
					elif _key == "__swap_screens__":
						self._swap_screens = (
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
		if "SYTKTV_LLM_CORRECT_MODEL_USER" in os.environ:
			values["SYTKTV_LLM_CORRECT_MODEL_USER"] = os.environ[
				"SYTKTV_LLM_CORRECT_MODEL_USER"
			]
		if pre is not None:
			values["SYTKTV_PREPROCESS"] = "1" if bool(
				getattr(pre, "enabled", True)
			) else "0"
		_role = self.get_remote_cache_role()
		values["SYTKTV_REMOTE_CACHE_SERVE"] = "1" if _role == "server" else "0"
		values["SYTKTV_REMOTE_CACHE_URL"] = (
			self.get_remote_cache_url() if _role == "client" else ""
		)
		values["SYTKTV_REMOTE_CACHE_TOKEN"] = self.get_remote_cache_token()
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
				enabled = bool(
					getattr(self, "_spotify_capture_pref", sp.get_enabled())
				)
			except Exception:
				enabled = False
			values["SYTKTV_SPOTIFY_CAPTURE"] = "1" if enabled else "0"
		return values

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
			data["__swap_screens__"] = bool(getattr(self, "_swap_screens", False))
			_mix_ctrl = getattr(self, "_vr_mix_controller", None)
			_vm = getattr(self, "_vr_last_mix", None)
			if _mix_ctrl is not None and (_vm is None or getattr(self, "_vr_on", False)):
				try:
					_vm = float(_mix_ctrl.get_vocal_mix())
				except Exception:
					pass
			if _vm is not None:
				data["__voice_mix__"] = round(max(0.0, min(1.0, float(_vm))), 3)
			with open(tmp, "w", encoding="utf-8") as f:
				json.dump(data, f, ensure_ascii=False, indent=1)
			os.replace(tmp, path)
		except Exception:
			pass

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

	def get_preprocess_enabled(self):
		if self._preprocess is None:
			return False
		return bool(getattr(self._preprocess, "enabled", True))

	def set_preprocess_enabled(self, enabled):
		enabled = bool(enabled)
		if self._preprocess is not None:
			self._preprocess.set_enabled(enabled)
		sp = getattr(self, "_spotify_capture", None)
		if sp is not None:
			pref = bool(getattr(self, "_spotify_capture_pref", True))
			try:
				sp.set_enabled(bool(enabled) and pref)
			except Exception:
				pass
		print(
			f"[preprocess] master {'ON' if enabled else 'OFF (cache-only)'}",
			flush=True,
		)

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

	def set_preprocess_height(self, height):
		if self._preprocess:
			self._preprocess.set_height(height)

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

	def get_display_lines(self):
		return int(getattr(self, "_display_lines", 1) or 1)

	def get_swap_screens(self):
		return bool(getattr(self, "_swap_screens", False))

	def set_swap_screens(self, swapped):
		self._swap_screens = bool(swapped)
		self._save_offsets()
		return self._swap_screens

	def get_playing_screen_index(self):
		val = getattr(self, "_playing_screen_index", None)
		try:
			val = int(val)
			return val if val >= 0 else None
		except Exception:
			return None

	def set_playing_screen_index(self, index):
		try:
			idx = max(0, int(index))
		except Exception:
			return None
		self._playing_screen_index = idx
		mpv_player = getattr(self, "_mpv_player", None)
		if mpv_player is not None:
			setter = getattr(mpv_player, "set_screen", None)
			if callable(setter):
				try:
					setter(idx)
				except Exception:
					pass
		return idx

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
		typed = str(model or "").strip()
		model = typed or DEFAULT_LLM_CORRECT_MODEL
		self._llm_correct_model = model
		try:
			os.environ["SYTKTV_LLM_CORRECT_MODEL"] = model
			os.environ["SYTKTV_LLM_CORRECT_MODEL_USER"] = "1" if typed else ""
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
