"""Stem separation, trackside peak helpers, and separator orchestration."""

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

    def _make_stems(self, tmp, progress_cb=None):
        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        video = os.path.join(tmp, "video.mp4")
        wav = os.path.join(tmp, "audio.wav")
        subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-i", video, "-vn",
             "-ar", "44100", "-ac", "2", wav],
            check=True,
        )
        try:
            from backend.services.karaoke_sep import separate_file

            separate_file(
                wav,
                os.path.join(tmp, "vocals.wav"),
                os.path.join(tmp, "instrumental.wav"),
                parallel=getattr(self, "sep_parallel", True),
                batch_size=getattr(self, "sep_batch", 1),
                progress_cb=progress_cb,
            )
            print("[preprocess] karaoke separation ok", flush=True)
        finally:
            try:
                os.remove(wav)
            except Exception:
                pass
