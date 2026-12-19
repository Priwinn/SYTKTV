"""Spotify desktop audio helpers: playback detection, window/URI controls
and speaker output resolution."""

from __future__ import annotations

from typing import Optional

from backend.platform.windows.windowing import (
    _foreground_window,
    _is_spotify_window,
    _pause_spotify_playback,
    _restore_foreground,
    _spotify_window_handles,
    _start_spotify_uri,
)
from backend.services import app_audio


def spotify_external_playing() -> bool:
    """True when Spotify.exe has an active render session on the default
    (speaker) endpoint — i.e. the user/player is busy playing outside our
    cable capture. Best-effort via pycaw; False if unavailable."""
    try:
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            from pycaw.pycaw import AudioUtilities

            for s in AudioUtilities.GetAllSessions():
                proc = getattr(s, "Process", None)
                if proc is None:
                    continue
                try:
                    name = proc.name()
                except Exception:
                    continue
                if (name or "").lower() != "spotify.exe":
                    continue
                try:
                    if int(getattr(s, "State", 0) or 0) == 1:
                        return True
                except Exception:
                    continue
    except Exception:
        pass
    return False


def resolve_speaker_output_index(svv: str | None = None) -> Optional[int]:
    """WASAPI output index for the current system-default speakers.

    Never returns a CABLE device when another WASAPI output is available.
    """
    try:
        import sounddevice as sd
    except Exception:
        return None

    devices = sd.query_devices()
    hostnames = [h["name"] for h in sd.query_hostapis()]
    candidates: list[int] = []
    try:
        endpoint_id = app_audio.current_default_output_id(svv)
        friendly = app_audio.endpoint_friendly_name(endpoint_id)
        if friendly:
            idx = app_audio.match_wasapi_output_index(friendly, devices, hostnames)
            if idx is not None:
                candidates.append(int(idx))
    except Exception:
        pass
    try:
        for api in sd.query_hostapis():
            if api.get("name") == "Windows WASAPI":
                idx = api.get("default_output_device", -1)
                if idx is not None and int(idx) >= 0:
                    candidates.append(int(idx))
    except Exception:
        pass
    # Last resort: first WASAPI render device that is not a cable.
    try:
        for i, d in enumerate(devices):
            if d.get("max_output_channels", 0) <= 0:
                continue
            host = hostnames[d["hostapi"]] if d.get("hostapi") is not None else ""
            if "wasapi" in host.lower() and "cable" not in d.get("name", "").lower():
                candidates.append(int(i))
    except Exception:
        pass
    for idx in candidates:
        try:
            if "cable" not in devices[idx].get("name", "").lower():
                return idx
        except Exception:
            continue
    return candidates[0] if candidates else None


__all__ = [
    "_foreground_window",
    "_is_spotify_window",
    "_pause_spotify_playback",
    "_restore_foreground",
    "_spotify_window_handles",
    "_start_spotify_uri",
    "resolve_speaker_output_index",
    "spotify_external_playing",
]
