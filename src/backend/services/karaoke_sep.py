"""Karaoke lead-vocal separation.

Outputs a lead-vocal stem and an instrumental stem that keeps backing
vocals — the pairing our two-bus voice-mix playback expects.

Models are MSST RoFormer implementations vendored in
backend/services/roformer/ (MIT). Presets are selected with
SYTKTV_SEP_PRESET (or Next Up > Advanced > Separator Model); weights
were tuned against MVSEP mt8 references on five tracks:
- best3 (default): 3-model weighted ensemble, sum SDR 36.44
    anvuew BS-RoFormer karaoke      0.625  (~200MB)
    mel-band becruily karaoke       0.250  (~1.7GB)
    frazer+becruily BS-RoFormer     0.125  (~200MB)
- best2: best 2-model ensemble by combined SDR, sum SDR 36.20
    anvuew BS-RoFormer karaoke      0.625
    mel-band becruily karaoke       0.375
- best2_second: second-best 2-model ensemble, sum SDR 35.44
    anvuew BS-RoFormer karaoke      0.625
    gabox BS-RoFormer karaoke       0.375  (~200MB)
- single: best single model, sum SDR 34.57
    anvuew BS-RoFormer karaoke      1.000

Each model's Vocals (lead) stem is computed and the lead is the
weighted average; the instrumental is the residual (mix - lead), so
the two stems reconstruct the mix exactly at unity. By default the
selected models run concurrently in GPU threads (~32s vs ~37s sequential
for the 3-model ensemble on a 3.5-minute track); pass parallel=False for
sequential member execution and batch_size > 1 to group windows per
model forward pass. Background separation yields while the live VR
streaming separator is active so live audio keeps its 250ms/hop deadline.
Weights download into data/preprocess_models/ on first use. Preprocessing
uses only these RoFormer separators; if the selected separator fails,
preprocessing fails and retries.

Implementation lives in ``backend.services.separator``.
"""

from backend.services.separator import (
    ENSEMBLE_WEIGHTS,
    KaraokeStreamSeparator,
    _LIVE_ACTIVE_GRACE_SEC,
    _REPO_SUBDIRS,
    _USABLE,
    _active_ensemble_weights,
    _ensure_weights,
    _lead_for_model,
    _live_lock,
    _load_model,
    _mark_live_activity,
    _model_dir,
    _models,
    _models_lock,
    _separate_file_impl,
    _unload_model,
    _wait_for_live_idle,
    separate_file,
)

__all__ = [
    "ENSEMBLE_WEIGHTS",
    "KaraokeStreamSeparator",
    "separate_file",
]


def __getattr__(name):
    if name in ("_live_last_call", "_background_paused"):
        from backend.services.separator import coordination

        return getattr(coordination, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
