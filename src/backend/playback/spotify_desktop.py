"""Desktop Spotify playback override mixin."""

import time

from backend.playback.session import PlaybackError
from models import Track


class SpotifyDesktopMixin:
	"""Live (uncached) Spotify plays in the desktop app via the Web API."""

	def _prepare_live_spotify(self, track: Track):
		# May open the OAuth login; interruptible like any other load.
		if self._wait_call(self._get_spotify_api, key="spotify-api") is None:
			raise PlaybackError("Spotify is not authorised or not reachable")

	def _start_live_spotify(self, track: Track):
		self._spotify_playing = True
		self._via_browser = False  # Spotify API playback; no tab to close
		self.current_platform = "spotify"
		self._current_track_title = track.title
		self._current_track = track
		self._start_spotify_capture(track)
		if not self._spotify_start_track(track):
			self._stop_spotify_capture("Spotify API start failed", process=False, discard=True)
			self._spotify_playing = False
			self.current_platform = None
			self._current_track_title = None
			self._current_track = None
			if self._spotify_left_running:
				self._pause_spotify_for_leave()
			raise PlaybackError("Spotify API start_playback failed")
		self._spotify_left_running = False
		print("   → Started via Spotify Web API")
		# Advancement is API-poll driven (see _spotify_poll_loop).
		self._track_spotify_playback(track)
		self._playback_sleep(0.8)
		try:
			self._focus_spotify_app()
		except Exception as exc:
			print(f"   [DEBUG] Could not focus Spotify: {exc}")

	def _toggle_pause(self) -> bool:
		"""Cached mpv and browser playback via base; live Spotify via API."""
		if self._mpv_player is None and self._spotify_playing:
			# API position polling is the source of truth for pause state.
			if not self._spotify_toggle_playback():
				print("   [DEBUG] Spotify API pause/play failed.")
				return False
			self._invalidate_spotify_capture(self._session_token, "paused from SYTKTV")
			return True
		return super()._toggle_pause()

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
