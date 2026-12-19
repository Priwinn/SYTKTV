"""Compatibility facade for per-app/system audio output routing.

Implementation lives in :mod:`backend.platform.windows.soundvolumeview`,
:mod:`backend.audio.devices` and :mod:`backend.audio.system_volume`.
"""

from __future__ import annotations

import os
import shutil
import subprocess

from backend.audio.devices import (
    _output_devices,
    list_wasapi_outputs,
    match_wasapi_output_index,
)
from backend.audio.system_volume import (
    _system_endpoint_volume,
    get_system_volume,
    set_system_volume,
)
from backend.platform.windows.soundvolumeview import (
    current_default_output_id,
    current_default_output_name,
    endpoint_friendly_name,
    find_cable_input_friendly_id,
    find_cable_input_name,
    find_default_output_friendly_id,
    find_soundvolumeview,
    project_root,
    set_app_default_output,
    set_default_device,
    svv_all_rows,
    svv_render_devices,
)

__all__ = [
    "_output_devices",
    "_system_endpoint_volume",
    "current_default_output_id",
    "current_default_output_name",
    "endpoint_friendly_name",
    "find_cable_input_friendly_id",
    "find_cable_input_name",
    "find_default_output_friendly_id",
    "find_soundvolumeview",
    "get_system_volume",
    "list_wasapi_outputs",
    "match_wasapi_output_index",
    "project_root",
    "set_app_default_output",
    "set_default_device",
    "set_system_volume",
    "svv_all_rows",
    "svv_render_devices",
]
