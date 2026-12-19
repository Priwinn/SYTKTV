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
Weights download into data/preprocess_models/ on first use. Demucs remains
the fallback in preprocess when separation itself fails.
"""

import os
import threading
import time

import numpy as np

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


def _model_dir(name):
    _cls, _repo, dirname, _conf, _ckpt, env_key = _USABLE[name]
    env = os.getenv(env_key, "").strip()
    if env:
        return env
    root = os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    return os.path.join(root, "data", "preprocess_models", dirname)


def _ensure_weights(name, d):
    _cls, repo, _dirname, conf, ckpt, _env_key = _USABLE[name]
    if os.path.exists(os.path.join(d, conf)) and os.path.exists(
        os.path.join(d, ckpt)
    ):
        return
    root = os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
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
            got = hf_hub_download(repo, f"{sub}/{fn}", local_dir=base)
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
            hf_hub_download(repo, fn, local_dir=d)


def _load_model(name):
    with _models_lock:
        if name in _models:
            return _models[name]
        import inspect

        import torch
        import yaml

        cls_name, _repo, _dirname, conf, ckpt, _env_key = _USABLE[name]
        if cls_name == "BSRoformer":
            from backend.services.roformer.msst_bs_roformer import BSRoformer as cls
        else:
            from backend.services.roformer.msst_mel_band_roformer import MelBandRoformer as cls

        d = _model_dir(name)
        _ensure_weights(name, d)
        print(f"[karaoke-sep] loading {name} weights from {d}", flush=True)
        with open(os.path.join(d, conf), encoding="utf-8") as f:
            cfg = yaml.load(f, Loader=yaml.UnsafeLoader)
        chunk = int((cfg.get("audio") or {}).get("chunk_size") or 352800)
        mc = dict(cfg["model"])
        params = inspect.signature(cls.__init__).parameters
        kwargs = {k: v for k, v in mc.items() if k in params}
        model = cls(**kwargs).eval()
        raw = torch.load(
            os.path.join(d, ckpt),
            map_location="cpu", weights_only=False,
        )
        sd = raw.get("state_dict", raw) if isinstance(raw, dict) else raw
        missing, unexpected = model.load_state_dict(sd, strict=False)
        if missing or unexpected:
            raise RuntimeError(
                f"{name} load mismatch: missing={len(missing)} unexpected={len(unexpected)}"
            )
        device = "cuda" if torch.cuda.is_available() else "cpu"
        model = model.to(device)
        _models[name] = (model, device, chunk)
        print(
            f"[karaoke-sep] {name} model ready on {device} (chunk {chunk})",
            flush=True,
        )
        return _models[name]


def _lead_for_model(audio, model, device, win, batch_size=1):
    """Chunked inference (50% overlap, cosine crossfade) -> lead [2, n].
    batch_size > 1 groups that many windows into one model forward pass
    (GPU throughput; CPU->GPU input transfer per batch)."""
    import torch

    ch = audio.shape[0]
    n = audio.shape[1]
    hop = max(1, win // 2)
    starts = []
    for _start in range(0, max(1, n), hop):
        starts.append(_start)
        if _start + min(win, n - _start) >= n:
            break
    acc = np.zeros((ch, n), dtype=np.float64)
    wsum = np.zeros(n, dtype=np.float64)
    ov = win - hop

    def _forward(group):
        segs, lens = [], []
        for start in group:
            seg = audio[:, start:start + win]
            sl = seg.shape[1]
            lens.append(sl)
            if sl < win:
                seg = np.pad(seg, ((0, 0), (0, win - sl)))
            segs.append(seg)
        tensor = torch.from_numpy(np.ascontiguousarray(np.stack(segs))).to(device)
        with torch.no_grad(), torch.autocast(
            "cuda", dtype=torch.float16, enabled=(device == "cuda")
        ):
            out = model(tensor)
        if isinstance(out, (tuple, list)):
            out = out[0]
        arr = out.float().cpu().numpy()  # [B, nstems, ch, T]
        if arr.ndim == 4:
            return arr[:, 0], lens  # [B, ch, T], stem 0 = vocals
        if arr.ndim == 3:
            return arr, lens  # [B, ch, T] (single-stem squeezed)
        return arr[None], lens

    def _accum(start, lead_seg, seg_len):
        w = np.ones(seg_len, dtype=np.float64)
        if start > 0:
            r = min(ov, seg_len)
            w[:r] *= 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, r))
        if start + seg_len < n:
            r = min(ov, seg_len)
            w[-r:] *= 0.5 - 0.5 * np.cos(np.linspace(np.pi, 0, r))
        acc[:, start:start + seg_len] += lead_seg * w
        wsum[start:start + seg_len] += w

    bsz = max(1, int(batch_size or 1))
    for b0 in range(0, len(starts), bsz):
        group = starts[b0:b0 + bsz]
        _wait_for_live_idle()
        try:
            stems, lens = _forward(group)
            for j, start in enumerate(group):
                _accum(start, stems[j][:, :lens[j]], lens[j])
        except RuntimeError as exc:
            if bsz > 1 and "out of memory" in str(exc).lower():
                try:
                    torch.cuda.empty_cache()
                except Exception:
                    pass
                print(f"[karaoke-sep] batch OOM (size {len(group)}); retrying one-by-one", flush=True)
                for start in group:
                    _wait_for_live_idle()
                    stems, lens = _forward([start])
                    _accum(start, stems[0][:, :lens[0]], lens[0])
            else:
                raise
    ok = wsum > 1e-6
    acc[:, ok] /= wsum[ok]
    return acc


def separate_file(wav_path, out_lead_path, out_inst_path, parallel=True, batch_size=1):
    """Separate a 44.1kHz stereo wav into lead vocals + instrumental
    (backing vocals kept in the instrumental) using the selected separator
    preset (default: weighted anvuew/mel/bs ensemble). Serialized through
    the process-wide single GPU queue so Spotify/YouTube workers never run
    model inference concurrently."""
    from backend.services.gpu_queue import gpu_slot

    with gpu_slot("sep"):
        return _separate_file_impl(
            wav_path, out_lead_path, out_inst_path,
            parallel=parallel, batch_size=batch_size,
        )


def _separate_file_impl(wav_path, out_lead_path, out_inst_path, parallel=True, batch_size=1):
    import soundfile as sf

    data, sr = sf.read(wav_path, always_2d=True, dtype="float32")
    if sr != 44100:
        raise ValueError(f"karaoke separator expects 44100 Hz, got {sr}")
    audio = data.T.copy()
    if audio.shape[0] == 1:
        audio = np.repeat(audio, 2, axis=0)
    audio = audio[:2]
    n = audio.shape[1]

    # Load all member models up front (sequential; cached across calls).
    # Wait for live VR idle first so lazy weight loading / CUDA transfer
    # doesn't stall a live hop either.
    _wait_for_live_idle()
    members = []
    errors = []
    for name, weight in _active_ensemble_weights():
        try:
            model, device, win = _load_model(name)
            members.append((name, weight, model, device, win))
        except Exception as e:
            errors.append((name, e))
            print(f"[karaoke-sep] {name} unavailable ({e}); continuing without it", flush=True)
    if not members:
        raise RuntimeError(f"all karaoke ensemble members failed: {errors}")

    try:
        import torch

        use_parallel = bool(parallel) and bool(torch.cuda.is_available()) and len(members) > 1
    except Exception:
        use_parallel = False

    results = {}
    if use_parallel:
        def _worker(name, weight, model, device, win):
            try:
                results[name] = _lead_for_model(audio, model, device, win, batch_size=batch_size)
            except Exception as e:
                results[name] = e

        threads = []
        for name, weight, model, device, win in members:
            t = threading.Thread(
                target=_worker, args=(name, weight, model, device, win),
                daemon=True, name=f"karaoke-sep-{name}",
            )
            threads.append(t)
            t.start()
        for t in threads:
            t.join()
    else:
        for name, weight, model, device, win in members:
            try:
                results[name] = _lead_for_model(audio, model, device, win, batch_size=batch_size)
            except Exception as e:
                results[name] = e

    lead_acc = np.zeros((audio.shape[0], n), dtype=np.float64)
    wsum = 0.0
    for name, weight, *_rest in members:
        r = results.get(name)
        if isinstance(r, Exception) or r is None:
            print(f"[karaoke-sep] {name} inference failed ({r}); continuing without it", flush=True)
            continue
        lead_acc += weight * r
        wsum += weight
    if wsum <= 0:
        raise RuntimeError("all karaoke ensemble members failed during inference")
    lead_acc /= wsum
    inst_acc = audio.astype(np.float64) - lead_acc
    # Float32 WAV: the residual instrumental can exceed +-1.0 where the
    # mix peaks at full scale with negative lead, and PCM_16 would clip it
    # (breaking lead + inst == mix). Float keeps the reconstruction exact.
    sf.write(out_lead_path, lead_acc.T.astype(np.float32), sr, subtype="FLOAT")
    sf.write(out_inst_path, inst_acc.T.astype(np.float32), sr, subtype="FLOAT")


class KaraokeStreamSeparator:
    """Streaming live separator around the karaoke `bs` model (replaces
    Demucs in the live VR path). Same center-emit streaming protocol as
    the old DemucsVocalsInstSeparator:
    - harness blocks are hop-sized at 48 kHz (1.0 s window / 0.25 s hop),
    - a full window is resampled 48k -> 44.1k for the model,
    - the model's lead stem is resampled back to 48 kHz,
    - instrumental = mix - lead (exact unity reconstruction),
    - only the center hop is emitted; first window prepends half-gain
      raw filler so the output timeline starts at input sample 0."""

    def __init__(self, model_name="bs", samplerate=48000, window_sec=1.0, hop_sec=0.25):
        self.model_name = model_name
        self.samplerate = int(samplerate)
        self.window_sec = float(window_sec)
        self.hop_sec = float(hop_sec)
        self.model, self.device, self._chunk = _load_model(model_name)
        self._hop_samples = int(round(self.hop_sec * self.samplerate))
        self._window_samples = int(round(self.window_sec * self.samplerate))
        self._in_buf = np.empty((0, 2), dtype=np.float32)
        self._out_buf_v = np.empty((0, 2), dtype=np.float32)
        self._out_buf_i = np.empty((0, 2), dtype=np.float32)
        self._primed = False

    def reset_stream(self) -> None:
        self._in_buf = np.empty((0, 2), dtype=np.float32)
        self._out_buf_v = np.empty((0, 2), dtype=np.float32)
        self._out_buf_i = np.empty((0, 2), dtype=np.float32)
        self._primed = False

    def separate(self, block):
        # Mark both before and after each hop: the start mark stops
        # background work while inference runs; the end mark keeps the
        # grace window fresh even if a cold hop took a while.
        _mark_live_activity()
        try:
            return self._separate(block)
        finally:
            _mark_live_activity()

    def _separate(self, block):
        if block.ndim != 2:
            raise RuntimeError(f"Expected 2D block [samples, channels], got shape {block.shape}")
        if self._hop_samples and self._window_samples and len(block) == self._hop_samples:
            if len(self._in_buf):
                self._in_buf = np.concatenate([self._in_buf, block])
            else:
                self._in_buf = np.array(block, copy=True)
            hop = self._hop_samples
            while len(self._in_buf) >= self._window_samples:
                window = self._in_buf[: self._window_samples]
                vocals, instrumental = self._separate_window(window)
                start = (self._window_samples - hop) // 2
                center_v = vocals[start:start + hop]
                center_i = instrumental[start:start + hop]
                if not self._primed:
                    filler = window[:start].astype(np.float32) * 0.5
                    self._out_buf_v = np.concatenate([filler, center_v])
                    self._out_buf_i = np.concatenate([filler.copy(), center_i])
                    self._primed = True
                else:
                    self._out_buf_v = np.concatenate([self._out_buf_v, center_v])
                    self._out_buf_i = np.concatenate([self._out_buf_i, center_i])
                self._in_buf = self._in_buf[hop:]
            if len(self._out_buf_v) >= hop:
                out_v = np.array(self._out_buf_v[:hop], copy=True)
                out_i = np.array(self._out_buf_i[:hop], copy=True)
                self._out_buf_v = self._out_buf_v[hop:]
                self._out_buf_i = self._out_buf_i[hop:]
                return out_v, out_i
            zeros = np.zeros((hop, block.shape[1]), dtype=np.float32)
            return zeros, zeros.copy()
        return self._separate_window(block)

    def _separate_window(self, window):
        import torch
        from scipy.signal import resample_poly

        x = np.asarray(window, dtype=np.float32)  # [n, 2] at self.samplerate
        n = x.shape[0]
        if self.samplerate != 44100:
            from math import gcd

            g = gcd(44100, self.samplerate)
            up_in, down_in = 44100 // g, self.samplerate // g
            x44 = resample_poly(x.astype(np.float64), up_in, down_in, axis=0).astype(np.float32)
        else:
            x44 = x
        t = torch.from_numpy(np.ascontiguousarray(x44.T))[None].to(self.device)
        with torch.no_grad(), torch.autocast(
            "cuda", dtype=torch.float16, enabled=(self.device == "cuda")
        ):
            out = self.model(t)
        if isinstance(out, (tuple, list)):
            out = out[0]
        arr = out.float().cpu().numpy()  # [1, nstems, ch, T]
        if arr.ndim == 4:
            stem = arr[0, 0]  # [ch, T]
        elif arr.ndim == 3:
            stem = arr[0]  # [ch, T]
        else:
            stem = arr
        lead44 = stem.T.astype(np.float32)  # [T, 2]
        T = x44.shape[0]
        if lead44.shape[0] < T:
            lead44 = np.pad(lead44, ((0, T - lead44.shape[0]), (0, 0)))
        elif lead44.shape[0] > T:
            lead44 = lead44[:T]
        if self.samplerate != 44100:
            from math import gcd

            g = gcd(44100, self.samplerate)
            up_out, down_out = self.samplerate // g, 44100 // g
            lead = resample_poly(lead44.astype(np.float64), up_out, down_out, axis=0).astype(np.float32)
        else:
            lead = lead44
        if lead.shape[0] < n:
            lead = np.pad(lead, ((0, n - lead.shape[0]), (0, 0)))
        elif lead.shape[0] > n:
            lead = lead[:n]
        inst = (x - lead).astype(np.float32)
        return lead.astype(np.float32), inst
