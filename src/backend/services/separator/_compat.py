"""Backward-compatible hook resolution through the legacy facade module.

The original single-module implementation resolved helpers such as
``_wait_for_live_idle``, ``_load_model`` and ``_lead_for_model`` from module
globals, so callers could monkeypatch them on ``backend.services.karaoke_sep``.
Resolve those names through the loaded facade when present so overrides keep
working after the split into submodules.
"""

import sys

_FACADE_MODULE = "backend.services.karaoke_sep"


def resolve_facade_hook(name, default):
    facade = sys.modules.get(_FACADE_MODULE)
    if facade is not None:
        override = facade.__dict__.get(name)
        if override is not None and override is not default:
            return override
    return default
