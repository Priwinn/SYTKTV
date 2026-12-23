"""Karaoke separator model registry, weight downloads, and model loading."""

import os
import threading
import time

from ._compat import resolve_facade_hook

_USABLE = {
    # name: (class, repo, dirname, config file, checkpoint file, env dir override)
    "bs": (
        "BSRoformer",
        "becruily/bs-roformer-karaoke",
        "bs-roformer-karaoke-becruily",
        "config.yaml",
        "bs_roformer_karaoke_frazer_becruily.ckpt",
        "SYTKTV_KARAOKE_BS_DIR",
    ),
    "anvuew": (
        "BSRoformer",
        "anvuew/karaoke_bs_roformer",
        "karaoke-bs-roformer-anvuew",
        "karaoke_bs_roformer_anvuew.yaml",
        "karaoke_bs_roformer_anvuew.ckpt",
        "SYTKTV_KARAOKE_ANVUEW_DIR",
    ),
    "mel": (
        "MelBandRoformer",
        "becruily/mel-band-roformer-karaoke",
        "mel-band-roformer-karaoke-becruily",
        "config.yaml",
        "mel_band_roformer_karaoke_becruily.ckpt",
        "SYTKTV_KARAOKE_MEL_DIR",
    ),
    "gabox": (
        "BSRoformer",
        "GaboxR67/MelBandRoformers",
        "ab_gabox/bsroformers",
        "karaoke_bs_roformer.yaml",
        "bs_karaoke_gabox_IS.ckpt",
        "SYTKTV_KARAOKE_GABOX_DIR",
    ),
}
# Some Hugging Face repos keep the files in a subdirectory (used when
# downloading weights on first use; the model dir already points there).
_REPO_SUBDIRS = {
    "gabox": "bsroformers",
}
# Downloads are pinned to a reviewed commit of each repo; bump deliberately.
_REVISIONS = {
    "bs": "0d66103c6b79c0dd0e9efd38ca70db7042f6f695",
    "anvuew": "0d4423d42e12cf2ba39ae09171028507b8a2a7be",
    "mel": "93a5634182cd8a291e0c4177505d5761c7e6dfe6",
    "gabox": "7860d31d8cc1c73b46c1cbdc2b497210c97478ae",
}
ENSEMBLE_WEIGHTS = (
    ("anvuew", 0.625),
    ("mel", 0.25),
    ("bs", 0.125),
)


def _active_ensemble_weights():
    """Weights for the separator preset selected in Advanced (or env)."""
    try:
        from backend.services.separator_config import (
            normalize_separator_preset,
            separator_preset_weights,
        )

        preset = normalize_separator_preset(os.getenv("SYTKTV_SEP_PRESET", ""))
        weights = separator_preset_weights(preset)
        if weights:
            return weights
    except Exception:
        pass
    return ENSEMBLE_WEIGHTS


_models = {}
_models_lock = threading.Lock()


def _model_dir(name):
    _cls, _repo, dirname, _conf, _ckpt, env_key = _USABLE[name]
    env = os.getenv(env_key, "").strip()
    if env:
        return env
    root = os.path.dirname(
        os.path.dirname(
            os.path.dirname(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            )
        )
    )
    return os.path.join(root, "data", "preprocess_models", dirname)


