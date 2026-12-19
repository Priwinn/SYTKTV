"""Per-app audio output routing via NirSoft SoundVolumeView (/SetAppDefault).

Sets the persisted default output device for a process (Windows 11 per-app
volume mixer equivalent). The change applies when the app opens/reopens its
audio stream (new track playback, new tabs); some apps keep an existing
stream on the old device until playback restarts. Use a device's
"Command-Line Friendly ID" (not its endpoint Item ID GUID) with the
/SetAppDefault command, and pass "all" roles so apps using any role pick it up.
"""

import os
import shutil
import subprocess


def project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(__file__)))


def find_soundvolumeview() -> str | None:
    env_path = os.getenv("SYTKTV_SVV_PATH", "").strip()
    if env_path:
        return env_path
    found = shutil.which("SoundVolumeView.exe") or shutil.which("SoundVolumeView")
    if found:
        return found
    for cand in (
        os.path.join(project_root(), "tools", "SoundVolumeView.exe"),
        os.path.join(project_root(), "SoundVolumeView.exe"),
    ):
        if os.path.exists(cand):
            return cand
    return None


def _output_devices():
    import sounddevice as sd

    devices = sd.query_devices()
    out = []
    for d in devices:
        if d.get("max_output_channels", 0) > 0:
            out.append(d)
    return out, sd


def svv_all_rows(svv: str | None = None) -> list[dict]:
    """All SoundVolumeView rows (devices + app sessions) via /scomma export."""
    exe = svv or find_soundvolumeview()
    if not exe:
        return []
    import csv
    import tempfile

    try:
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([exe, "/scomma", "devices.csv"], cwd=tmp, capture_output=True, timeout=30)
            path = os.path.join(tmp, "devices.csv")
            if not os.path.exists(path):
                return []
            with open(path, encoding="utf-8-sig", errors="ignore", newline="") as f:
                return list(csv.DictReader(f))
    except Exception:
        return []


def svv_render_devices(svv: str | None = None) -> list[dict]:
    """Render devices as SoundVolumeView names them (via /scomma export)."""
    return [r for r in svv_all_rows(svv) if r.get("Type") == "Device" and r.get("Direction") == "Render"]


def current_default_output_id(svv: str | None = None) -> str | None:
    """Endpoint Item ID of the current default render device (unambiguous
    even when several endpoints share a friendly name like 'Altavoces')."""
    for r in svv_render_devices(svv):
        if r.get("Default") == "Render":
            return r.get("Item ID")
    return None


def endpoint_friendly_name(endpoint_id: str | None) -> str | None:
    """Friendly name (incl. device description) for an MMDevice endpoint ID,
    via pycaw. Distinguishes same-named endpoints like 'Altavoces (2- Pebble V3)'
    from 'Altavoces (HyperX QuadCast)'."""
    if not endpoint_id:
        return None
    try:
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            from pycaw.pycaw import AudioUtilities

            for d in AudioUtilities.GetAllDevices():
                try:
                    if getattr(d, "id", None) and d.id.lower() == endpoint_id.lower():
                        return d.FriendlyName
                except Exception:
                    continue
    except Exception:
        return None
    return None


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


def find_cable_input_name(svv: str | None = None, devices=None) -> str | None:
    # Prefer SoundVolumeView's own device naming (what /SetAppDefault expects)
    for r in svv_render_devices(svv):
        name = r.get("Name", "")
        if "cable input" in name.lower():
            return name
    if devices is None:
        try:
            devices, _sd = _output_devices()
        except Exception:
            return None
    for d in devices:
        name = d.get("name", "")
        if "cable input" in name.lower():
            # Strip parenthetical suffix to the short SVV-style name
            return name.split(" (")[0].strip() or name
    return None


def find_cable_input_friendly_id(svv: str | None = None) -> str | None:
    """SoundVolumeView Command-Line Friendly ID for CABLE Input (render)."""
    for r in svv_render_devices(svv):
        name = r.get("Name", "")
        if "cable input" in name.lower():
            fid = (r.get("Command-Line Friendly ID") or "").strip()
            if fid:
                return fid
            return name
    return None


def find_default_output_friendly_id(svv: str | None = None) -> str | None:
    """Command-Line Friendly ID of the current default render device."""
    for r in svv_render_devices(svv):
        if r.get("Default") == "Render":
            fid = (r.get("Command-Line Friendly ID") or "").strip()
            if fid:
                return fid
            return (r.get("Name") or "").strip() or None
    return None


def current_default_output_name(svv: str | None = None, devices=None, default_index=None) -> str | None:
    for r in svv_render_devices(svv):
        if r.get("Default") == "Render":
            return r.get("Name")
    if devices is None:
        try:
            devices, sd = _output_devices()
            default_index = sd.default.device[1]
        except Exception:
            return None
    if default_index is None or default_index < 0 or default_index >= len(devices):
        return None
    return devices[default_index].get("name")


def set_default_device(device_name: str, svv: str | None = None, runner=subprocess.run) -> bool:
    """Set the system-wide default output device (all roles). This fires a
    device-change notification that forces apps like Spotify (Electron)
    to reopen their audio endpoint — per-app persisted defaults alone do
    not migrate an already-running Spotify session."""
    exe = svv or find_soundvolumeview()
    if not exe:
        print("[app-audio] SoundVolumeView.exe not found; global default switch skipped")
        return False
    try:
        result = runner(
            [exe, "/SetDefault", device_name, "all"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        ok = result.returncode == 0
        print(f"[app-audio] system default -> {device_name}: {'ok' if ok else 'failed rc=' + str(result.returncode)}")
        return ok
    except Exception as exc:
        print(f"[app-audio] global default switch failed: {exc}")
        return False


def set_app_default_output(process_name: str, device_name: str, svv: str | None = None, runner=subprocess.run) -> bool:
    """Route/resume `process_name` (e.g. 'Spotify.exe') to `device_name`.

    `device_name` should be a SoundVolumeView Command-Line Friendly ID (or
    device name / DefaultRenderDevice / DefaultCaptureDevice). Uses type
    `all` so the app's role (console/multimedia/comms) is covered.
    """
    exe = svv or find_soundvolumeview()
    if not exe:
        print("[app-audio] SoundVolumeView.exe not found (set SYTKTV_SVV_PATH or place it in tools/); per-app routing skipped")
        return False
    try:
        result = runner(
            [exe, "/SetAppDefault", device_name, "all", process_name],
            capture_output=True,
            text=True,
            timeout=15,
        )
        ok = result.returncode == 0
        print(f"[app-audio] {process_name} -> {device_name}: {'ok' if ok else 'failed rc=' + str(result.returncode)}")
        return ok
    except Exception as exc:
        print(f"[app-audio] {process_name} routing failed: {exc}")
        return False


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
