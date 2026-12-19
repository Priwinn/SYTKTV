"""Gemini song metadata parsing (artist, title, language)."""

import re

from backend.lyrics import config as _config
from backend.lyrics import gemini_client as _gemini_client


_LLM_PARSE_PROMPT = "\n".join([
    "You extract the song artist and title from a YouTube music video.",
    "Reply with ONLY a JSON object, no other text:",
    '{"artist": "...", "title": "...", "language": "..."}',
    "Rules:",
    "- artist: the performing artist/band (not the record label/channel if that differs)",
    "- title: the song title only, without 'Official Video', 'MV', brackets, feat. credits, or album info",
    "- preserve the original language/script of the title",
    "- if both the original script and a romanization/transliteration of the artist or song title are present (e.g. hangul plus latin, kana/kanji plus romaji), keep ONLY the original script version and drop the romanized one",
    '- language: ISO 639-1 code of the language actually sung in the song (e.g. "ko", "en", "ja", "zh", "es") — judge by the song itself, not the title script (an English title can be a Korean song)',
    "- use your own knowledge of the song and artist (discography, well-known songs) to decide artist, title, and language when the metadata alone is ambiguous — do not rely only on the provided title/description text",
    "- if you cannot tell, make your best guess from context",
])

_LLM_PARSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "artist": {"type": "STRING"},
        "title": {"type": "STRING"},
        "language": {"type": "STRING"},
    },
    "required": ["artist", "title", "language"],
}


def _llm_parse(track, description=""):
    """Port of extension fetchLlmParse (direct Gemini transport only):
    {artist, title, language} or None. Key via header, never logged."""
    if not _config._gemini_api_key():
        return None
    duration = getattr(track, "duration", None)
    prompt = (
        _LLM_PARSE_PROMPT
        + "\n\nVideo title: " + str(getattr(track, "title", "") or "")[:300]
        + "\nChannel: " + str(getattr(track, "artist", "") or "")[:200]
        + "\nDescription: " + str(description or "")[:1500]
        + "\nDuration seconds: " + (str(duration) if duration else "unknown")
    )
    _model, text = _gemini_client._gemini_json_generate(
        prompt,
        models=[_config.DEFAULT_LLM_PARSE_MODEL, "gemini-3.8-flash"],
        max_output_tokens=1024,
        timeout=12,
        response_schema=_LLM_PARSE_SCHEMA,
        rpm_wait_budget=5.0,
    )
    if not text:
        return None
    parsed = _gemini_client._extract_json_value(text)
    if not isinstance(parsed, dict):
        return None
    title = str(parsed.get("title") or "").strip()
    if not title:
        return None
    lang_raw = str(parsed.get("language") or "").strip().lower()
    result = {
        "artist": str(parsed.get("artist") or "").strip(),
        "title": title,
        "language": lang_raw if re.fullmatch(r"[a-z]{2,3}(-[a-z0-9]+)?", lang_raw) else "",
    }
    print(f"[preprocess] LLM parse: {result}", flush=True)
    return result
