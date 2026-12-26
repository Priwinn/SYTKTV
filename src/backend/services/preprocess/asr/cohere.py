"""Cohere ASR model loading and chunked row transcription."""

import time

from .. import common


def is_downloaded(mid, hf_hub):
    """True when the model is in the local cache, so loading won't fetch it."""
    from huggingface_hub import try_to_load_from_cache

    return isinstance(
        try_to_load_from_cache(mid, "config.json", cache_dir=hf_hub), str
    )


def release_cohere_model(mgr):
    """Drop the cached Cohere model on mgr and free its GPU memory."""
    mgr._cohere_model = None
    mgr._cohere_processor = None
    mgr._cohere_model_id = None
    try:
        import torch

        torch.cuda.empty_cache()
    except Exception:
        pass


def ensure_cohere_model(mgr, mid, torch, hf_hub, model_cls, processor_cls):
    """Load/switch the cached Cohere model on mgr and return (model, proc)."""
    if mgr._cohere_model is None or getattr(mgr, "_cohere_model_id", None) != mid:
        if mgr._cohere_model is not None:
            # Release the previous Cohere variant before loading
            # the newly selected one (Advanced > ASR Model).
            release_cohere_model(mgr)
        print(f"[preprocess] loading Cohere model {mid} (first run downloads weights)", flush=True)
        mgr._cohere_processor = processor_cls.from_pretrained(
            mid, cache_dir=hf_hub
        )
        mgr._cohere_model = model_cls.from_pretrained(
            mid, torch_dtype=torch.bfloat16, cache_dir=hf_hub
        ).eval()
        mgr._cohere_model_id = mid
    return mgr._cohere_model, mgr._cohere_processor


def transcribe_rows(model, proc, raw_inputs, device, dtype, pause_sec=None):
    """Run Cohere generate one audio chunk at a time, with a short pause
    between chunks. Processing all chunks as one big GPU batch can briefly
    starve mpv/audio rendering and stutter processed-video playback."""
    import torch

    def _to_device(value):
        if torch.is_tensor(value):
            if value.is_floating_point():
                return value.to(device=device, dtype=dtype)
            return value.to(device=device)
        return value

    chunk_index = list(raw_inputs.get("audio_chunk_index") or [(0, None)])
    num_rows = len(chunk_index)
    try:
        hop = (
            float(proc.feature_extractor.hop_length)
            / float(proc.feature_extractor.sampling_rate)
        )
        durations = (
            raw_inputs["attention_mask"].detach().cpu().double().sum(-1) * hop
        ).tolist()
    except Exception:
        durations = []
    if pause_sec is None:
        pause_sec = common.facade()._COHERE_CHUNK_PAUSE_SEC
    words = []
    offset = 0.0
    for row in range(num_rows):
        markers = [chunk_index[row]]
        row_inputs = {}
        for key, value in raw_inputs.items():
            if key == "audio_chunk_index":
                continue
            if torch.is_tensor(value) and value.ndim > 0 and int(value.shape[0]) == num_rows:
                row_inputs[key] = _to_device(value[row:row + 1])
            else:
                row_inputs[key] = _to_device(value)
        try:
            from backend.services.karaoke_sep import _wait_for_live_idle

            _wait_for_live_idle()
        except Exception:
            pass
        with torch.inference_mode():
            out = model.generate(**row_inputs, return_alignment_logits=True)
        seqs = out.sequences if hasattr(out, "sequences") else out
        texts = proc.decode(
            seqs, skip_special_tokens=True, audio_chunk_index=markers,
        )
        aligned = proc.align_word_timestamps(
            texts, out.alignment_logits, row_inputs["attention_mask"],
            language=None, audio_chunk_index=markers,
        )
        item = aligned[0] if isinstance(aligned, list) else aligned
        for chunk in item.get("chunks", []):
            if chunk.get("text", "").strip():
                words.append({
                    "text": chunk["text"],
                    "start": round(offset + float(chunk["timestamp"][0]), 3),
                    "end": round(offset + float(chunk["timestamp"][1]), 3),
                })
        if row < len(durations):
            offset += float(durations[row])
        del out, seqs, aligned, item, row_inputs
        if row + 1 < num_rows:
            try:
                if str(device).startswith("cuda") and torch.cuda.is_available():
                    torch.cuda.synchronize()
            except Exception:
                pass
            if pause_sec > 0:
                time.sleep(float(pause_sec))
    return words
