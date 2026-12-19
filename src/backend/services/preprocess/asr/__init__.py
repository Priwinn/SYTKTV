"""ASR providers and audio-only lyrics integration."""

from .audio_lyrics import AudioLyricsMixin
from .service import AsrServiceMixin


class AsrMixin(AsrServiceMixin, AudioLyricsMixin):
    """Combined ASR mixin used by PreprocessManager."""
