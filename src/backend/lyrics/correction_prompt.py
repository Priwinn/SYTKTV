"""Prompt and response schema for LLM ASR lyric correction."""


_LLM_ASR_CORRECT_PROMPT = """You are correcting a noisy ASR lyric transcript for karaoke synchronization.

Song: {title}
Artist: {artist}
Language: {language}
Duration: {duration} seconds
{audio_instruction}
{reference_block}
Noisy ASR transcript lines (JSON with id, start/end seconds, text, and optional speaker label):
{input_json}

Instructions:
- Fix misheard words, homophones, wrong characters, wrong spacing, and dropped/extra words using the reference lyrics (if provided), the attached audio (if provided), your knowledge of the song, and surrounding context.
- Keep the lyrics faithful to what is actually sung in this recording: if the recording cuts/shortens a song, skips verses, or repeats a chorus differently, match the recording rather than forcing un-sung reference lines.
- If YouTube manual captions (CC) are provided as reference, note that YouTube CC sometimes translates mixed-language hooks (e.g. translating English lines inside Korean/Japanese/Spanish songs into the main language) or includes title cards/video credits. Always keep the words and language actually sung in the recording (preserve original English/mixed-language hooks from the ASR/audio instead of translated CC wording, and drop non-lyric title/credit lines).
- Backing vocals (harmonies, ad-libs, echoes, repeated backing phrases) and spoken dialogue or intro/outro chatter picked up by ASR: preserve them and put their text in parentheses (), e.g. "(oh yeah)" or "(spoken line)", at the time they occur. Do not drop them just because they are not lead vocals; keep their original language and script inside the parentheses. Pure non-speech noise or silence artifacts may be omitted. Never invent or paraphrase lyrics over spoken dialogue.
- Speaker diarization labels (e.g. "spk:0", "spk:1") may be attached to input lines. Preserve speaker attribution: copy each input line's "speaker" into the output object's optional "speaker" field. Never merge input lines with different speaker labels into a single output line — keep them as separate lines. If one input line is split into multiple output lines, give every child the same speaker. For restored lines (source_ids: []) include "speaker" only when you can confidently identify it from the surrounding turns/audio; otherwise omit it. If the input has no speaker labels, omit "speaker".
- When speaker labels are present, make an educated guess of each speaker's gender and return it in a top-level "speaker_genders" array: [{{"speaker": "spk:0", "gender": "male"}}]. Infer from the attached audio/vocal range when available, plus lyrics, pronouns, roles, context, and known performers. Use "male" or "female" whenever reasonably inferable; use "unknown" only if truly ambiguous. Include every labelled speaker once. If there are no speaker labels, return an empty array.
- Restore genuinely sung missed chorus/hook lines ONLY when confident they belong at that gap in the recording (provide numeric "start" and "end" in seconds and "source_ids": []).
- Keep the song's original language and script (preserve mixed-language hooks such as English words in Korean/Japanese songs). Do not translate or romanize. For Chinese lyrics, always output Simplified Chinese characters (简体中文), never Traditional Chinese. Preserve contractions, colloquial forms, and natural Korean word spacing.
- Keep lines short and singable for karaoke (one short phrase per line: <= ~8 characters for Chinese, <= ~16 characters for Japanese, <= ~32 characters for Korean, <= ~45 characters for Latin languages). Only merge adjacent input lines if they share the same speaker label (or neither has one) and a single short phrase or word was broken mid-phrase; split multi-clause or long lines into separate lines referencing the same "source_ids".
- Return ONLY valid JSON matching the schema:
{{"speaker_genders": [{{"speaker": "spk:0", "gender": "male"}}], "lines": [{{"source_ids": [0], "speaker": "spk:0", "text": "corrected lyric line"}}]}}
where "start", "end", and "speaker" are optional. "start"/"end" are only needed when "source_ids" is empty ([]), and "speaker" is only included when speaker labels are present/confident.
"""

_LLM_ASR_RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "speaker_genders": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "speaker": {"type": "STRING"},
                    "gender": {"type": "STRING"},
                },
                "required": ["speaker", "gender"],
            },
        },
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
                    "speaker": {"type": "STRING"},
                    "start": {"type": "NUMBER"},
                    "end": {"type": "NUMBER"},
                },
                "required": ["source_ids", "text"],
            },
        },
    },
    "required": ["lines"],
}
