"""Playback session mixin: public entry points and the track lifecycle.

Every playback state change runs on one ``PlaybackWorker`` thread. Public
methods queue a command and return at once (inline when already on the
worker). Each started track gets a new session token; end-of-track events
carry the token they were created for and are ignored once it is stale.
"""

import threading
import time

from backend.playback.worker import PlaybackWorker, Superseded
from backend.services.browser_link import BrowserLink, BrowserUnavailable
from backend.services.media_ids import spotify_track_id, youtube_video_id
from models import Track


class PlaybackError(Exception):
	"""A track could not be started."""


class PlaybackSessionMixin:

	_SHUTDOWN_TIMEOUT = 20.0
	_MAX_START_FAILURES = 5
	_EARLY_DEATH_SEC = 5.0

	def _init_playback_state(self):
		self._worker = None
		self._worker_lock = threading.Lock()
		self._session_token = 0
		self._session_started = 0.0
		self._early_deaths = 0
		self._loading_track = None
		self._idle_message = None
		# Keys skipped or failed since the last successful start
		self._passed_over: set = set()
		self._spotify_left_running = False
		self._spotify_pause_retries = 0
		self._shutdown_done = False
		self._app_closed = False
		self._browser_link = BrowserLink()
		self._browser_paused = None

	# --- worker plumbing -------------------------------------------------
	def _playback_worker(self) -> PlaybackWorker:
		with self._worker_lock:
			if self._worker is None:
				self._worker = PlaybackWorker()
			return self._worker

	def _on_playback_thread(self) -> bool:
		worker = self._worker
		return worker is not None and worker.on_worker()

	def _dispatch(self, kind, fn, *args):
		"""Run inline on the worker, otherwise queue without blocking."""
		if self._on_playback_thread():
			fn(*args)
		elif not self._shutdown_done:
			self._playback_worker().submit(kind, fn, *args)

	def _wait_call(self, fn, *args, key=None):
		if self._worker is None:
			return fn(*args)
		return self._worker.wait_call(fn, *args, key=key)

	def _playback_sleep(self, seconds: float):
		if self._worker is None:
			time.sleep(seconds)
		else:
			self._worker.sleep(seconds)

	# --- entry points (any thread, never block) --------------------------
	def request_next(self):
		self._dispatch("next", self._cmd_next, 1)

	def request_play(self, track: Track):
		self._dispatch("play", self._cmd_play, track)

	def request_stop(self, wait_after: bool = True):
		self._dispatch("stop", self._cmd_stop, wait_after)

	def request_toggle_pause(self):
		self._dispatch("pause", self._toggle_pause)

	def notify_track_ended(self, token=None, player_died: bool = False):
		if token is None:
			token = self._session_token
		self._dispatch("ended", self._cmd_ended, token, player_died)

	def _play_next_from_queue(self):
		self.request_next()

	def play_track(self, track: Track):
		self.request_play(track)

	def stop_current(self, wait_after: bool = True):
		self.request_stop(wait_after)

	def pause_playback(self) -> bool:
		self.request_toggle_pause()
		return True

	def _on_track_end(self, token=None):
		self.notify_track_ended(token)

	# --- commands (worker thread only) -----------------------------------
	def _cmd_next(self, presses: int = 1):
		self._browser_link.clear_unavailable()  # by hand: try the browser again
		self._advance(skip=max(0, presses - 1))

	def _cmd_play(self, track: Track):
		self._browser_link.clear_unavailable()
		try:
			self._load_and_start(track)
		except Superseded:
			raise
		except BrowserUnavailable:
			self._pass_over(track)
			self._advance(unplayable={self._track_key(track)})
		except Exception as exc:
			print(f"[playback] could not start '{track.title}': {exc}")
			self._pass_over(track)
			self._advance(failures=1)

	def _cmd_stop(self, wait_after: bool = True):
		closed = self._leave_current_track()
		self._passed_over.clear()
		self._idle_message = None
		self._sync_vr_safely()
		self.update_menu_file()
		if closed and wait_after:
			time.sleep(0.3)

	def _cmd_ended(self, token: int, player_died: bool = False):
		if token != self._session_token or self._current_track is None:
			return  # an event of an earlier track
		early = player_died and time.monotonic() - self._session_started < self._EARLY_DEATH_SEC
		self._early_deaths = self._early_deaths + 1 if early else 0
		print("\n⏭️  Track finished — auto-playing next track")
		self._leave_current_track(keep_tab=self._next_uses_browser())
		if self._early_deaths >= self._MAX_START_FAILURES:
			self._early_deaths = 0
			self._go_idle("the player keeps closing right after it starts")
			return
		self._advance()

	def _next_uses_browser(self) -> bool:
		"""Whether the song tab should stay for the next song (it then stays
		full screen). Otherwise it is closed at once, before YouTube's
		autoplay can start something else while the next song loads."""
		with self._playlist_lock:
			track = self._queue[0] if self._queue else None
		if track is None or track.platform != "youtube" or self._early_deaths:
			return False
		ready = self._preprocess is not None and self._preprocess.is_ready(
			youtube_video_id(track.url or "")
		)
		return not ready

	def _cmd_retry_spotify_pause(self):
		if self._spotify_pause_retries <= 0:
			return
		if self._spotify_playing or self._spotify_pause():
			self._spotify_pause_retries = 0
		else:
			self._spotify_pause_retries -= 1

	# --- queue stepping ----------------------------------------------------
	def _take_next(self, exclude=frozenset()):
		"""Head of the queue that was not just skipped/failed, moved to its
		post-play tier so Next Up shows its new position while it plays.
		Keys in ``exclude`` are never returned."""
		with self._playlist_lock:
			keys = [self._track_key(track) for track in self._queue]
			allowed = [i for i, key in enumerate(keys) if key not in exclude]
			if not allowed:
				return None
			index = next((i for i in allowed if keys[i] not in self._passed_over), None)
			if index is None:
				self._passed_over.clear()
				index = allowed[0]
			track = self._queue.pop(index)
			self._insert_track_by_tier(
				track, self.play_counts.get(self._track_key(track), 0) + 1
			)
		return track

	def _pass_over(self, track: Track):
		"""A skipped or failed track is not counted as played: put it behind
		the others of its current tier."""
		key = self._track_key(track)
		self._passed_over.add(key)
		with self._playlist_lock:
			for i, queued in enumerate(self._queue):
				if queued is track:
					del self._queue[i]
					self._insert_track_by_tier(track, self.play_counts.get(key, 0))
					break
		self.update_menu_file()

	def _advance(self, skip: int = 0, failures: int = 0, unplayable=None):
		if not self._queue:
			self._fill_queue()
		if not self._queue:
			print("No tracks in queue!")
			return
		for _ in range(skip):
			self._pass_over(self._take_next())
		limit = min(self._MAX_START_FAILURES, len(self._queue))
		# Browser songs without the extension are not failures, but each is
		# tried only once so a queue of nothing else comes to an end.
		unplayable = set() if unplayable is None else unplayable
		while True:
			if failures >= limit:
				self._go_idle(f"{failures} songs in a row failed to start")
				return
			if (failures or unplayable) and self._worker is not None:
				self._worker.check()
			track = self._take_next(unplayable)
			if track is None:
				if unplayable:
					message = self._browser_link.disabled or self._browser_link.unavailable
					self._go_idle("no song in the queue can be played", message)
				return
			self.update_menu_file()
			try:
				self._load_and_start(track)
				return
			except Superseded:
				self._pass_over(track)
				raise
			except BrowserUnavailable:
				unplayable.add(self._track_key(track))
				self._pass_over(track)
			except Exception as exc:
				print(f"[playback] could not start '{track.title}': {exc}")
				failures += 1
				self._pass_over(track)

	def _go_idle(self, reason: str, message: str | None = None):
		self._leave_current_track()
		self._passed_over.clear()
		self._idle_message = message or "Stopped: songs failed to start (see console)"
		print(f"[playback] stopped: {reason}. Press Next to try again.")
		self._sync_vr_safely()
		self.update_menu_file()

	# --- track lifecycle ---------------------------------------------------
	def _load_and_start(self, track: Track):
		self._loading_track = track
		self._idle_message = None
		try:
			prepared = self._prepare_track(track)
			self._start_track(track, prepared)
		finally:
			self._loading_track = None
		self._record_played(track)

	def _prepare_track(self, track: Track) -> dict:
		"""Slow, interruptible work done while the current song still plays.
		Returns {"vid": ...} / {"sid": ...} when cached local playback is usable."""
		if track.platform == "youtube":
			vid = self._cached_youtube_id(track)
			if not vid:
				self._browser_link.check_available()  # before any slow work
			if not track.duration:
				track.duration = self._wait_call(
					self._fetch_youtube_duration, track.url,
					key=("duration", track.url),
				)
			return {"vid": vid} if vid else {}
		sid = spotify_track_id(track.uri or track.url)
		capture = self._spotify_capture
		if sid and capture is not None and capture.is_cached(sid):
			if self._fetch_cache_entry(capture, sid):
				return {"sid": sid}
		self._prepare_live_spotify(track)
		return {}

	def _cached_youtube_id(self, track: Track):
		"""Video id if the song can play from the local cache, else None."""
		vid = youtube_video_id(track.url or "")
		if vid and self._preprocess is not None and self._preprocess.is_ready(vid):
			from backend.services.mpv_sync_player import find_mpv

			if not find_mpv():
				print("[preprocess] mpv not found; using browser playback")
			elif self._fetch_cache_entry(self._preprocess, vid):
				return vid
		return None

	def _fetch_cache_entry(self, manager, entry_id: str) -> bool:
		"""Make a cache entry local (may download from the remote server)."""
		ensure_local = getattr(manager, "ensure_local", None)
		if not callable(ensure_local):
			return True
		try:
			ok = self._wait_call(ensure_local, entry_id, key=("cache", entry_id))
		except Superseded:
			raise
		except Exception as exc:
			print(f"[playback] cache entry {entry_id} unavailable: {exc}")
			return False
		if not ok:
			print(f"[playback] cache entry {entry_id} is not available locally")
		return bool(ok)

	def _prepare_live_spotify(self, track: Track):
		raise PlaybackError("live Spotify playback needs the desktop player")

	def _start_live_spotify(self, track: Track):
		raise PlaybackError("live Spotify playback needs the desktop player")

	def _start_track(self, track: Track, prepared: dict):
		live_spotify = track.platform == "spotify" and "sid" not in prepared
		self._leave_current_track(
			keep_tab=track.platform == "youtube",
			next_is_live_spotify=live_spotify,
		)
		print("\n▶️  Now Playing:")
		print(f"   Platform: {track.platform.upper()}")
		print(f"   Title: {track.title}")
		print(f"   Artist: {track.artist}")
		if track.platform == "youtube":
			vid = prepared.get("vid")
			if not (vid and self._try_play_preprocessed(track, vid)):
				self._start_browser_youtube(track)
			return
		sid = prepared.get("sid")
		if not (sid and self._try_play_cached_spotify(track, sid)):
			self._start_live_spotify(track)

	def _leave_current_track(self, keep_tab: bool = False,
	                         next_is_live_spotify: bool = False) -> bool:
		"""The one way out of the current track: new session token, stop its
		sources and record it for cache eviction. Returns True when a browser
		tab was closed."""
		self._clear_autoplay_bookkeeping()
		self._session_token += 1
		self._reset_spotify_tracking()
		self._spotify_left_running = False
		if self._spotify_playing and not self._via_browser:
			if next_is_live_spotify:
				self._spotify_left_running = True
			else:
				self._pause_spotify_for_leave()
		self._stop_spotify_capture("leaving track", process=True)
		video_id = self._mpv_last_vid
		spotify_id = self._mpv_last_spid
		self._stop_mpv_player()
		self._mpv_last_vid = None
		self._mpv_last_spid = None
		self._mark_cache_played(video_id, spotify_id)
		closed = False
		if not keep_tab:
			if self._via_browser and self._current_track_title:
				try:
					closed = bool(self.browser_close(self._current_track_title))
				except Exception as exc:
					print(f"[playback] could not close the browser tab: {exc}")
			self._via_browser = False
			self._current_track_title = None
		self._youtube_playing = False
		self._spotify_playing = False
		self.current_platform = None
		self._current_track = None
		return closed

	def _reset_spotify_tracking(self):
		"""Desktop Spotify overrides this to drop its end-of-track tracker."""

	def _pause_spotify_for_leave(self):
		pause = getattr(self, "_spotify_pause", None)
		if pause is None:
			return
		for _attempt in range(2):
			try:
				if pause():
					self._spotify_pause_retries = 0
					return
			except Exception as exc:
				print(f"[playback] Spotify pause error: {exc}")
		print("[playback] could not pause Spotify; continuing and retrying in the background")
		self._spotify_pause_retries = 3

	def _mark_cache_played(self, video_id, spotify_id):
		"""Already-played entries give way to upcoming songs in the caches."""
		if video_id and self._preprocess is not None:
			try:
				self._preprocess.mark_played(video_id)
				protected = set()
				with self._playlist_lock:
					upcoming = list(self._queue[:1])
				upcoming.append(self._loading_track)
				for track in upcoming:
					vid = youtube_video_id(getattr(track, "url", "") or "")
					if vid:
						protected.add(vid)
				self._preprocess.enforce_limit(protected=protected)
			except Exception as exc:
				print(f"[playback] cache bookkeeping failed: {exc}")
		if spotify_id and self._spotify_capture is not None:
			try:
				self._spotify_capture.mark_played(spotify_id)
				self._spotify_capture.enforce_limit()
			except Exception as exc:
				print(f"[playback] cache bookkeeping failed: {exc}")

	def _record_played(self, track: Track):
		self._passed_over.clear()
		self._session_started = time.monotonic()
		self.played_tracks.append(track)
		key = self._track_key(track)
		self.play_counts[key] = self.play_counts.get(key, 0) + 1
		print(f"   [DEBUG] Play count for '{key}': {self.play_counts[key]}")
		try:
			self._save_play_counts()
		except Exception as exc:
			print(f"[play-counts] could not save: {exc}")
		self._sync_vr_safely()
		self.update_menu_file()

	def _sync_vr_safely(self):
		try:
			self._sync_vr_runtime()
		except Exception as exc:
			print(f"[vr-live] sync failed: {exc}")

	# --- shutdown ------------------------------------------------------------
	def close_app(self):
		"""Save settings and shut down; safe to call from every quit path."""
		if self._app_closed:
			return
		self._app_closed = True
		try:
			self.save_ui_config()
		except Exception as exc:
			print(f"[config] save on quit failed: {exc}")
		self.shutdown()

	def shutdown(self, timeout: float | None = None):
		"""Stop everything and restore audio routing. Idempotent and bounded:
		returns after ``timeout`` even if a playback command hangs."""
		if self._shutdown_done:
			return
		self._shutdown_done = True
		timeout = self._SHUTDOWN_TIMEOUT if timeout is None else timeout
		worker = self._worker
		if worker is None or not worker.alive() or worker.on_worker():
			self._run_bounded(self._shutdown_steps, timeout)
			return
		command = worker.submit("shutdown", self._shutdown_steps)
		if command is None or not command.done.wait(timeout):
			print("[playback] shutdown timed out; restoring audio before exit")
			self._run_bounded(self._emergency_cleanup, min(5.0, timeout))

	def _run_bounded(self, fn, timeout: float):
		thread = threading.Thread(target=fn, daemon=True, name="playback-shutdown")
		try:
			thread.start()
		except RuntimeError:
			fn()  # interpreter is already shutting down (atexit)
			return
		thread.join(timeout)

	def _run_steps(self, *steps):
		for step in steps:
			try:
				step()
			except Exception as exc:
				print(f"[playback] shutdown step failed: {exc}")

	def _stop_live_vr(self):
		self._vr_on = False
		self._vr_live_active = False
		self._run_steps(self.stop_vr_live_processing, self._restore_app_routing)

	def _shutdown_steps(self):
		steps = [
			self.stop_auto_refresh,
			getattr(self, "_stop_spotify_poller", None),
			self._leave_current_track,
			self._stop_live_vr,
			self._stop_remote_cache_server,
			getattr(self._spotify_capture, "shutdown", None),
			getattr(self._preprocess, "stop", None),
		]
		self._run_steps(*[step for step in steps if step is not None])

	def _emergency_cleanup(self):
		pause = getattr(self, "_spotify_pause", None) if self._spotify_playing else None
		steps = [self._restore_app_routing, self._stop_mpv_player, pause]
		self._run_steps(*[step for step in steps if step is not None])
