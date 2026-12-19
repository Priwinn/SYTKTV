"""Windows system output volume helpers (via pycaw)."""

from __future__ import annotations


def _system_endpoint_volume():
    """Return the default Windows render endpoint's IAudioEndpointVolume."""
    from pycaw.pycaw import AudioUtilities

    return AudioUtilities.GetSpeakers().EndpointVolume


def get_system_volume() -> float | None:
    """Current Windows system output volume as 0.0..1.0, or None if unavailable."""
    try:
        value = float(_system_endpoint_volume().GetMasterVolumeLevelScalar())
        return max(0.0, min(1.0, value))
    except Exception:
        return None


def set_system_volume(value) -> float | None:
    """Set Windows system output volume (0.0..1.0), unmuting on nonzero."""
    try:
        value = max(0.0, min(1.0, float(value)))
    except Exception:
        return None
    try:
        endpoint = _system_endpoint_volume()
        endpoint.SetMasterVolumeLevelScalar(value, None)
        if value > 0.0:
            try:
                if endpoint.GetMute():
                    endpoint.SetMute(False, None)
            except Exception:
                pass
        return value
    except Exception:
        return None
