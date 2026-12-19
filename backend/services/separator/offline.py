"""Offline karaoke separation using the selected ensemble preset."""

import threading

import numpy as np

from ._compat import resolve_facade_hook
from .coordination import _wait_for_live_idle
from .weights import _active_ensemble_weights, _load_model


def _lead_for_model(audio, model, device, win, batch_size=1):
    """Chunked inference (50% overlap, cosine crossfade) -> lead [2, n].
    batch_size > 1 groups that many windows into one model forward pass
    (GPU throughput; CPU->GPU input transfer per batch)."""
    import torch

    wait_for_live_idle = resolve_facade_hook("_wait_for_live_idle", _wait_for_live_idle)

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
        wait_for_live_idle()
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
                    wait_for_live_idle()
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
        impl = resolve_facade_hook("_separate_file_impl", _separate_file_impl)
        return impl(
            wav_path, out_lead_path, out_inst_path,
            parallel=parallel, batch_size=batch_size,
        )


def _separate_file_impl(wav_path, out_lead_path, out_inst_path, parallel=True, batch_size=1):
    import soundfile as sf

    wait_for_live_idle = resolve_facade_hook("_wait_for_live_idle", _wait_for_live_idle)
    active_ensemble_weights = resolve_facade_hook(
        "_active_ensemble_weights", _active_ensemble_weights
    )
    load_model = resolve_facade_hook("_load_model", _load_model)
    lead_for_model = resolve_facade_hook("_lead_for_model", _lead_for_model)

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
    wait_for_live_idle()
    members = []
    errors = []
    for name, weight in active_ensemble_weights():
        try:
            model, device, win = load_model(name)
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
                results[name] = lead_for_model(audio, model, device, win, batch_size=batch_size)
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
                results[name] = lead_for_model(audio, model, device, win, batch_size=batch_size)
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
