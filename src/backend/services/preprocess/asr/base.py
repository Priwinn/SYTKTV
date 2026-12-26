"""Shared audio extraction helper for the ASR stage."""

import os
import shutil
import subprocess
import wave


def wav_seconds(path):
    """Length of a PCM WAV file in seconds."""
    with wave.open(path, "rb") as wav:
        return wav.getnframes() / float(wav.getframerate())


def extract_asr_wav(audio_path, tmp, rate=48000):
    """Extract a stereo WAV for ASR from video/audio source.

    Avoid 44.1 kHz for Gemini Transcribe 1: it corrupts timing on those
    uploads (collapsed word runs and duplicated tokens).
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
         "-vn", "-ar", str(rate), "-ac", "2", wav],
        check=True, **ffmpeg_kwargs,
    )
    return wav
