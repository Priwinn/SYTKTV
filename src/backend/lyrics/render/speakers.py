"""Per-speaker palettes and ASS colour helpers for diarized lyrics."""

import re

from backend.lyrics.diarization import (
    clean_speaker,
    collect_speaker_genders,
    line_speaker,
    word_speaker,
)

# Distinct high-contrast themes for up to 8 diarized speakers. ``base`` is
# the unsung/preview font colour, ``highlight`` is the sung/current karaoke
# fill, and ``border`` is the outline colour: vivid enough to show who sings
# a line before it starts, dark enough to set off the sung fill. Index 0 is male-default blue,
# index 1 is female-default red; the remaining colours are only used when
# there are more speakers than the two primary blue/red roles.
_PALETTE = (
    ("#E8F4FF", "#5AA9FF", "#0C58BC"),  # blue — male / primary 1
    ("#FFE8E8", "#FF5252", "#B81414"),  # red — female / primary 2
    ("#E9FFEF", "#55D97A", "#0E8040"),  # green
    ("#FFF5D9", "#FFC857", "#9C6600"),  # gold
    ("#F2EBFF", "#B38BFF", "#5C2EC0"),  # violet
    ("#E6FFFB", "#3ADBCB", "#0A8074"),  # teal
    ("#FFF0E0", "#FF9F43", "#B05800"),  # orange
    ("#F4FFE0", "#A6DB3F", "#5A8200"),  # lime
)

# Upcoming and preceding lines: 50% transparent (0x80 / 0xFF).
SIDE_LINE_ALPHA = "\\alpha&H80&"

_DEFAULT_PREVIEW_COLOR = "&H00FFFFFF&"
_DEFAULT_RETAINED_COLOR = "&H00FFA95A&"


def _ass_override(hex_color):
    """Convert ``#RRGGBB`` to an ASS override BGR value with 00 alpha."""
    value = str(hex_color or "").lstrip("#")
    if len(value) != 6:
        return "&H00FFFFFF&"
    rr, gg, bb = value[0:2], value[2:4], value[4:6]
    return f"&H00{bb}{gg}{rr}&"


def _make_theme(base, highlight, border):
    return {
        "base": base,
        "highlight": highlight,
        "border": border,
        "ass_base": _ass_override(base),
        "ass_highlight": _ass_override(highlight),
        "ass_border": _ass_override(border),
    }


_THEMES = tuple(_make_theme(*colors) for colors in _PALETTE)


def _speaker_usage(lines):
    """Per-speaker (line_count, non-whitespace_char_count) from lyric lines."""
    stats = {}
    for line in lines or []:
        if not isinstance(line, dict):
            continue
        label = line_speaker(line)
        if not label:
            continue
        text = line.get("text")
        if not isinstance(text, str) or not text.strip():
            text = " ".join(
                str(w.get("text") or "")
                for w in (line.get("words") or [])
                if isinstance(w, dict)
            )
        chars = len("".join(str(text).split()))
        line_count, char_count = stats.get(label, (0, 0))
        stats[label] = (line_count + 1, char_count + chars)
    return stats


def _rank_speaker_labels(labels, usage):
    """Rank speakers by lyric line count, then char count (main speakers first).

    Numeric label order is only a deterministic tie-breaker when both counts
    are equal; it does not decide primary red/blue roles on its own.
    """

    def _key(label):
        line_count, char_count = usage.get(label, (0, 0))
        match = re.search(r"(\d+)\s*$", label)
        num = int(match.group(1)) if match else 10**9
        return (-line_count, -char_count, num, label.casefold())

    return sorted(labels, key=_key)


