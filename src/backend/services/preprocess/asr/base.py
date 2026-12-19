"""Shared audio extraction helper for the ASR stage."""

import os
import shutil
import subprocess


def extract_asr_wav(audio_path, tmp):
    """Extract 48 kHz stereo WAV for ASR from video/audio source.

    Gemini Transcribe 1 corrupts timing on 44.1 kHz stereo WAV uploads
    (collapsed word runs and duplicated tokens); 48 kHz matches the source
    video/audio rate and transcribes cleanly.
    """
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
         "-vn", "-ar", "48000", "-ac", "2", wav],
        check=True, **ffmpeg_kwargs,
    )
    return wav
