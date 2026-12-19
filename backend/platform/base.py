"""Platform capability protocols."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class OutputDevice:
    index: int
    name: str


class WindowAutomation(Protocol):
    def focus_window_by_title(self, text: str) -> bool: ...
    def close_active_tab(self) -> bool: ...
    def is_fullscreen(self, window) -> bool: ...


class AudioBackend(Protocol):
    def system_volume(self) -> float | None: ...
    def set_system_volume(self, value: float) -> None: ...
    def list_outputs(self) -> list[OutputDevice]: ...
    def route_app(self, app: str, device: str) -> bool: ...
