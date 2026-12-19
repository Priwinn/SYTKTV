"""Process-wide FIFO single-slot GPU queue for background model inference.

YouTube preprocessing and Spotify capture preprocessing run in separate
worker threads, and each can run Cohere ASR and karaoke separation on the
same CUDA device. This queue serializes those model phases so only one
model inference runs at a time (FIFO order by arrival). Live VR streaming
is intentionally not queued here; background separation already yields to
live activity via karaoke_sep._wait_for_live_idle().
"""

import collections
import contextlib
import threading


class _FifoGpuQueue:
    def __init__(self):
        self._cond = threading.Condition()
        self._waiters = collections.deque()
        self._busy = False
        self._current = None

    def acquire(self, label=""):
        token = object()
        with self._cond:
            self._waiters.append((token, label))
            while self._busy or self._waiters[0][0] is not token:
                self._cond.wait()
            self._waiters.popleft()
            self._busy = True
            self._current = label
        return token

    def release(self):
        with self._cond:
            self._busy = False
            self._current = None
            self._cond.notify_all()

    @contextlib.contextmanager
    def slot(self, label=""):
        self.acquire(label)
        try:
            yield
        finally:
            self.release()

    def status(self):
        with self._cond:
            return {
                "busy": bool(self._busy),
                "current": self._current,
                "waiting": len(self._waiters),
                "queue": [label for _token, label in self._waiters],
            }


_GPU_QUEUE = _FifoGpuQueue()


def gpu_slot(label=""):
    """Context manager holding the single global GPU model slot."""
    return _GPU_QUEUE.slot(label)


def gpu_queue():
    """Return the global GPU queue (for status/introspection/tests)."""
    return _GPU_QUEUE
