"""mpv JSON IPC client over a Windows named pipe.

All pipe IO happens on a single worker thread (write request, then read
lines until its response) because concurrent synchronous ReadFile/WriteFile
on one handle from multiple threads blocks indefinitely. Callers submit
commands and wait on futures; unsolicited events (end-file, ...) are
available via poll_event().
"""

import ctypes
import json
import queue
import threading
import time


def _load_kernel32():
    """kernel32 with real GetLastError codes and typed handle arguments.
    None off Windows, so the module stays importable there."""
    if not hasattr(ctypes, "WinDLL"):
        return None
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateFileW.argtypes = [
        ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p,
        ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p,
    ]
    k32.ReadFile.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong,
        ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p,
    ]
    k32.WriteFile.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong,
        ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p,
    ]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.WaitNamedPipeW.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong]
    return k32


kernel32 = _load_kernel32()
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class MpvPipeClient:
    """Serialized mpv IPC client (see module docstring)."""

    def __init__(self, pipe_name: str):
        self.pipe_name = pipe_name
        self.handle = None
        self._buf = b""
        self._cmd_q: queue.Queue = queue.Queue()
        self._events: queue.Queue = queue.Queue()
        self._id_lock = threading.Lock()
        self._next_id = 1
        self._alive = False
        self._dead_error = None
        self._worker = None

    def connect(self, timeout_sec: float = 15.0):
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            h = kernel32.CreateFileW(
                self.pipe_name, GENERIC_READ | GENERIC_WRITE, 0, None,
                OPEN_EXISTING, 0, None,
            )
            if h and h != INVALID_HANDLE_VALUE:
                self.handle = h
                break
            kernel32.WaitNamedPipeW(self.pipe_name, 500)
            time.sleep(0.1)
        if not self.handle:
            raise RuntimeError(
                f"could not connect to mpv pipe {self.pipe_name} "
                f"(err {ctypes.get_last_error()})"
            )
        self._alive = True
        self._worker = threading.Thread(
            target=self._io_loop, daemon=True, name="mpv-ipc-io"
        )
        self._worker.start()

    def _read_line(self):
        while b"\n" not in self._buf:
            buf = ctypes.create_string_buffer(4096)
            nread = ctypes.c_ulong(0)
            ok = kernel32.ReadFile(
                self.handle, buf, 4096, ctypes.byref(nread), None
            )
            if not ok or nread.value == 0:
                return None
            self._buf += buf.raw[: nread.value]
        line, self._buf = self._buf.split(b"\n", 1)
        return line.decode("utf-8", "replace")

    def _io_loop(self):
        while self._alive:
            item = self._cmd_q.get()
            if item is None:
                break
            rid, args, ev, store = item
            try:
                payload = (
                    json.dumps({"command": list(args), "request_id": rid}) + "\n"
                ).encode("utf-8")
                written = ctypes.c_ulong(0)
                ok = kernel32.WriteFile(
                    self.handle, payload, len(payload),
                    ctypes.byref(written), None,
                )
                if not ok:
                    raise RuntimeError(
                        f"mpv pipe write failed (Win32 error {ctypes.get_last_error()})"
                    )
                while True:
                    line = self._read_line()
                    if line is None:
                        raise RuntimeError("mpv pipe closed (EOF)")
                    if not line.strip():
                        continue
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if msg.get("request_id") == rid:
                        store.append(msg)
                        ev.set()
                        break
                    self._events.put(msg)
            except Exception as e:  # pipe dead: fail pending + future callers
                self._dead_error = e
                self._alive = False
                store.append(e)
                ev.set()
                break
        while True:
            try:
                item = self._cmd_q.get_nowait()
            except queue.Empty:
                break
            if item is not None:
                _, _, ev, store = item
                store.append(self._dead_error or RuntimeError("mpv pipe closed"))
                ev.set()

    def command(self, *args, timeout: float = 5.0):
        if not self._alive:
            raise RuntimeError(f"mpv pipe not alive: {self._dead_error}")
        with self._id_lock:
            rid = self._next_id
            self._next_id += 1
        ev = threading.Event()
        store = []
        self._cmd_q.put((rid, args, ev, store))
        if not ev.wait(timeout):
            raise TimeoutError(f"mpv IPC timeout: {args}")
        result = store[0]
        if isinstance(result, Exception):
            raise result
        return result

    def get(self, prop):
        return self.command("get_property", prop).get("data")

    def set(self, prop, value):
        return self.command("set_property", prop, value)

    def poll_event(self):
        try:
            return self._events.get_nowait()
        except queue.Empty:
            return None

    def close(self):
        self._alive = False
        self._cmd_q.put(None)
        if self.handle:
            kernel32.CloseHandle(self.handle)
            self.handle = None
