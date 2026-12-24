"""Single thread that owns every playback state change.

Callers on any thread queue commands; they run one at a time, in order. A
command that is loading a song can wait interruptibly (``wait_call`` /
``sleep``): a newer Next/Play/Stop/Shutdown command raises ``Superseded``.
"""

import ctypes
import os
import threading
import time
import traceback
from collections import deque

# Queued commands of these kinds abandon the load that is in progress.
SUPERSEDING = frozenset({"next", "play", "stop", "shutdown"})


class Superseded(Exception):
	"""A newer command replaces the one that is running."""


class Command:

	def __init__(self, kind, fn, args):
		self.kind = kind
		self.fn = fn
		self.args = list(args)
		self.done = threading.Event()


class PlaybackWorker:

	def __init__(self, name="playback-worker"):
		self._cond = threading.Condition()
		self._queue = deque()
		self._closed = False
		self._in_flight = {}
		self._thread = threading.Thread(target=self._run, daemon=True, name=name)
		self._thread.start()

	def on_worker(self) -> bool:
		return threading.current_thread() is self._thread

	def alive(self) -> bool:
		return self._thread.is_alive()

	def submit(self, kind, fn, *args):
		"""Queue ``fn(*args)`` without blocking. Returns the command, or None
		if it was dropped.

		- consecutive "next" commands merge (args[0] counts the presses);
		- "next"/"play"/"stop" make queued "ended" events obsolete, and an
		  "ended" event is dropped while a "next" is queued, so a song that
		  finishes as the user presses Next only advances once;
		- "shutdown" discards everything queued and closes the queue.
		"""
		with self._cond:
			if self._closed:
				return None
			if kind == "next" and self._queue and self._queue[-1].kind == "next":
				self._queue[-1].args[0] += args[0]
				return self._queue[-1]
			if kind == "ended" and any(c.kind == "next" for c in self._queue):
				return None
			if kind in SUPERSEDING:
				dropped = [
					c for c in self._queue
					if c.kind == "ended" or kind == "shutdown"
				]
				for command in dropped:
					self._queue.remove(command)
					command.done.set()
			if kind == "shutdown":
				self._closed = True
			command = Command(kind, fn, args)
			self._queue.append(command)
			self._cond.notify_all()
			return command

	def flush(self, timeout: float = 5.0) -> bool:
		"""Wait until everything queued so far has run."""
		command = self.submit("sync", lambda: None)
		return command is not None and command.done.wait(timeout)

	def superseded(self) -> bool:
		with self._cond:
			return any(c.kind in SUPERSEDING for c in self._queue)

	def check(self):
		if self.on_worker() and self.superseded():
			raise Superseded()

	def sleep(self, seconds: float):
		"""Interruptible sleep on the worker; plain sleep elsewhere."""
		if not self.on_worker():
			time.sleep(seconds)
			return
		deadline = time.monotonic() + seconds
		with self._cond:
			while True:
				if any(c.kind in SUPERSEDING for c in self._queue):
					raise Superseded()
				left = deadline - time.monotonic()
				if left <= 0:
					return
				self._cond.wait(left)

	def wait_call(self, fn, *args, key=None):
		"""Run a blocking ``fn`` in a helper thread and wait for its result
		or for a newer command. An abandoned call finishes in the background;
		a later call with the same ``key`` joins it instead of starting anew.
		"""
		if not self.on_worker():
			return fn(*args)
		with self._cond:
			box = self._in_flight.get(key) if key is not None else None
			if box is None:
				box = {}
				if key is not None:
					self._in_flight[key] = box
				threading.Thread(
					target=self._helper, args=(box, key, fn, args),
					daemon=True, name="playback-load",
				).start()
			while "done" not in box:
				if any(c.kind in SUPERSEDING for c in self._queue):
					raise Superseded()
				self._cond.wait(0.5)
		if "error" in box:
			raise box["error"]
		return box["result"]

	def _helper(self, box, key, fn, args):
		try:
			box["result"] = fn(*args)
		except BaseException as exc:
			box["error"] = exc
		with self._cond:
			box["done"] = True
			if key is not None and self._in_flight.get(key) is box:
				del self._in_flight[key]
			self._cond.notify_all()

	def _init_com(self):
		"""pycaw/comtypes run on this thread. Use a single-threaded apartment,
		which is what comtypes itself requests when first imported."""
		if os.name != "nt":
			return
		try:
			ctypes.windll.ole32.CoInitialize(None)
		except Exception as exc:
			print(f"[playback] COM init warning: {exc}")

	def _run(self):
		self._init_com()
		while True:
			with self._cond:
				while not self._queue:
					self._cond.wait()
				command = self._queue.popleft()
			try:
				command.fn(*command.args)
			except Superseded:
				pass
			except Exception:
				print(f"[playback] command '{command.kind}' failed:")
				traceback.print_exc()
			finally:
				command.done.set()
			if command.kind == "shutdown":
				return
