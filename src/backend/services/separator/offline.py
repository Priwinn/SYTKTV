"""Offline karaoke separation using the selected ensemble preset."""

import os
import threading
import time

import numpy as np

from ._compat import resolve_facade_hook
from .coordination import _wait_for_live_idle
from .weights import _active_ensemble_weights, _load_model


def _fmt_secs(seconds):
    seconds = max(0.0, float(seconds))
    if seconds < 60.0:
        return f"{seconds:.1f}s"
    whole = int(round(seconds))
    minutes, secs = divmod(whole, 60)
    if minutes < 60:
        return f"{minutes}m{secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m{secs:02d}s"


def _lead_for_model(audio, model, device, win, batch_size=1, name="", progress_cb=None):
    """Chunked inference (50% overlap, cosine crossfade) -> lead [2, n].
    batch_size > 1 groups that many windows into one model forward pass
    (GPU throughput; CPU->GPU input transfer per batch). progress_cb(fraction)
    is called after each batch/window group completes."""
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
    label = name or "model"
    total = len(starts)
    t_start = time.monotonic()
    print(
        f"[karaoke-sep] {label}: starting inference on {total} windows "
        f"(chunk {win} samples, batch {bsz}, audio {n / 44100.0:.1f}s)",
        flush=True,
    )

    def _report_progress(done_count):
        if progress_cb is None:
            return
        try:
            progress_cb(done_count / float(max(1, total)))
        except Exception:
            pass

    done = 0
    for b0 in range(0, total, bsz):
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
                print(
                    f"[karaoke-sep] {label}: batch OOM (size {len(group)}); "
                    f"retrying one-by-one",
                    flush=True,
                )
                for start in group:
                    wait_for_live_idle()
                    stems, lens = _forward([start])
                    _accum(start, stems[0][:, :lens[0]], lens[0])
            else:
                raise
        done += len(group)
        elapsed = time.monotonic() - t_start
        pct = 100.0 * done / total
        eta = elapsed / done * (total - done) if done else 0.0
        print(
            f"[karaoke-sep] {label}: {done}/{total} windows ({pct:.0f}%) "
            f"elapsed {_fmt_secs(elapsed)}, ETA {_fmt_secs(eta)}",
            flush=True,
        )
        _report_progress(done)
    ok = wsum > 1e-6
    acc[:, ok] /= wsum[ok]
    print(
        f"[karaoke-sep] {label}: inference done in {_fmt_secs(time.monotonic() - t_start)}",
        flush=True,
    )
    return acc


def separate_file(wav_path, out_lead_path, out_inst_path, parallel=True, batch_size=1,
                  progress_cb=None):
    """Separate a 44.1kHz stereo wav into lead vocals + instrumental
    (backing vocals kept in the instrumental) using the selected separator
    preset (default: weighted anvuew/mel/bs ensemble). Serialized through
    the process-wide single GPU queue so Spotify/YouTube workers never run
    model inference concurrently. progress_cb(fraction) receives overall
    0..1 inference progress after each processed batch."""
    from backend.services.gpu_queue import gpu_queue, gpu_slot

    status = gpu_queue().status()
    waited = bool(status.get("busy") or status.get("queue"))
    t_wait = time.monotonic()
    if waited:
        print(
            f"[karaoke-sep] waiting for GPU slot (in use by "
            f"{status.get('current') or 'unknown'}, queued {len(status.get('queue') or [])})",
            flush=True,
        )
    with gpu_slot("sep"):
        if waited:
            print(
                f"[karaoke-sep] acquired GPU slot after "
                f"{_fmt_secs(time.monotonic() - t_wait)}",
                flush=True,
            )
        impl = resolve_facade_hook("_separate_file_impl", _separate_file_impl)
        return impl(
            wav_path, out_lead_path, out_inst_path,
            parallel=parallel, batch_size=batch_size, progress_cb=progress_cb,
        )


