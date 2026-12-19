"""Sounddevice device enumeration and matching helpers."""

from __future__ import annotations


def _output_devices():
    import sounddevice as sd

    devices = sd.query_devices()
    out = []
    for d in devices:
        if d.get("max_output_channels", 0) > 0:
            out.append(d)
    return out, sd


def list_wasapi_outputs() -> list[tuple[int, str]]:
    """(sounddevice index, name) for WASAPI output devices."""
    try:
        import sounddevice as sd

        hostnames = [h["name"] for h in sd.query_hostapis()]
        out = []
        for i, d in enumerate(sd.query_devices()):
            if d.get("max_output_channels", 0) <= 0:
                continue
            host = hostnames[d["hostapi"]] if d.get("hostapi") is not None and d["hostapi"] < len(hostnames) else ""
            if "wasapi" in host.lower():
                out.append((i, d.get("name", "")))
        return out
    except Exception:
        return []


def match_wasapi_output_index(label: str, devices, hostapi_names) -> int | None:
    """Find the WASAPI sounddevice index whose name contains `label`."""
    if not label:
        return None
    needle = label.lower()
    for i, d in enumerate(devices):
        if d.get("max_output_channels", 0) <= 0:
            continue
        host = hostapi_names[d["hostapi"]] if d.get("hostapi") is not None and d["hostapi"] < len(hostapi_names) else ""
        if "wasapi" not in host.lower():
            continue
        if needle in d.get("name", "").lower():
            return i
    return None
