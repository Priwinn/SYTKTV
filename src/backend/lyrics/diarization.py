"""Speaker-label helpers shared by ASR alignment, correction and rendering.

Speaker labels are optional throughout the pipeline. ASR providers that
support diarization attach a string label (for example ``spk:0``) to each
word; providers without diarization simply omit the key. An optional guessed
``speaker_gender`` (``male``/``female``) may be attached by LLM correction.
"""

_MALE_GENDER_ALIASES = {
    "male", "m", "man", "boy", "masculine", "male voice",
    "男", "男性", "masculino", "masculin", "männlich",
}
_FEMALE_GENDER_ALIASES = {
    "female", "f", "woman", "girl", "feminine", "female voice",
    "女", "女性", "femenino", "féminin", "weiblich",
}


def clean_speaker(value):
    """Return a stripped speaker label or an empty string."""
    if value is None:
        return ""
    return str(value).strip()


def clean_speaker_gender(value):
    """Normalize a guessed gender to ``male``/``female``, or ``''``."""
    text = clean_speaker(value).casefold()
    if not text:
        return ""
    if text in _MALE_GENDER_ALIASES:
        return "male"
    if text in _FEMALE_GENDER_ALIASES:
        return "female"
    return ""


def word_speaker(item):
    """Speaker label on a word/item dict, if present."""
    if not isinstance(item, dict):
        return ""
    return clean_speaker(item.get("speaker"))


def line_speaker(line):
    """Line-level speaker label, falling back to the first labelled word."""
    if not isinstance(line, dict):
        return ""
    label = clean_speaker(line.get("speaker"))
    if label:
        return label
    for word in line.get("words") or []:
        label = word_speaker(word)
        if label:
            return label
    return ""


def uniform_speaker(items):
    """Return the single speaker shared by ``items``, or ``''`` if mixed/none."""
    labels = []
    for item in items or []:
        label = word_speaker(item)
        if label and label not in labels:
            labels.append(label)
    return labels[0] if len(labels) == 1 else ""


def collect_speakers(lines):
    """Collect distinct speaker labels from lines and their words in order."""
    labels = []
    for line in lines or []:
        if not isinstance(line, dict):
            continue
        for candidate in [line.get("speaker")] + [
            (w.get("speaker") if isinstance(w, dict) else None)
            for w in (line.get("words") or [])
        ]:
            label = clean_speaker(candidate)
            if label and label not in labels:
                labels.append(label)
    return labels


def collect_speaker_genders(lines):
    """Collect first guessed gender per speaker from line/word metadata."""
    genders = {}
    for line in lines or []:
        if not isinstance(line, dict):
            continue
        line_label = (
            clean_speaker(line.get("speaker"))
            or uniform_speaker(line.get("words") or [])
        )
        line_gender = clean_speaker_gender(line.get("speaker_gender"))
        if line_label and line_gender and line_label not in genders:
            genders[line_label] = line_gender
        for word in line.get("words") or []:
            if not isinstance(word, dict):
                continue
            label = word_speaker(word)
            gender = clean_speaker_gender(word.get("speaker_gender"))
            if label and gender and label not in genders:
                genders[label] = gender
    return genders


def known_speakers_from_words(words):
    """Distinct speaker labels present on a flat word list."""
    labels = []
    for word in words or []:
        label = word_speaker(word)
        if label and label not in labels:
            labels.append(label)
    return labels


def canonical_speaker(value, known):
    """Match a speaker label case-insensitively against known canonical labels."""
    label = clean_speaker(value)
    if not label:
        return ""
    known_list = list(known or [])
    if label in known_list:
        return label
    low = label.casefold()
    for candidate in known_list:
        candidate = clean_speaker(candidate)
        if candidate and candidate.casefold() == low:
            return candidate
    return ""


def speaker_from_span(orig_words, start_idx, end_idx):
    """Most likely speaker for an aligned span of original ASR words."""
    if not orig_words or start_idx is None:
        return ""
    lo = max(0, int(start_idx))
    hi = min(len(orig_words) - 1, int(end_idx if end_idx is not None else start_idx))
    if hi < lo:
        return ""
    counts = {}
    first = {}
    for idx in range(lo, hi + 1):
        label = word_speaker(orig_words[idx])
        if not label:
            continue
        counts[label] = counts.get(label, 0) + 1
        first.setdefault(label, idx)
    if not counts:
        return ""
    return max(counts, key=lambda label: (counts[label], -first[label]))


def fill_missing_speakers(speakers, line_spans=None, line_speakers=None):
    """Fill ``None`` speaker slots in-place from line fallbacks and neighbours.

    Mapped corrected tokens inherit speakers from their source ASR words.
    Tokens inserted by the LLM (or restored lines) use the validated line
    speaker, then the nearest labelled token within the same line, then the
    nearest labelled token globally. Returns the list for convenience.
    """
    n = len(speakers)
    spans = list(line_spans or [])
    fallbacks = list(line_speakers or [])
    for li, span in enumerate(spans):
        if li >= len(fallbacks):
            break
        fallback = clean_speaker(fallbacks[li])
        if not fallback:
            continue
        a = max(0, int(span[0]))
        b = min(n, int(span[1]))
        for idx in range(a, b):
            if not speakers[idx]:
                speakers[idx] = fallback
    for span in spans:
        a = max(0, int(span[0]))
        b = min(n, int(span[1]))
        last = ""
        for idx in range(a, b):
            if speakers[idx]:
                last = speakers[idx]
            elif last:
                speakers[idx] = last
        nxt = ""
        for idx in range(b - 1, a - 1, -1):
            if speakers[idx]:
                nxt = speakers[idx]
            elif nxt:
                speakers[idx] = nxt
    last = ""
    for idx in range(n):
        if speakers[idx]:
            last = speakers[idx]
        elif last:
            speakers[idx] = last
    nxt = ""
    for idx in range(n - 1, -1, -1):
        if speakers[idx]:
            nxt = speakers[idx]
        elif nxt:
            speakers[idx] = nxt
    return speakers
