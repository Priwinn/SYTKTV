"""Live-stream vs background separation coordination."""

import threading
import time

# Live/background coordination: the live streaming separator runs on the
# same GPU at 4 hops/s and has a 250ms/hop real-time deadline. A 20s offline
# separation window on the shared CUDA stream blocks a live hop for
# ~0.5-1.4s, which causes audible underruns. Background preprocessing is
# elastic, so it waits while live VR separation is active and resumes after
# the live stream has been idle for a short grace period.
_LIVE_ACTIVE_GRACE_SEC = 1.0
_live_lock = threading.Lock()
_live_last_call = -1e9
_background_paused = False


def _mark_live_activity():
    global _live_last_call
    with _live_lock:
        _live_last_call = time.monotonic()


def _wait_for_live_idle():
    """Block background separation while the live stream is active."""
    global _background_paused
    announced = False
    while True:
        with _live_lock:
            idle_for = time.monotonic() - _live_last_call
        if idle_for >= _LIVE_ACTIVE_GRACE_SEC:
            break
        if not announced:
            with _live_lock:
                if not _background_paused:
                    _background_paused = True
                    print(
                        "[karaoke-sep] live VR active; pausing background separation",
                        flush=True,
                    )
            announced = True
        time.sleep(0.05)
    if announced:
        with _live_lock:
            if _background_paused:
                _background_paused = False
                print(
                    "[karaoke-sep] live VR idle; resuming background separation",
                    flush=True,
                )