def _ensure_weights(name, d):
    _cls, repo, _dirname, conf, ckpt, _env_key = _USABLE[name]
    if os.path.exists(os.path.join(d, conf)) and os.path.exists(
        os.path.join(d, ckpt)
    ):
        return
    root = os.path.dirname(
        os.path.dirname(
            os.path.dirname(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            )
        )
    )
    os.environ.setdefault("HF_HOME", os.path.join(root, "data", "hf_cache"))
    from huggingface_hub import hf_hub_download

    os.makedirs(d, exist_ok=True)
    sub = _REPO_SUBDIRS.get(name, "").strip("/")
    if sub:
        # For repos that keep weights in a subdirectory, download into the
        # parent when our default dir is already named after that subdir so
        # the files land directly in `d` (custom env dirs get files copied
        # into `d` too).
        norm_d = os.path.normpath(d)
        base = (
            os.path.dirname(norm_d)
            if os.path.basename(norm_d).lower() == sub.lower()
            else norm_d
        )
        for fn in (conf, ckpt):
            got = hf_hub_download(
                repo, f"{sub}/{fn}", revision=_REVISIONS[name], local_dir=base
            )
            dst = os.path.join(d, fn)
            if os.path.exists(dst):
                continue
            try:
                os.replace(got, dst)
            except OSError:
                import shutil

                shutil.copy2(got, dst)
    else:
        for fn in (conf, ckpt):
            hf_hub_download(
                repo, fn, revision=_REVISIONS[name], local_dir=d
            )


def _load_config(path):
    """Parse a downloaded model config without allowing code execution.

    The MSST configs need one tag beyond plain YAML: ``!!python/tuple``.
    """
    import yaml

    class ConfigLoader(yaml.SafeLoader):
        pass

    ConfigLoader.add_constructor(
        "tag:yaml.org,2002:python/tuple",
        lambda loader, node: tuple(loader.construct_sequence(node, deep=True)),
    )
    with open(path, encoding="utf-8") as f:
        return yaml.load(f, Loader=ConfigLoader)


def _load_checkpoint(path):
    """Load a downloaded checkpoint as tensors only (no arbitrary pickles)."""
    import torch

    raw = torch.load(path, map_location="cpu", weights_only=True)
    return raw.get("state_dict", raw) if isinstance(raw, dict) else raw


def _load_model(name):
    models = resolve_facade_hook("_models", _models)
    lock = resolve_facade_hook("_models_lock", _models_lock)
    with lock:
        if name in models:
            return models[name]
        import inspect

        import torch

        cls_name, _repo, _dirname, conf, ckpt, _env_key = _USABLE[name]
        if cls_name == "BSRoformer":
            from backend.services.roformer.msst_bs_roformer import BSRoformer as cls
        else:
            from backend.services.roformer.msst_mel_band_roformer import MelBandRoformer as cls

        d = _model_dir(name)
        print(f"[karaoke-sep] checking {name} weights in {d}", flush=True)
        _ensure_weights(name, d)
        print(f"[karaoke-sep] loading {name} weights from {d}", flush=True)
        t_load = time.monotonic()
        cfg = _load_config(os.path.join(d, conf))
        chunk = int((cfg.get("audio") or {}).get("chunk_size") or 352800)
        mc = dict(cfg["model"])
        params = inspect.signature(cls.__init__).parameters
        kwargs = {k: v for k, v in mc.items() if k in params}
        model = cls(**kwargs).eval()
        sd = _load_checkpoint(os.path.join(d, ckpt))
        missing, unexpected = model.load_state_dict(sd, strict=False)
        if missing or unexpected:
            raise RuntimeError(
                f"{name} load mismatch: missing={len(missing)} unexpected={len(unexpected)}"
            )
        device = "cuda" if torch.cuda.is_available() else "cpu"
        model = model.to(device)
        models[name] = (model, device, chunk)
        print(
            f"[karaoke-sep] {name} model ready on {device} "
            f"(chunk {chunk}, {time.monotonic() - t_load:.1f}s)",
            flush=True,
        )
        return models[name]


def _unload_model(name):
    """Drop a cached model and release its GPU/system memory.

    Existing callers that already hold a reference keep using their model;
    the cache entry is removed so the next _load_model(name) loads it fresh.
    """
    models = resolve_facade_hook("_models", _models)
    lock = resolve_facade_hook("_models_lock", _models_lock)
    with lock:
        removed = models.pop(name, None)
    if removed is None:
        return False
    removed = None
    import gc

    gc.collect()
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            try:
                torch.cuda.ipc_collect()
            except Exception:
                pass
    except Exception:
        pass
    print(f"[karaoke-sep] unloaded {name} model from memory", flush=True)
    return True
