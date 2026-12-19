"""Compatibility facade for the live VR loopback harness.

The implementation lives in cohesive modules under ``vr/live/``:
- ``separator``: StemSeparator, DemucsVocalsInstSeparator, create_separator
- ``mix``: StemMixController, Stats
- ``devices``: sounddevice/WASAPI device discovery helpers
- ``harness``: LiveLoopbackHarness
- ``cli``: argument parsing and main()
"""

import os
import sys

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import sounddevice as sd

from vr.live.cli import main, parse_demucs_segment_arg
from vr.live.devices import (
    DeviceRef,
    create_wasapi_input_settings,
    find_vb_cable_input,
    find_wasapi_loopback_input,
    get_system_default_output_index,
    hostapi_name_for_device,
    list_devices,
    parse_device_ref,
    resolve_device_index,
)
from vr.live.harness import LiveLoopbackHarness
from vr.live.mix import Stats, StemMixController
from vr.live.separator import (
    DemucsVocalsInstSeparator,
    StemSeparator,
    create_separator,
)

__all__ = [
    "DeviceRef",
    "Stats",
    "StemSeparator",
    "DemucsVocalsInstSeparator",
    "StemMixController",
    "LiveLoopbackHarness",
    "create_separator",
    "parse_device_ref",
    "parse_demucs_segment_arg",
    "create_wasapi_input_settings",
    "resolve_device_index",
    "hostapi_name_for_device",
    "get_system_default_output_index",
    "find_vb_cable_input",
    "find_wasapi_loopback_input",
    "list_devices",
    "main",
    "sd",
]


if __name__ == "__main__":
    raise SystemExit(main())
