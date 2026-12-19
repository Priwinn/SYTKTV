"""Extracted player-core mixin: VR routing, output selection and live harness lifecycle."""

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


class VrControllerMixin:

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