def _separate_file_impl(wav_path, out_lead_path, out_inst_path, parallel=True, batch_size=1,
                        progress_cb=None):
    import soundfile as sf

    wait_for_live_idle = resolve_facade_hook("_wait_for_live_idle", _wait_for_live_idle)
    active_ensemble_weights = resolve_facade_hook(
        "_active_ensemble_weights", _active_ensemble_weights
    )
    load_model = resolve_facade_hook("_load_model", _load_model)
    lead_for_model = resolve_facade_hook("_lead_for_model", _lead_for_model)

    t_all = time.monotonic()
    data, sr = sf.read(wav_path, always_2d=True, dtype="float32")
    if sr != 44100:
        raise ValueError(f"karaoke separator expects 44100 Hz, got {sr}")
    audio = data.T.copy()
    if audio.shape[0] == 1:
        audio = np.repeat(audio, 2, axis=0)
    audio = audio[:2]
    n = audio.shape[1]
    print(
        f"[karaoke-sep] separator start: {n / sr:.1f}s audio, {sr} Hz, "
        f"{audio.shape[0]} ch, parallel={bool(parallel)}, batch={batch_size}",
        flush=True,
    )

    # Load all member models up front (sequential; cached across calls).
    # Wait for live VR idle first so lazy weight loading / CUDA transfer
    # doesn't stall a live hop either.
    wait_for_live_idle()
    members = []
    errors = []
    weights = list(active_ensemble_weights())
    for idx, (name, weight) in enumerate(weights, 1):
        try:
            print(
                f"[karaoke-sep] preparing model {idx}/{len(weights)}: {name} "
                f"(weight {weight:g})",
                flush=True,
            )
            t_model = time.monotonic()
            model, device, win = load_model(name)
            members.append((name, weight, model, device, win))
            print(
                f"[karaoke-sep] model {idx}/{len(weights)} ready: {name} "
                f"in {_fmt_secs(time.monotonic() - t_model)}",
                flush=True,
            )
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
    if bool(parallel) and len(members) <= 1:
        print(
            "[karaoke-sep] only one model selected; parallel has no effect, "
            "running sequentially",
            flush=True,
        )
    print(
        f"[karaoke-sep] inference setup: {len(members)} model(s) "
        f"({'parallel' if use_parallel else 'sequential'}), batch={batch_size}",
        flush=True,
    )

    progress_lock = threading.Lock()
    member_progress = {name: 0.0 for name, *_ in members}

    def _emit_progress(frac):
        if progress_cb is None:
            return
        try:
            progress_cb(max(0.0, min(1.0, float(frac))))
        except Exception:
            pass

    def _member_progress(name, frac):
        if progress_cb is None:
            return
        with progress_lock:
            try:
                value = max(0.0, min(1.0, float(frac)))
            except Exception:
                return
            if value < member_progress.get(name, 0.0):
                value = member_progress.get(name, 0.0)
            member_progress[name] = value
            overall = sum(member_progress.values()) / max(1, len(member_progress))
        _emit_progress(overall)

    _emit_progress(0.0)
    results = {}
    if use_parallel:
        def _worker(name, weight, model, device, win):
            try:
                print(f"[karaoke-sep] {name}: worker started", flush=True)
                cb = (lambda frac, _n=name: _member_progress(_n, frac)) if progress_cb else None
                results[name] = lead_for_model(
                    audio, model, device, win, batch_size=batch_size, name=name,
                    progress_cb=cb,
                )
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
                print(f"[karaoke-sep] {name}: worker started", flush=True)
                cb = (lambda frac, _n=name: _member_progress(_n, frac)) if progress_cb else None
                results[name] = lead_for_model(
                    audio, model, device, win, batch_size=batch_size, name=name,
                    progress_cb=cb,
                )
            except Exception as e:
                results[name] = e
    _emit_progress(1.0)

    print(
        f"[karaoke-sep] combining stems (weights: "
        f"{', '.join(f'{nm}={wt:g}' for nm, wt, *_ in members)})",
        flush=True,
    )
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
    print(
        f"[karaoke-sep] separator done in {_fmt_secs(time.monotonic() - t_all)} "
        f"-> {os.path.basename(out_lead_path)}, {os.path.basename(out_inst_path)}",
        flush=True,
    )
