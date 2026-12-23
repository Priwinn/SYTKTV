"""Extracted player-core mixin: mpv synced playback, stems and subtitle banner handling."""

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


class MpvBackendMixin:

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

	def _current_subs_key(self):
		vid = getattr(self, "_mpv_last_vid", None)
		if vid:
			return vid
		spid = getattr(self, "_mpv_last_spid", None)
		if spid:
			return f"spotify:{spid}"
		return None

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
			ensure_local = getattr(self._preprocess, "ensure_local", None)
			if callable(ensure_local) and not ensure_local(vid):
				raise RuntimeError("preprocessed cache entry is not available locally")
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
				controller=self.get_vr_mix_controller(),
				video_path=paths["video"],
				vocals_path=paths["vocals"],
				inst_path=paths["instrumental"],
				subtitle_path=subs,
				output_device=self._stem_output_device(),
				on_eof=_eof,
				title=_mpv_title,
				gain_scale=gain_scale,
				ref_peak=_ref_peak,
				screen=self.get_playing_screen_index(),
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
			ensure_local = getattr(self._spotify_capture, "ensure_local", None)
			if callable(ensure_local) and not ensure_local(sp_id):
				raise RuntimeError("cached Spotify entry is not available locally")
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
				controller=self.get_vr_mix_controller(),
				video_path=video_path,
				vocals_path=paths["vocals"],
				inst_path=paths["instrumental"],
				subtitle_path=subs,
				output_device=self._stem_output_device(),
				on_eof=_eof,
				title=_mpv_title,
				gain_scale=1.0,
				ref_peak=None,
				screen=self.get_playing_screen_index(),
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
