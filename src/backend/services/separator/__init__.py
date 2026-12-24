"""Karaoke separator implementation modules."""
# ruff: noqa: F401  (re-exports for the facade's users)

from .coordination import (
    _mark_live_activity,
    _wait_for_live_idle,
)
from .offline import _lead_for_model, _separate_file_impl, separate_file
from .stream import KaraokeStreamSeparator
from .weights import (
    ENSEMBLE_WEIGHTS,
    _active_ensemble_weights,
    _load_model,
    _models,
    _models_lock,
    _unload_model,
)

__all__ = [
    "ENSEMBLE_WEIGHTS",
    "KaraokeStreamSeparator",
    "separate_file",
]
