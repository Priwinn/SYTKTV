"""Atomic JSON reads/writes for cache metadata shared between threads."""

from __future__ import annotations

import json
import os
import threading
import time

_RETRIES = 20
_RETRY_SEC = 0.025


def _retry_locked(fn):
    """Run fn, retrying briefly on PermissionError: on Windows a concurrent
    reader blocks os.replace, and a replace in progress can block a reader."""
    for attempt in range(_RETRIES):
        try:
            return fn()
        except PermissionError:
            if attempt == _RETRIES - 1:
                raise
            time.sleep(_RETRY_SEC)


def read_json_meta(path):
    """Metadata dict from path: {} when the file does not exist, None when it
    exists but cannot be read or parsed. Callers must never write back None."""
    def _read():
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    try:
        data = _retry_locked(_read)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_json_atomic(path, data, indent=1):
    """Write data to path via a temporary file and os.replace, so readers see
    either the old or the new content, never a partial file."""
    tmp = os.path.join(
        os.path.dirname(os.path.abspath(path)),
        f".{os.path.basename(path)}.{os.getpid()}.{threading.get_ident()}.tmp",
    )
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=indent)
        _retry_locked(lambda: os.replace(tmp, path))
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
