"""Romanization grouping ported from extension/romanization.js.

Reads the same tables/data the extension uses (parsed at runtime from
extension/romanization.js + romanization_data.js) so readings stay in
sync. ``romanize_groups(text)`` returns [(base, reading_or_None,
char_start, char_len)] following the extension's grouping: hangul runs
as one group (contextual Revised Romanization), Japanese compounds via
WORD_READINGS longest-match plus buffered per-kanji/kana units, Chinese
han runs as one group, latin/punctuation breaks groups.
"""

import re

from .chars import _fold_kana, _is_han, _is_hangul, _is_kana, _kana_at
from .chinese import _zh_han_run
from .data import (
    _DATA_JS,
    _REPO_ROOT,
    _ROMANIZATION_JS,
    _cache,
    _extract_object,
    _load_tables,
)
from .hangul import (
    _CODa7,
    _DOUBLE_FINAL,
    _FINAL,
    _FINAL_TO_INITIAL,
    _INITIAL,
    _MEDIAL,
    _N_R_TO_N_WORDS,
    _hangul_run_romaji,
)
from .japanese import (
    _KANJI_DIGITS,
    _PEOPLE_COUNTERS,
    _fix_digit_people_groups,
    _get_pykakasi,
    _hira_to_romaji,
    _ja_groups_pykakasi,
    _people_counter_reading,
    _to_kanji_numeral,
)


def romanize_groups(text, mode=None):
    """Extension annotate() grouping without HTML: returns list of
    (base, reading_or_None, char_start, char_len) covering CJK groups.
    mode="ja" forces Japanese readings (kanji -> romaji even for
    kanji-only fragments); mode="zh" forces Chinese (pinyin); None
    infers from kana presence in this text (extension behavior)."""
    tables = _load_tables()
    han_map = tables["han"]
    kanji_map = tables["kanji"]
    kana_map = tables["kana"]
    combos = tables["kana_combo"]
    macron = tables["macron"]
    word_readings = tables["word_readings"]
    overrides = tables["kanji_overrides"]
    max_word_len = tables["max_word_len"]

    chars = list(text or "")
    if mode == "ja":
        has_kana = True
    elif mode == "zh":
        has_kana = False
    else:
        has_kana = any(_is_kana(c) for c in chars)
    if has_kana:
        ja_groups = _ja_groups_pykakasi(text or "", tables)
        if ja_groups is not None:
            return ja_groups
    groups = []
    last_vowel = ""
    buf_base = ""
    buf_rom = ""
    buf_start = 0
    buf_has_null = False

    def note_vowel(rom):
        nonlocal last_vowel
        v = re.findall(r"[aeiouāīūēō]", rom or "")
        if v:
            last_vowel = v[-1]

    def flush_buffer():
        nonlocal buf_base, buf_rom, buf_has_null
        if not buf_base:
            return
        reading = None if buf_has_null else buf_rom
        groups.append((buf_base, reading, buf_start, len(buf_base)))
        buf_base = ""
        buf_rom = ""
        buf_has_null = False

    def push_unit(base, rom, at):
        nonlocal buf_base, buf_rom, buf_has_null, buf_start
        if not buf_base:
            buf_start = at
        buf_base += base
        if rom:
            buf_rom += rom
            note_vowel(rom)
        else:
            buf_has_null = True

    i = 0
    while i < len(chars):
        ch = chars[i]
        if _is_hangul(ch):
            flush_buffer()
            j = i
            while j < len(chars) and _is_hangul(chars[j]):
                j += 1
            run = "".join(chars[i:j])
            roms = _hangul_run_romaji(run)
            groups.append((run, "".join(roms), i, len(run)))
            i = j
            continue
        if has_kana and _is_han(ch):
            word_rom = None
            word_len = 0
            max_len = min(max_word_len, len(chars) - i)
            for length in range(max_len, 1, -1):
                sub = "".join(chars[i:i + length])
                if sub in word_readings:
                    word_rom = word_readings[sub]
                    word_len = length
                    break
            if word_rom:
                flush_buffer()
                groups.append(("".join(chars[i:i + word_len]), word_rom, i, word_len))
                note_vowel(word_rom)
                i += word_len
                continue
            push_unit(ch, overrides.get(ch) or kanji_map.get(ch), i)
            i += 1
            continue
        if not has_kana and _is_han(ch):
            j = i
            while j < len(chars) and _is_han(chars[j]):
                j += 1
            run = chars[i:j]
            full, roms = _zh_han_run(run, han_map)
            if full is not None:
                flush_buffer()
                groups.append((full[0], full[1], i, len(run)))
            else:
                for k, c in enumerate(run):
                    push_unit(c, roms[k], i + k)
            i = j
            continue
        if has_kana and _is_kana(ch):
            if ch == "ー":
                push_unit(ch, macron.get(last_vowel) if last_vowel else None, i)
            elif ch in ("っ", "ッ"):
                nxt = _kana_at(chars, i + 1, kana_map, combos)
                rom = None
                if nxt and nxt[0] and not re.match(r"[aeiou]", nxt[0]):
                    rom = nxt[0][0]
                push_unit(ch, rom, i)
            else:
                u = _kana_at(chars, i, kana_map, combos)
                if u:
                    push_unit("".join(chars[i:i + u[1]]), u[0], i)
                    i += u[1]
                    continue
                flush_buffer()
            i += 1
            continue
        if has_kana and ch.isdigit():
            flush_buffer()
            j = i
            while j < len(chars) and chars[j].isdigit():
                j += 1
            groups.append(("".join(chars[i:j]), "".join(chars[i:j]), i, j - i))
            i = j
            continue
        flush_buffer()
        i += 1
    flush_buffer()
    return _fix_digit_people_groups(groups, tables)


__all__ = [
    "romanize_groups",
]


def __getattr__(name):
    # These globals live (and mutate) in .japanese; expose current values.
    if name in ("_pykakasi", "_pykakasi_failed"):
        from . import japanese

        return getattr(japanese, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
