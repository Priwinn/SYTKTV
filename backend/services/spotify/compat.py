"""Compatibility helpers for legacy facade module lookups.

Historically callers/tests monkeypatched globals on
``backend.services.spotify_capture`` (for example ``_start_spotify_uri`` or
``_foreground_window``). Resolving those symbols lazily through the facade
preserves that behaviour without coupling the implementation modules back to
the facade at import time.
"""

from __future__ import annotations

import sys
from typing import Any


def legacy_symbol(name: str, fallback: Any) -> Any:
    mod = sys.modules.get("backend.services.spotify_capture")
    if mod is not None:
        value = getattr(mod, name, None)
        if value is not None:
            return value
    return fallback
