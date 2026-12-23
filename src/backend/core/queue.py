"""Extracted player-core mixin: queue, play-count tiers, queue-added order and playlist loading."""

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


class QueueMixin:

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
		try:
			with open(path, "r", encoding="utf-8") as f:
				data = json.load(f)
		except Exception as e:
			# Keep the bad file aside; the next play saves a fresh one.
			print(f"[play-counts] unreadable, moved to {path}.bad: {e}")
			try:
				os.replace(path, path + ".bad")
			except OSError:
				pass
			return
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

	def _track_key(self, track: Track) -> str:
		"""Return a stable key identifying a track for counting plays."""
		if track.uri:
			return track.uri
		if track.url:
			return track.url
		return f"{track.platform}:{track.title} - {track.artist}"

	def set_spotify_available(self, available: bool) -> bool:
		"""Record whether desktop Spotify is available for this session."""
		self._spotify_available = bool(available)
		return self._spotify_available

	def spotify_available(self) -> bool:
		return bool(getattr(self, "_spotify_available", True))

	def _spotify_track_queueable(self, track: Track) -> bool:
		"""Unprocessed Spotify tracks require desktop Spotify playback; if it
		is not running, only cached/processed Spotify tracks may enter the queue."""
		if getattr(track, "platform", None) != "spotify":
			return True
		if self.spotify_available():
			return True
		sid = spotify_track_id(
			getattr(track, "uri", None) or getattr(track, "url", "") or ""
		)
		if not sid:
			return False
		capture = getattr(self, "_spotify_capture", None)
		if capture is None:
			return False
		try:
			return bool(capture.is_cached(sid))
		except Exception:
			return False

	def _queueable_tracks(self, platform: Optional[str] = None):
		if platform == "youtube":
			return list(self.youtube_tracks)
		if platform == "spotify":
			source = self.spotify_tracks
		else:
			source = self.all_tracks
		return [t for t in source if self._spotify_track_queueable(t)]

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
			tracks = self._queueable_tracks(platform)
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
		skipped_unprocessed_spotify = 0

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
				new_unique = []
				for t in new_tracks:
					if t.url in queue_url_set:
						continue
					if self._spotify_track_queueable(t):
						new_unique.append(t)
					elif getattr(t, "platform", None) == "spotify":
						skipped_unprocessed_spotify += 1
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
			if skipped_unprocessed_spotify:
				print(
					f"   - Skipped {skipped_unprocessed_spotify} unprocessed Spotify "
					"track(s) (Spotify not running)"
				)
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

	def move_track(self, from_idx, to_idx):
		"""Move a queue item (UI drag/drop command); None moves to the end."""
		with self._playlist_lock:
			if not (0 <= from_idx < len(self._queue)):
				return False
			item = self._queue.pop(from_idx)
			if to_idx is None:
				self._queue.append(item)
			else:
				insert_at = min(max(0, int(to_idx)), len(self._queue))
				self._queue.insert(insert_at, item)
		return True

	def move_track_to_next(self, idx):
		"""Move a queue item to the front (double-click next command)."""
		with self._playlist_lock:
			if not (0 <= idx < len(self._queue)):
				return False
			track = self._queue.pop(idx)
			self._queue.insert(0, track)
		print(f"Moved '{track.title}' to next position")
		return True

	def snapshot(self):
		"""Return a thread-safe immutable queue snapshot."""
		with self._playlist_lock:
			return list(self._queue)

	def latest_added(self, limit=3):
		"""Return up to ``limit`` most recently added tracks, newest first."""
		tracks = self.snapshot()
		try:
			limit = max(0, int(limit))
		except Exception:
			limit = 3

		def _key(pair):
			idx, track = pair
			raw = getattr(track, "queue_added_seq", None)
			try:
				seq = int(raw) if raw is not None else -1
			except Exception:
				seq = -1
			return (seq, idx)

		ranked = sorted(enumerate(tracks), key=_key, reverse=True)
		return [track for _idx, track in ranked[:limit]]
