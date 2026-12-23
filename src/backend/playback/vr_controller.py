"""Extracted player-core mixin: VR routing, output selection and live harness lifecycle."""

import os
import sys
import threading
import time
import ctypes

from backend.services import app_audio


class VrControllerMixin:

	def _route_apps_to_cable(self):
		"""Point Spotify/browsers at the VB-CABLE input so their audio enters
		the live VR pipeline. Captures the pre-route default device once for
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
					from vr.rt_audio_harness import get_system_default_output_index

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
		"""Playback device for the live VR harness (karaoke bs): GUI override,
		else env name pref, else pre-route captured device, else WASAPI default."""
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
		from vr.rt_audio_harness import get_system_default_output_index

		return int(get_system_default_output_index())

	def _restart_vr_if_running(self):
		self._dispatch("vr", self._cmd_restart_vr)

	def _cmd_restart_vr(self):
		if self._vr_live_thread and self._vr_live_thread.is_alive():
			self.stop_vr_live_processing()
			self.start_vr_live_processing()

	def set_vr_output_override(self, idx):
		"""Pin harness playback to a sounddevice index (None = auto)."""
		self._vr_output_override = int(idx) if idx is not None else None
		self._restart_vr_if_running()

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
			self._restart_vr_if_running()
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
			self.start_vr_live_processing()
			return
		if getattr(self, "_vr_live_active", False):
			self._vr_live_active = False
			self.stop_vr_live_processing()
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
		elif self._spotify_capture is not None:
			# Held for a live song that then did not start.
			self._spotify_capture.resume_background("VR ON")

	def activate_vr(self):
		self._dispatch("vr", self._activate_vr)

	def deactivate_vr(self):
		self._dispatch("vr", self._deactivate_vr)

	def _activate_vr(self):
		"""VR ON: enable VR. For unprocessed browser/desktop playback, route
		apps to CABLE and start live karaoke separation; for processed mpv+
		stems playback only restore the saved Voice Mix."""
		self._vr_on = True
		controller = self.get_vr_mix_controller()
		if self._vr_last_mix is not None:
			controller.set_vocal_mix(self._vr_last_mix)
		self._sync_vr_runtime()
		mode = "live" if self._vr_live_active else "processed-only"
		print(
			f"[vr-live] ON ({mode}, vocal mix "
			f"{controller.get_vocal_mix():.2f})"
		)

	def _deactivate_vr(self):
		"""VR OFF: save mix, set passthrough 1.0, stop live VR streaming and
		restore routing/background prefetch."""
		controller = self._vr_mix_controller
		if controller is None:
			print("[vr-live] OFF (was not active)")
			self._vr_on = False
			self._sync_vr_runtime()
			return
		self._vr_last_mix = controller.get_vocal_mix()
		controller.set_vocal_mix(1.0)
		print("[vr-live] OFF (passthrough)")
		self._vr_on = False
		self._sync_vr_runtime()

	def _build_vr_live_harness(self):
		"""Create a configured LiveLoopbackHarness connected to shared mix controller."""
		if sys.platform != "win32":
			raise RuntimeError("Live VR harness currently targets Windows WASAPI.")

		from vr import rt_audio_harness as live_vr

		if "Windows WASAPI" not in [api["name"] for api in live_vr.sd.query_hostapis()]:
			raise RuntimeError("Windows WASAPI host API was not found.")

		# Playback device: GUI override > env pref > pre-route captured
		# device > WASAPI system default. Never blindly use the current
		# system default: VR routing may have switched it to CABLE Input.
		output_index = self.resolve_vr_output_index()
		preferred_input_host = live_vr.hostapi_name_for_device(output_index)
		input_index = live_vr.find_vb_cable_input(preferred_host_name=preferred_input_host)
		if input_index is None:
			input_index = live_vr.find_wasapi_loopback_input(output_index)
		if input_index is None:
			raise RuntimeError("No VB-CABLE input or WASAPI loopback input found.")

		devices = live_vr.sd.query_devices()
		print(
			f"[vr-live] input [{input_index}]: {devices[input_index]['name']} "
			f"({live_vr.hostapi_name_for_device(input_index)})"
		)
		print(
			f"[vr-live] output [{output_index}]: {devices[output_index]['name']} "
			f"({live_vr.hostapi_name_for_device(output_index)})"
		)

		# Latency tuning: streaming mode, 1s windows, 0.25s hops, center-emit
		# using the karaoke bs separator. Every sample keeps full 1s context;
		# output delay is ~0.375s lookahead + inference. Queues are sized in
		# hops (4 hops = 1s max capture depth).
		segment_sec = 1.0
		hop_sec = 0.25
		# Load the live separator lazily, only now that live separation is
		# actually starting (never at app startup or for processed tracks).
		from backend.services.karaoke_sep import KaraokeStreamSeparator

		print("[karaoke-live] loading live separator (bs) for live VR separation", flush=True)
		separator = KaraokeStreamSeparator(
			model_name="bs", samplerate=48000, window_sec=segment_sec, hop_sec=hop_sec
		)
		print("[karaoke-live] live separator ready", flush=True)

		return live_vr.LiveLoopbackHarness(
			samplerate=48000,
			channels=2,
			blocksize=int(48000 * hop_sec),
			latency_buffers=4,
			gain=1.0,
			input_device=input_index,
			output_device=output_index,
			separator=separator,
			mix_controller=self.get_vr_mix_controller(),
			output_delay_sec=0.0,
			bypass_high_watermark=3,
			bypass_low_watermark=1,
			bypass_enabled=True,
		)

	def _unload_live_separator(self, model_name="bs"):
		"""Drop the live separator model from the shared model cache and
		release its GPU/system memory."""
		try:
			from backend.services.karaoke_sep import _unload_model

			_unload_model(model_name or "bs")
		except Exception as exc:
			print(f"[karaoke-live] separator unload failed: {exc}", flush=True)

	def start_vr_live_processing(self):
		"""Start the live VR processing harness on a background thread. If the
		previous run is still stopping, start once its thread has exited."""

		def _runner():
			com_initialized = False
			ole32 = None
			harness = None
			model_name = "bs"
			try:
				# WASAPI stream setup can fail in worker threads if COM is not initialized.
				if os.name == "nt":
					try:
						ole32 = ctypes.windll.ole32
						hr = int(ole32.CoInitializeEx(None, 0x0))  # COINIT_MULTITHREADED
						if hr in (0, 1):  # S_OK / S_FALSE
							com_initialized = True
					except Exception as exc:
						print(f"[vr-live] COM init warning: {exc}")

				harness = self._build_vr_live_harness()
				separator = getattr(harness, "separator", None)
				model_name = getattr(separator, "model_name", "bs") or "bs"
				with self._vr_live_lock:
					if cancel.is_set():
						harness.stop_event.set()
						print("[vr-live] cancelled before start", flush=True)
						return
					self._vr_live_harness = harness
				print("[vr-live] started")
				harness.run(duration=0.0, verbose_interval=2.0)
			except Exception as exc:
				print(f"[vr-live] failed: {exc}")
			finally:
				if com_initialized and ole32 is not None:
					try:
						ole32.CoUninitialize()
					except Exception:
						pass
				with self._vr_live_lock:
					if self._vr_live_harness is harness:
						self._vr_live_harness = None
				# Drop harness/separator references before unloading the model.
				if harness is not None:
					try:
						harness.separator = None
					except Exception:
						pass
				harness = None
				separator = None
				self._unload_live_separator(model_name)
				# Released last: a new run must not load before this unload.
				with self._vr_live_lock:
					pending = False
					if self._vr_live_thread is threading.current_thread():
						self._vr_live_thread = None
						self._vr_live_cancel = None
						pending, self._vr_start_pending = self._vr_start_pending, False
				if pending:
					self._dispatch("vr", self._start_pending_vr)

		with self._vr_live_lock:
			running = self._vr_live_thread
			if running is not None and running.is_alive():
				cancel = self._vr_live_cancel
				self._vr_start_pending = cancel is not None and cancel.is_set()
				return
			self._vr_start_pending = False
			cancel = threading.Event()
			self._vr_live_cancel = cancel
			self._vr_live_thread = threading.Thread(
				target=_runner, daemon=True, name="vr-live"
			)
			self._vr_live_thread.start()

	def _start_pending_vr(self):
		if self._vr_live_active:
			self.start_vr_live_processing()

	def stop_vr_live_processing(self):
		"""Stop the live VR processing harness if it's running and unload
		the live separator model (used when VR turns off or a processed
		track starts playing)."""
		with self._vr_live_lock:
			self._vr_start_pending = False
			harness = self._vr_live_harness
			thread = self._vr_live_thread
			cancel = self._vr_live_cancel
			if cancel is not None:
				cancel.set()

		if harness is not None:
			harness.stop_event.set()

		if thread is not None and thread.is_alive():
			thread.join(timeout=2.0)
			if thread.is_alive():
				print(
					"[vr-live] stop timed out; live separator will unload when "
					"the harness thread exits",
					flush=True,
				)

		# Also handle the case where the model got cached without a live
		# harness reference (e.g. a failed start): ensure it is not kept.
		self._unload_live_separator("bs")
