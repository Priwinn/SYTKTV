"""Gemini Transcribe 1 provider for the preprocess ASR stage."""

from .. import common

# Gemini sometimes stops after the first word of a song at one sample rate and
# transcribes all of it at another. 16 kHz was the most reliable in tests.
SAMPLE_RATES = (16000, 48000)
# Sung lyrics have about 40 words a minute or more; the failures had one word.
MIN_WORDS_PER_MINUTE = 10


def has_too_few_words(words, seconds):
    """True when a transcript is implausibly short for the audio's length."""
    return len(words or ()) < max(1.0, seconds / 60.0 * MIN_WORDS_PER_MINUTE)


def transcribe_with_gemini(wav, song_prefs, asr_lock):
    """Run diarized Gemini Transcribe 1 on wav and return words.

    Each word may carry the API's ``speakerLabel`` in ``speaker``. Raises on
    import/API failure or empty output (GeminiNoWordsError).
    """
    from backend.services.gemini_transcribe import (
        transcribe_words as gemini_transcribe_words,
    )

    try:
        from backend.services.karaoke_sep import _wait_for_live_idle

        _wait_for_live_idle()
    except Exception:
        pass
    lang_hints = None
    if song_prefs:
        _bases = []
        track_base = common.facade()._track_base
        for _p in song_prefs:
            _b = track_base(_p)
            if _b and _b not in _bases:
                _bases.append(_b)
        if _bases and not (_bases == ["en"]):
            if "en" not in _bases:
                _bases.append("en")
            lang_hints = _bases
    with asr_lock:
        words = gemini_transcribe_words(
            wav, language_codes=lang_hints, diarization=True,
            allow_collapsed=True,
        )
    if not words:
        raise RuntimeError("Gemini Transcribe 1 returned no words")
    return words
