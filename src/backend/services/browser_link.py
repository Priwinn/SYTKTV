"""Thread-safe state between the player and the SYTKTV browser extension.

The extension long-polls the position bridge: each poll is its heartbeat,
brings back results of earlier commands and picks up new ones. The player
queues commands here and watches for their results.
"""

import itertools
import threading
import time
import uuid

NEEDS_EXTENSION = "Browser songs need the SYTKTV extension (see README)"
OLD_EXTENSION = "Reload the SYTKTV extension to play browser songs (see README)"

POLL_HOLD_SEC = 20.0  # under the 30 s that would let Chrome stop the worker
_CLIENT_FORGET_SEC = 120.0


class BrowserUnavailable(RuntimeError):
	"""No extension answers, so no browser song can be played."""


class Command:

	def __init__(self, command_id, name, target, ttl, fields):
		self.id = command_id
		self.name = name
		self.target = target  # client id, or None for every client
		self.fields = fields
		self.created = time.monotonic()
		self.expires = self.created + ttl
		self.received: set = set()  # clients that have it
		self.result = None  # dict once a client answered
		self.client = None  # who answered

	def wire(self) -> dict:
		age_ms = int((time.monotonic() - self.created) * 1000)
		return {"id": self.id, "cmd": self.name, "ageMs": age_ms, **self.fields}


class _Client:

	def __init__(self):
		self.generation = 0
		self.waiting = 0
		self.last_seen = 0.0
		self.tab = None


class BrowserLink:

	poll_hold = POLL_HOLD_SEC
	connected_grace = 5.0  # between two polls
	receipt_timeout = 4.0  # a connected client picks a command up at once
	report_timeout = 15.0  # for the song's page to appear
	open_timeout = 24.0  # report plus the autoplay check
	reply_timeout = 3.0  # pause and close

	def __init__(self):
		self._cond = threading.Condition()
		self._clients: dict[str, _Client] = {}
		self._commands: list[Command] = []
		# Command ids must not repeat after an app restart: the extension
		# ignores ids it has already run.
		self._boot = uuid.uuid4().hex[:8]
		self._counter = itertools.count(1)
		self._owner = None  # client that showed the last song
		self._closed = False
		self.ever_polled = False
		self.position_at = 0.0  # last /position report
		self.unavailable = None  # message while browser songs are skipped
		self.disabled = None  # permanent reason: the bridge is not listening

	# --- availability ------------------------------------------------------
	def check_available(self):
		message = self.disabled or self.unavailable
		if message:
			raise BrowserUnavailable(message)

	def mark_unavailable(self, message: str):
		with self._cond:
			self.unavailable = message

	def clear_unavailable(self):
		with self._cond:
			self.unavailable = None

	def note_position(self):
		self.position_at = time.monotonic()

	# --- clients -----------------------------------------------------------
	def _alive(self, client: _Client) -> bool:
		return client.waiting > 0 or time.monotonic() - client.last_seen < self.connected_grace

	def connected_clients(self) -> list:
		with self._cond:
			return [key for key, client in self._clients.items() if self._alive(client)]

	def connected_client(self):
		"""The client to send a command to: the one that showed the last song,
		else one with a song tab, else the latest to poll. None if none."""
		with self._cond:
			alive = [(k, c) for k, c in self._clients.items() if self._alive(c)]
			if not alive:
				return None
			if any(k == self._owner for k, _ in alive):
				return self._owner
			return max(alive, key=lambda kc: (kc[1].tab is not None, kc[1].last_seen))[0]

	def has_tab(self, client_id) -> bool:
		with self._cond:
			client = self._clients.get(client_id)
			return client is not None and client.tab is not None

	# --- commands (player side) --------------------------------------------
	def send(self, name: str, target=None, ttl: float = 30.0, **fields) -> Command:
		with self._cond:
			command = Command(f"{self._boot}-{next(self._counter)}", name, target, ttl, fields)
			if name in ("open", "close"):
				# An open nobody has yet is obsolete. One that opened a
				# browser tab is kept so the extension knows to close it.
				self._commands = [
					c for c in self._commands
					if not (c.name == "open" and not c.received and not c.fields.get("adopt"))
				]
			self._commands.append(command)
			self._cond.notify_all()
			return command

	def drop(self, command: Command):
		with self._cond:
			if command in self._commands:
				self._commands.remove(command)

	def wait(self, command: Command, timeout: float):
		"""Block until the command has a result; None on timeout."""
		deadline = time.monotonic() + timeout
		with self._cond:
			while command.result is None and not self._closed:
				left = deadline - time.monotonic()
				if left <= 0:
					break
				self._cond.wait(left)
			return command.result

	# --- poll (HTTP side) ----------------------------------------------------
	def poll(self, client_id: str, seen: set, results: list, tab) -> list:
		"""Take one poll of the extension and hold it until there is a
		command for it, a newer poll replaces it, or the hold time passes."""
		with self._cond:
			client = self._clients.setdefault(client_id, _Client())
			client.generation += 1
			generation = client.generation
			client.waiting += 1
			client.last_seen = time.monotonic()
			client.tab = tab
			self.ever_polled = True
			self.unavailable = None
			for result in results:
				self._take_result(client_id, result)
			for command in self._commands:
				if command.id in seen:
					command.received.add(client_id)
			self._cond.notify_all()
			deadline = time.monotonic() + self.poll_hold
			due = []
			while not self._closed and client.generation == generation:
				due = self._due(client_id, seen)
				left = deadline - time.monotonic()
				if due or left <= 0:
					break
				self._cond.wait(left)
			client.waiting -= 1
			client.last_seen = time.monotonic()
			self._forget_old()
			if client.generation != generation:
				return []
			return [command.wire() for command in due]

	def _due(self, client_id, seen):
		now = time.monotonic()
		return [
			c for c in self._commands
			if c.result is None and c.expires > now
			and c.target in (None, client_id) and c.id not in seen
		]

	def _take_result(self, client_id, result: dict):
		for command in self._commands:
			if command.id != result.get("id") or command.result is not None:
				continue
			command.received.add(client_id)
			# Sent to every browser: one without the new tab does not decide
			# while another may still find it.
			others = [
				k for k, c in self._clients.items()
				if k != client_id and self._alive(c)
			]
			if command.target is None and result.get("error") == "no-report" and others:
				continue
			command.result = result
			command.client = client_id
			if command.name == "open" and result.get("ok"):
				self._owner = client_id

	def _forget_old(self):
		now = time.monotonic()
		self._commands = [c for c in self._commands if c.expires > now]
		for key, client in list(self._clients.items()):
			if not client.waiting and now - client.last_seen > _CLIENT_FORGET_SEC:
				del self._clients[key]

	def close(self):
		"""Release every waiter (bridge shutdown, tests)."""
		with self._cond:
			self._closed = True
			self._cond.notify_all()
