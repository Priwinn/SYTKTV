"""Decide from ``current_playback`` polls whether our Spotify track ended.

Pure logic with an injectable clock. One tracker follows one session: it
carries that session's token and reports "ended" at most once.
"""

import time

END_WINDOW_MS = 1500
RESET_MS = 2000
SEEK_MS = 2000
# How long Spotify may still report the previous item after a start
START_GRACE_SEC = 8.0
# Slack on top of the poll gap when the item changes near the end
CHANGE_SLACK_MS = 5000


class SpotifyEndTracker:

	def __init__(self, uri: str, duration_ms: int = 0, token: int = 0,
	             clock=time.monotonic):
		self.clock = clock
		self.token = token
		self.started = clock()
		self.ended = False
		self._reset(uri, duration_ms)

	def _reset(self, uri, duration_ms):
		self.uri = uri
		self.duration_ms = int(duration_ms or 0)
		self.progress = None  # at the last poll that showed our item
		self.polled_at = None
		self.playing = False
		self.max_progress = 0
		self.settled = False  # seen actually playing

	def _threshold(self) -> float:
		"""Progress from which the track counts as "near its end"."""
		dur = self.duration_ms
		return max(dur * 0.5, min(dur * 0.9, dur - 15000))

	def observe(self, playback) -> str:
		"""Process one payload. Returns "ended", "adopted" (the user picked
		another item), "transport" (pause or seek mid-track) or ""."""
		now = self.clock()
		item = (playback or {}).get("item") or {}
		uri = item.get("uri")
		if not uri:
			return self._observe_nothing(now)
		progress = int(playback.get("progress_ms") or 0)
		playing = bool(playback.get("is_playing"))
		if uri != self.uri:
			return self._observe_other(now, item, progress, playing)
		self.duration_ms = int(item.get("duration_ms") or self.duration_ms)
		dur = self.duration_ms
		gap = 0.0 if self.polled_at is None else (now - self.polled_at) * 1000.0
		last = self.progress
		changed = seeked = False
		ended = bool(dur) and progress >= dur - END_WINDOW_MS
		if last is not None:
			projected = last + (gap if self.playing else 0.0)
			seeked = abs(progress - projected) > SEEK_MS
			changed = self.settled and (seeked or playing != self.playing)
			near = bool(dur) and max(self.max_progress, projected) >= self._threshold()
			if near and not playing and progress <= RESET_MS:
				ended = True  # stopped and rewound after the end
			elif (
				near and playing and self.playing and progress < last
				# there was time to finish, and to play this far again
				and dur - last <= gap + RESET_MS
				and progress <= gap - (dur - last) + RESET_MS
			):
				ended = True  # started over (repeat)
		if seeked and progress > RESET_MS:
			self.max_progress = progress
		else:
			self.max_progress = max(self.max_progress, progress)
		self.progress, self.polled_at, self.playing = progress, now, playing
		self.settled = self.settled or (playing and progress > 0)
		if ended:
			return self._end()
		return "transport" if changed else ""

	def _observe_nothing(self, now) -> str:
		"""Spotify reports no item: over only if the song must have finished."""
		if self.progress is None or not self.playing or not self.duration_ms:
			return ""
		if self.progress + (now - self.polled_at) * 1000.0 >= self.duration_ms - END_WINDOW_MS:
			return self._end()
		return ""

	def _observe_other(self, now, item, progress, playing) -> str:
		if self.ended:
			return ""
		if self.progress is None:
			if now - self.started < START_GRACE_SEC:
				return ""  # still the previous item
		elif self.duration_ms:
			remaining = self.duration_ms - self.progress
			gap = (now - self.polled_at) * 1000.0
			if remaining <= gap + CHANGE_SLACK_MS and (self.playing or remaining <= RESET_MS):
				return self._end()  # Spotify moved on by itself
		self._reset(item.get("uri"), item.get("duration_ms"))
		self.progress, self.polled_at, self.playing = progress, now, playing
		self.max_progress = progress
		self.settled = playing and progress > 0
		return "adopted"

	def _end(self) -> str:
		if self.ended:
			return ""
		self.ended = True
		return "ended"

	def _remaining_sec(self):
		"""Expected seconds of playback left, or None if unknown/paused."""
		if self.progress is None or not self.playing or not self.duration_ms:
			return None
		return (self.duration_ms - self.progress) / 1000.0 - (self.clock() - self.polled_at)

	def next_interval(self, default: float = 5.0) -> float:
		"""Sleep until the next poll: ``default``, shortened so that a poll
		lands about a second before the end."""
		if self.progress is None:
			return 1.0
		remaining = self._remaining_sec()
		if remaining is None or remaining > default + 1.0:
			return default
		return max(0.5, remaining - 1.0)
