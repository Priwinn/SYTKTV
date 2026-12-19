"""Stem separation, trackside peak helpers, and separator fallback."""

import os
import shutil
import subprocess


def _peak_of_mix(vocals_path, inst_path):
    """Peak amplitude of the full mix (vocals + instrumental at unity)."""
    try:
        import soundfile as sf

        voc, _sr1 = sf.read(vocals_path, always_2d=True, dtype="float32")
        inst, _sr2 = sf.read(inst_path, always_2d=True, dtype="float32")
        n = min(len(voc), len(inst))
        if n == 0:
            return None
        return float(abs(voc[:n] + inst[:n]).max())
    except Exception:
        return None


class StemsMixin:
    """Stem separation method mixed into PreprocessManager."""

    def _make_stems(self, tmp):
        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        video = os.path.join(tmp, "video.mp4")
        wav = os.path.join(tmp, "audio.wav")
        subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-i", video, "-vn",
             "-ar", "44100", "-ac", "2", wav],
            check=True,
        )
        # Primary: karaoke RoFormer (lead vs instrumental+backing).
        # Fallback: Demucs 4-stem sum (existing behavior).
        try:
            from backend.services.karaoke_sep import separate_file

            separate_file(
                wav,
                os.path.join(tmp, "vocals.wav"),
                os.path.join(tmp, "instrumental.wav"),
                parallel=getattr(self, "sep_parallel", True),
                batch_size=getattr(self, "sep_batch", 1),
            )
            print("[preprocess] karaoke separation ok", flush=True)
            try:
                os.remove(wav)
            except Exception:
                pass
            return
        except Exception as e:
            print(f"[preprocess] karaoke separator failed ({e}); falling back to Demucs", flush=True)
        import torch
        import soundfile as sf
        from demucs.pretrained import get_model
        from demucs.apply import apply_model
        from backend.services.gpu_queue import gpu_slot

        try:
            from backend.services.karaoke_sep import _wait_for_live_idle

            _wait_for_live_idle()
        except Exception:
            pass
        with gpu_slot("demucs-fallback"):
            if self._demucs_model is None:
                self._demucs_model = get_model("htdemucs").eval()
            model = self._demucs_model
            device = "cuda" if torch.cuda.is_available() else "cpu"
            model = model.to(device)
            data, sr = sf.read(wav, always_2d=True)
            audio = torch.from_numpy(data.T.copy()).float()
            if audio.shape[0] == 1:
                audio = audio.repeat(2, 1)
            audio = audio[:2]
            with torch.no_grad():
                stems = apply_model(
                    model, audio[None].to(device), device=device, progress=False
                )[0].cpu()
            vi = model.sources.index("vocals")
            inst = sum(stems[i] for i in range(len(model.sources)) if i != vi)
            sf.write(os.path.join(tmp, "vocals.wav"), stems[vi].numpy().T, sr)
            sf.write(os.path.join(tmp, "instrumental.wav"), inst.numpy().T, sr)
        try:
            os.remove(wav)
        except Exception:
            pass
