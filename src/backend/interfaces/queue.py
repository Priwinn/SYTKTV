"""Queue service protocol."""

from __future__ import annotations

from typing import Protocol, Sequence

from models import Track


class QueueService(Protocol):
    def snapshot(self) -> Sequence[Track]: ...
    def move_track(self, from_idx: int, to_idx: int | None, key: str | None = None) -> bool: ...
    def move_track_to_next(self, idx: int, key: str | None = None) -> bool: ...
    def reset_play_counts(self) -> int: ...
