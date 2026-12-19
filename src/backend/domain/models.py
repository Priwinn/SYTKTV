"""Typed domain contracts shared across services and UI.

The canonical Track dataclass remains in ``models.py`` (root package) for
backwards compatibility with existing imports.
"""

from typing import NotRequired, Optional, TypedDict

from models import Track


class WordTimestamp(TypedDict):
    text: str
    start: float
    end: float
    speaker: NotRequired[str]
    speaker_gender: NotRequired[str]


class TranscriptLine(TypedDict, total=False):
    start: float
    end: float
    text: str
    speaker: str
    speaker_gender: str
    words: Optional[list[WordTimestamp]]


__all__ = ["Track", "WordTimestamp", "TranscriptLine"]
