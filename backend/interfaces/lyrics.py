"""Lyrics parsing/rendering contracts."""

from __future__ import annotations

from typing import Protocol, Sequence

from backend.domain.models import TranscriptLine


class LyricsSource(Protocol):
    """Source of timed lyric lines for a track."""

    name: str

    def fetch_lines(self, track) -> list[TranscriptLine]: ...


class SubtitleRenderer(Protocol):
    """Renderer turning timed lines/words into ASS subtitle files."""

    def render(
        self,
        lines: Sequence[TranscriptLine],
        output_path: str,
        *,
        font_scale: float = 1.0,
    ) -> str: ...
