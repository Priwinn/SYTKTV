"""Shared audio extraction helper for the ASR stage."""

import os
import shutil
import subprocess


def extract_asr_wav(audio_path, tmp):
    """Extract 44.1 kHz stereo WAV for ASR from video/audio source."""
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    wav = os.path.join(tmp, "asr.wav")
    audio_src = audio_path or os.path.join(tmp, "video.mp4")
    ffmpeg_kwargs = {}
    if os.name == "nt":
        # Extract audio without competing with video/UI playback.
        ffmpeg_kwargs["creationflags"] = getattr(
            subprocess, "IDLE_PRIORITY_CLASS", 0x00000040
        )
    subprocess.run(
        [ffmpeg, "-y", "-v", "error", "-i", audio_src,
         "-vn", "-ar", "44100", "-ac", "2", wav],
        check=True, **ffmpeg_kwargs,
    )
    return wav
