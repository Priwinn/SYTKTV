"""Extracted player-core mixin: browser tab/window automation and Spotify window focus."""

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


class BrowserAutomationMixin:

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
