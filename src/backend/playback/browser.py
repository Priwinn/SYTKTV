"""Extracted player-core mixin: YouTube in the browser, through the extension.

The app never touches browser windows itself: it asks the SYTKTV extension to
open, pause and close the one tab it uses for songs (see browser_link).
"""

import time
import webbrowser

from backend.services.browser_link import (
	NEEDS_EXTENSION,
	OLD_EXTENSION,
	BrowserUnavailable,
)
from backend.services.media_ids import youtube_video_id


class BrowserAutomationMixin:
	# The player only uses the four browser_* methods, on the playback worker.

	# Session token of a song waiting for a click because the browser blocked
	# autoplay. Leaving the song changes the token, which ends the hint.
	_autoplay_blocked_token = None

	def browser_open(self, url: str) -> bool:
		"""Ask for the video of ``url`` in the song tab. Returns True when
		the tab is reused; raises if it cannot be opened."""
		link = self._browser_link
		link.check_available()
		video_id = youtube_video_id(url)
		if not video_id or len(video_id) != 11:
			raise RuntimeError(f"not a YouTube video address: {url}")
		client = link.connected_client()
		if client is None:
			self._browser_request = (self._open_new_tab(url, video_id), url)
			return False
		reused = link.has_tab(client)
		command = link.send(
			"open", target=client, videoId=video_id, fullscreen=True, adopt=False
		)
		self._browser_request = (command, url)
		return reused

	def _open_new_tab(self, url: str, video_id: str):
		"""Without a connected extension, open the page the ordinary way and
		have the extension adopt that tab once it shows up."""
		if not webbrowser.open(url):
			raise RuntimeError("could not open the web browser")
		print(f"   → Opened in browser: {url}")
		return self._browser_link.send(
			"open", videoId=video_id, fullscreen=True, adopt=True
		)

	def browser_present(self):
		"""Wait until the extension shows the video full screen. The wait is
		interruptible; raises if the video does not come up."""
		link = self._browser_link
		command, url = self._browser_request
		if not command.fields["adopt"] and not self._await_browser(
			lambda: command.received or command.result, link.receipt_timeout
		):
			# The browser went away since its last poll.
			link.drop(command)
			command = self._open_new_tab(url, command.fields["videoId"])
		adopt = command.fields["adopt"]
		started = command.created
		if adopt and not self._await_browser(
			lambda: command.received or command.result, link.report_timeout
		):
			self._give_up_on_extension(command)
		self._await_browser(
			lambda: command.result, started + link.open_timeout - time.monotonic()
		)
		result = command.result or {}
		if result.get("ok"):
			if result.get("blocked"):
				self._autoplay_blocked_token = self._session_token
				print(
					"[browser] the browser blocked autoplay: click the video once "
					"(and allow sound for youtube.com in the browser's site settings)"
				)
			return
		error = result.get("error") or "no-report"
		if adopt and error == "no-report":
			self._give_up_on_extension(command)
		if error == "unavailable":
			raise RuntimeError("YouTube cannot play this video")
		raise RuntimeError(f"the browser did not show the video ({error})")

	def _give_up_on_extension(self, command):
		link = self._browser_link
		old = not link.ever_polled and link.position_at >= command.created
		message = OLD_EXTENSION if old else NEEDS_EXTENSION
		link.drop(command)  # a late extension must not start this song
		link.mark_unavailable(message)
		print(
			f"[browser] {message}. Check that it is loaded and up to date in your "
			"default browser, and close the tab just opened. Browser songs are "
			"skipped until it connects or you press Next."
		)
		raise BrowserUnavailable(message)

	def _await_browser(self, done, timeout: float):
		deadline = time.monotonic() + timeout
		while True:
			value = done()
			if value or time.monotonic() >= deadline:
				return value
			self._playback_sleep(0.05)

	def browser_close(self, title: str) -> bool:
		"""Close the song tab. True if one was closed. Not interruptible: it
		is part of leaving a song, also at shutdown."""
		link = self._browser_link
		client = link.connected_client()
		command = link.send("close", target=client)
		if client is None:
			return False
		result = link.wait(command, link.reply_timeout)
		return bool(result and result.get("ok") and result.get("closed"))

	def browser_toggle_pause(self, title: str) -> bool:
		"""Pause/resume the video in the song tab. True if it happened;
		``_browser_paused`` then holds the resulting state."""
		link = self._browser_link
		self._browser_paused = None
		client = link.connected_client()
		if client is None:
			return False
		command = link.send("toggle", target=client)
		result = link.wait(command, link.reply_timeout)
		if not (result and result.get("ok")):
			link.drop(command)  # must not happen later
			return False
		self._browser_paused = bool(result.get("paused"))
		return True