def build_speaker_themes(lines):
    """Map speaker labels in ``lines`` to gender-aware palette themes.

    Male-guessed speakers get blue and female-guessed speakers get red. When
    multiple speakers share a gender (or have no guess), the main speakers by
    lyric line count then character count receive the primary blue/red roles
    first; additional colours are only used for the remaining speakers beyond
    those roles.
    """
    labels = []
    for line in lines or []:
        if not isinstance(line, dict):
            continue
        candidates = [line.get("speaker")]
        candidates.extend(
            w.get("speaker") for w in (line.get("words") or []) if isinstance(w, dict)
        )
        for candidate in candidates:
            label = clean_speaker(candidate)
            if label and label not in labels:
                labels.append(label)
    if not labels:
        return {}

    gender_map = collect_speaker_genders(lines)

    def _gender_for(label):
        gender = gender_map.get(label, "")
        if gender:
            return gender
        low = label.casefold()
        for name, value in gender_map.items():
            if str(name).casefold() == low:
                return value
        return ""

    ranked = _rank_speaker_labels(labels, _speaker_usage(lines))
    assigned = {}
    remaining = list(ranked)

    males = [label for label in ranked if _gender_for(label) == "male"]
    females = [label for label in ranked if _gender_for(label) == "female"]
    if males:
        winner = males[0]
        assigned[winner] = 0
        remaining.remove(winner)
    if females:
        winner = females[0]
        if winner in remaining:
            assigned[winner] = 1
            remaining.remove(winner)

    # Same-gender (or unknown) pairs still use the blue/red pair. Extra
    # speakers beyond those primary roles use the other palette colours.
    if 0 not in assigned.values() and remaining:
        assigned[remaining.pop(0)] = 0
    if 1 not in assigned.values() and remaining:
        assigned[remaining.pop(0)] = 1
    extra_idx = 2
    for label in remaining:
        assigned[label] = extra_idx % len(_THEMES)
        extra_idx += 1
    return {label: _THEMES[idx] for label, idx in assigned.items()}


def speaker_theme(themes, label):
    """Look up a speaker's theme, normalizing whitespace/case."""
    if not themes:
        return None
    key = clean_speaker(label)
    if not key:
        return None
    if key in themes:
        return themes[key]
    low = key.casefold()
    for name, theme in themes.items():
        if str(name).casefold() == low:
            return theme
    return None


def speaker_karaoke_override(theme):
    """Inline ASS overrides for a speaker's karaoke font/highlight/border."""
    if not theme:
        return ""
    return (
        f"\\1c{theme['ass_highlight']}\\2c{theme['ass_base']}"
        f"\\3c{theme['ass_border']}"
    )


def speaker_static_override(theme, primary="base"):
    """Inline ASS overrides for static (preview/retained) speaker text."""
    if not theme:
        return ""
    color = theme["ass_highlight"] if primary == "highlight" else theme["ass_base"]
    return f"\\1c{color}\\3c{theme['ass_border']}"


def speaker_border_override(theme, font_size, font_name):
    """Thicker outline for speaker text, so its colour shows from afar.

    KaiTi keeps the default outline: a thicker one swamps its thin strokes.
    """
    if not theme or font_name == "KaiTi":
        return ""
    return f"\\bord{max(3, round(font_size * 0.095))}"


def preview_style_override(theme):
    """Static preview style: speaker base colour or legacy white."""
    return speaker_static_override(theme, "base") or f"\\1c{_DEFAULT_PREVIEW_COLOR}"


def retained_style_override(theme):
    """Static retained style: speaker highlight colour or legacy blue."""
    return (
        speaker_static_override(theme, "highlight")
        or f"\\1c{_DEFAULT_RETAINED_COLOR}"
    )


def speaker_at_time(line, t, default=""):
    """Speaker label for the word active nearest time ``t`` in ``line``."""
    words = line.get("words") or []
    best_speaker = ""
    best_dist = None
    first_speaker = ""
    for word in words:
        label = word_speaker(word)
        if not label:
            continue
        if not first_speaker:
            first_speaker = label
        try:
            start = float(word.get("start"))
            end = float(word.get("end"))
        except Exception:
            continue
        if start <= t <= end:
            return label
        dist = start - t if t < start else t - end
        if best_dist is None or dist < best_dist:
            best_dist = dist
            best_speaker = label
    return best_speaker or default or line_speaker(line) or first_speaker
