"""ASR provider interface shared by Cohere and Gemini backends."""

from __future__ import annotations

from typing import Protocol

from backend.domain.models import WordTimestamp


class AsrProvider(Protocol):
    """Provider capable of producing word-timestamped lyrics for an audio file."""

    name: str

    def transcribe_words(
        self,
        audio_path: str,
        *,
        language: str | None = None,
        diarization: bool = True,
    ) -> list[WordTimestamp]: ...
