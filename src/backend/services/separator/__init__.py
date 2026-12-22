"""Karaoke separator implementation modules."""

from .coordination import (
    _LIVE_ACTIVE_GRACE_SEC,
    _live_lock,
    _mark_live_activity,
    _wait_for_live_idle,
)
from .offline import _lead_for_model, _separate_file_impl, separate_file
from .stream import KaraokeStreamSeparator
from .weights import (
    ENSEMBLE_WEIGHTS,
    _REPO_SUBDIRS,
    _USABLE,
    _active_ensemble_weights,
    _ensure_weights,
    _load_model,
    _model_dir,
    _models,
    _models_lock,
    _unload_model,
)

__all__ = [
    "ENSEMBLE_WEIGHTS",
    "KaraokeStreamSeparator",
    "separate_file",
]


def __getattr__(name):
    if name in ("_live_last_call", "_background_paused"):
        from . import coordination

        return getattr(coordination, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
