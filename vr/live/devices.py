"""Audio device discovery and WASAPI helpers for the live VR harness."""

from typing import Optional, Union

import sounddevice as sd


DeviceRef = Union[int, str, None]


def parse_device_ref(value: Optional[str]) -> DeviceRef:
    if value is None:
        return None

    try:
        return int(value)
    except ValueError:
        return value


def create_wasapi_input_settings():
    # sounddevice versions differ: some support loopback=True, others do not.
    try:
        return sd.WasapiSettings(loopback=True)
    except TypeError:
        try:
            return sd.WasapiSettings()
        except Exception:
            return None
    except Exception:
        return None


def resolve_device_index(device_ref: DeviceRef) -> Optional[int]:
    if device_ref is None:
        return None

    if isinstance(device_ref, int):
        return device_ref

    devices = sd.query_devices()
    target = device_ref.lower()
    for idx, dev in enumerate(devices):
        if target in dev["name"].lower():
            return idx

    return None


def hostapi_name_for_device(device_index: int) -> str:
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    return hostapis[devices[device_index]["hostapi"]]["name"]


def get_system_default_output_index() -> int:
    default_pair = sd.default.device
    if isinstance(default_pair, (list, tuple)) and len(default_pair) >= 2 and default_pair[1] is not None:
        return int(default_pair[1])

    for api in sd.query_hostapis():
        if api["name"] == "Windows WASAPI" and api["default_output_device"] != -1:
            return int(api["default_output_device"])

    raise RuntimeError("No system default output device found.")


def find_vb_cable_input(preferred_host_name: Optional[str] = None) -> Optional[int]:
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()

    strict_name = "cable output (vb-audio virtual cable)"
    fuzzy_name = "cable output"

    strict_matches = []
    fuzzy_matches = []

    for idx, dev in enumerate(devices):
        if dev["max_input_channels"] <= 0:
            continue

        dev_name = dev["name"].lower()
        host_name = hostapis[dev["hostapi"]]["name"]

        if strict_name in dev_name:
            strict_matches.append((idx, host_name))
        elif fuzzy_name in dev_name:
            fuzzy_matches.append((idx, host_name))

    def pick(matches):
        if not matches:
            return None

        if preferred_host_name:
            for idx, host_name in matches:
                if host_name == preferred_host_name:
                    return idx

        for idx, host_name in matches:
            if host_name == "Windows WASAPI":
                return idx

        return matches[0][0]

    chosen = pick(strict_matches)
    if chosen is not None:
        return chosen

    return pick(fuzzy_matches)


def find_wasapi_loopback_input(output_device_index: int) -> Optional[int]:
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    output_name = devices[output_device_index]["name"].lower()

    wasapi_loopback_candidates = []

    for idx, dev in enumerate(devices):
        host_name = hostapis[dev["hostapi"]]["name"]
        if host_name != "Windows WASAPI":
            continue
        if dev["max_input_channels"] <= 0:
            continue
        if "loopback" not in dev["name"].lower():
            continue
        wasapi_loopback_candidates.append(idx)

    if not wasapi_loopback_candidates:
        return None

    for idx in wasapi_loopback_candidates:
        if output_name in devices[idx]["name"].lower():
            return idx

    return wasapi_loopback_candidates[0]


def list_devices() -> None:
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()

    print("\n===== Audio Devices =====")
    for idx, dev in enumerate(devices):
        host = hostapis[dev["hostapi"]]["name"]
        loopback_tag = " [loopback]" if "loopback" in dev["name"].lower() else ""
        print(
            f"[{idx}] {dev['name']}{loopback_tag} | hostapi={host} | "
            f"in={dev['max_input_channels']} out={dev['max_output_channels']} "
            f"default_sr={dev['default_samplerate']}"
        )
    print("=========================\n")
