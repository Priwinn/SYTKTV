"""Karaoke lead-vocal separation (Mel-Band RoFormer Duality/KARA2 student).

Outputs a lead-vocal stem and an instrumental stem that keeps backing
vocals — the pairing our two-bus voice-mix playback expects.

Weights: musetric/mel-band-roformer-duality-kara2-student (Apache-2.0),
downloaded on first use into data/preprocess_models/.
Model code: vendored in backend/services/roformer/ from musetric/lab
(MIT License, Copyright (c) 2025 Vladlen Popelenkov).
"""

import os
import threading

import numpy as np

_REPO_ID = "musetric/mel-band-roformer-duality-kara2-student"
_MODEL_DIR_NAME = "mel-band-roformer-duality-kara2-student"
_lock = threading.Lock()
_model = None
_model_device = None


def _model_dir():
    env = os.getenv("SYTKTV_KARAOKE_MODEL_DIR", "").strip()
    if env:
        return env
    root = os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    return os.path.join(root, "data", "preprocess_models", _MODEL_DIR_NAME)


def _ensure_weights(d):
    if os.path.exists(os.path.join(d, "config.yaml")) and os.path.exists(
        os.path.join(d, "model.safetensors")
    ):
        return
    from huggingface_hub import hf_hub_download

    os.makedirs(d, exist_ok=True)
    for fn in ("config.yaml", "model.safetensors"):
        hf_hub_download(_REPO_ID, fn, local_dir=d)


def _load_model():
    global _model, _model_device
    with _lock:
        if _model is not None:
            return _model, _model_device
        import torch
        import yaml
        from safetensors.torch import load_file

        from backend.services.roformer.lead_backing_roformer import (
            LeadBackingRoformer,
        )

        d = _model_dir()
        _ensure_weights(d)
        print(f"[karaoke-sep] loading weights from {d}", flush=True)
        with open(os.path.join(d, "config.yaml"), encoding="utf-8") as f:
            cfg = yaml.safe_load(f)
        mc = dict(cfg["model"])
        hidden = mc.pop("split_hidden", 768)
        model = LeadBackingRoformer(**mc, split_hidden=hidden).eval()
        missing, unexpected = model.load_state_dict(
            load_file(os.path.join(d, "model.safetensors")), strict=False
        )
        if unexpected:
            raise RuntimeError(f"unexpected weights: {unexpected[:5]}")
        non_split_missing = [
            k for k in missing if not k.startswith("split_estimator.")
        ]
        if non_split_missing:
            raise RuntimeError(f"missing weights: {non_split_missing[:5]}")
        if missing:
            print("[karaoke-sep] split_estimator missing; random-init (upstream behavior)", flush=True)
            gen = torch.Generator().manual_seed(0)
            with torch.no_grad():
                for param in model.split_estimator.parameters():
                    param.copy_(torch.randn(param.shape, generator=gen) * 0.02)
        _model_device = "cuda" if torch.cuda.is_available() else "cpu"
        _model = model.to(_model_device)
        print(f"[karaoke-sep] model ready on {_model_device}", flush=True)
        return _model, _model_device


def separate_file(wav_path, out_lead_path, out_inst_path):
    """Separate a 44.1kHz stereo wav into lead vocals + instrumental
    (backing vocals kept in the instrumental). Raises on failure."""
    import soundfile as sf
    import torch

    model, device = _load_model()
    data, sr = sf.read(wav_path, always_2d=True, dtype="float32")
    if sr != 44100:
        raise ValueError(f"karaoke separator expects 44100 Hz, got {sr}")
    audio = data.T.copy()
    if audio.shape[0] == 1:
        audio = np.repeat(audio, 2, axis=0)
    audio = audio[:2]
    n = audio.shape[1]
    win = 485100  # 11s at 44100 (config chunk_size)
    overlap = 3 * sr
    hop = win - overlap
    lead_acc = np.zeros((2, n), dtype=np.float64)
    inst_acc = np.zeros((2, n), dtype=np.float64)
    wsum = np.zeros(n, dtype=np.float64)
    masks_dtype = torch.float16 if device == "cuda" else None
    starts = list(range(0, max(1, n), hop)) or [0]
    for start in starts:
        seg = audio[:, start:start + win]
        seg_len = seg.shape[1]
        if seg_len < win:
            seg = np.pad(seg, ((0, 0), (0, win - seg_len)))
        tensor = torch.from_numpy(np.ascontiguousarray(seg))[None].to(device)
        with torch.no_grad():
            stems = model.separate(tensor, masks_dtype=masks_dtype)
        lead = stems["lead"][0].cpu().numpy()[:, :seg_len]
        inst = stems["instrumental"][0].cpu().numpy()[:, :seg_len]
        # Raised-cosine weights over the overlap regions.
        w = np.ones(seg_len, dtype=np.float64)
        if start > 0:
            r = min(overlap, seg_len)
            w[:r] *= 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, r))
        if start + seg_len < n:
            r = min(overlap, seg_len)
            w[-r:] *= 0.5 - 0.5 * np.cos(np.linspace(np.pi, 0, r))
        lead_acc[:, start:start + seg_len] += lead * w
        inst_acc[:, start:start + seg_len] += inst * w
        wsum[start:start + seg_len] += w
    ok = wsum > 1e-6
    lead_acc[:, ok] /= wsum[ok]
    inst_acc[:, ok] /= wsum[ok]
    sf.write(out_lead_path, lead_acc.T.astype(np.float32), sr)
    sf.write(out_inst_path, inst_acc.T.astype(np.float32), sr)
