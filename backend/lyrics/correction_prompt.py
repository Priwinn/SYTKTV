"""Prompt and response schema for LLM ASR lyric correction."""


_LLM_ASR_CORRECT_PROMPT = """You are correcting a noisy ASR lyric transcript for karaoke synchronization.

Song: {title}
Artist: {artist}
Language: {language}
Duration: {duration} seconds
{audio_instruction}
{reference_block}
Noisy ASR transcript lines (JSON with id, start/end seconds, text):
{input_json}

Instructions:
- Fix misheard words, homophones, wrong characters, wrong spacing, and dropped/extra words using the reference lyrics (if provided), the attached audio (if provided), your knowledge of the song, and surrounding context.
- Keep the lyrics faithful to what is actually sung in this recording: if the recording cuts/shortens a song, skips verses, or repeats a chorus differently, match the recording rather than forcing un-sung reference lines.
- If YouTube manual captions (CC) are provided as reference, note that YouTube CC sometimes translates mixed-language hooks (e.g. translating English lines inside Korean/Japanese/Spanish songs into the main language) or includes title cards/video credits. Always keep the words and language actually sung in the recording (preserve original English/mixed-language hooks from the ASR/audio instead of translated CC wording, and drop non-lyric title/credit lines).
- Spoken MV dialogue, intro/outro chatter, or non-singing noise picked up by ASR: if you are confident from the audio/context it is non-singing speech or noise, omit it; otherwise preserve conservatively. Never invent or paraphrase lyrics over spoken dialogue.
- Restore genuinely sung missed chorus/hook lines ONLY when confident they belong at that gap in the recording (provide numeric "start" and "end" in seconds and "source_ids": []).
- Keep the song's original language and script (preserve mixed-language hooks such as English words in Korean/Japanese songs). Do not translate or romanize. For Chinese lyrics, always output Simplified Chinese characters (简体中文), never Traditional Chinese. Preserve contractions, colloquial forms, and natural Korean word spacing.
- Keep lines short and singable for karaoke (one short phrase per line: <= ~16 characters for Chinese/Japanese, <= ~32 characters for Korean, <= ~45 characters for Latin languages). Only merge adjacent input lines if a single short phrase or word was broken mid-phrase; split multi-clause or long lines into separate lines referencing the same "source_ids".
- Return ONLY valid JSON matching the schema:
{{"lines": [{{"source_ids": [0], "text": "corrected lyric line"}}]}}
where "start" and "end" are optional and only needed when "source_ids" is empty ([]).
"""

_LLM_ASR_RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "lines": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "source_ids": {
                        "type": "ARRAY",
                        "items": {"type": "INTEGER"},
                    },
                    "text": {"type": "STRING"},
                    "start": {"type": "NUMBER"},
                    "end": {"type": "NUMBER"},
                },
                "required": ["source_ids", "text"],
            },
        }
    },
    "required": ["lines"],
}
