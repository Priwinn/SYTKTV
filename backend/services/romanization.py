"""Romanization grouping ported from extension/romanization.js.

Reads the same tables/data the extension uses (parsed at runtime from
extension/romanization.js + romanization_data.js) so readings stay in
sync. ``romanize_groups(text)`` returns [(base, reading_or_None,
char_start, char_len)] following the extension's grouping: hangul runs
as one group (contextual Revised Romanization), Japanese compounds via
WORD_READINGS longest-match plus buffered per-kanji/kana units, Chinese
han runs as one group, latin/punctuation breaks groups.
"""

import json
import os
import re

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_ROMANIZATION_JS = os.path.join(_REPO_ROOT, "extension", "romanization.js")
_DATA_JS = os.path.join(_REPO_ROOT, "extension", "romanization_data.js")

_cache = {}


def _extract_object(src, const_name):
    """Parse a `const NAME = { ... };` JS object literal of string pairs."""
    m = re.search(r"const\s+" + re.escape(const_name) + r"\s*=\s*\{", src)
    if not m:
        return {}
    depth = 0
    start = m.end() - 1
    for i in range(start, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                block = src[start:i + 1]
                break
    else:
        return {}
    return dict(re.findall(r'"([^"]*)"\s*:\s*"([^"]*)"', block))


def _load_tables():
    if "tables" in _cache:
        return _cache["tables"]
    tables = {"han": {}, "kanji": {}, "kana": {}, "kana_combo": {},
              "macron": {}, "word_readings": {}, "kanji_overrides": {}}
    try:
        with open(_DATA_JS, encoding="utf-8") as f:
            raw = f.read()
        obj = raw[raw.index("=") + 1:].strip().rstrip(";")
        data = json.loads(obj)
        tables["han"] = data.get("han") or {}
        tables["kanji"] = data.get("kanji") or {}
    except Exception:
        pass
    try:
        with open(_ROMANIZATION_JS, encoding="utf-8") as f:
            src = f.read()
        tables["kana"] = _extract_object(src, "KANA")
        tables["kana_combo"] = _extract_object(src, "KANA_COMBO")
        tables["macron"] = _extract_object(src, "MACRON")
        tables["word_readings"] = _extract_object(src, "WORD_READINGS")
        tables["kanji_overrides"] = _extract_object(src, "KANJI_OVERRIDES")
    except Exception:
        pass
    tables["max_word_len"] = max(
        (len(k) for k in tables["word_readings"]), default=0
    )
    _cache["tables"] = tables
    return tables


_INITIAL = ["g", "kk", "n", "d", "tt", "r", "m", "b", "pp", "s", "ss", "", "j", "jj", "ch", "k", "t", "p", "h"]
_MEDIAL = ["a", "ae", "ya", "yae", "eo", "e", "yeo", "ye", "o", "wa", "wae", "oe", "yo", "u", "wo", "we", "wi", "yu", "eu", "ui", "i"]
_FINAL = ["", "k", "kk", "ks", "n", "nj", "nh", "t", "l", "lk", "lm", "lp", "ls", "lt", "lp", "lh", "m", "p", "ps", "t", "ss", "ng", "t", "t", "k", "t", "p", "t"]
_CODa7 = {1: "k", 4: "n", 7: "t", 8: "l", 16: "m", 17: "p", 21: "ng"}
_FINAL_TO_INITIAL = {1: 0, 2: 1, 4: 2, 7: 3, 8: 5, 16: 6, 17: 7, 19: 9, 20: 10, 21: 11, 22: 12, 23: 14, 24: 15, 25: 16, 26: 17, 27: 18}
_DOUBLE_FINAL = {
    3: [1, 19], 5: [4, 22], 6: [4, 27], 9: [8, 1], 10: [8, 16], 11: [8, 17],
    12: [8, 19], 13: [8, 25], 14: [8, 26], 15: [8, 27], 18: [17, 19],
}


def _hangul_run_romaji(run):
    """Port of extension hangulRunRomaji (contextual RR)."""
    syl = []
    for ch in run:
        cp = ord(ch) - 0xAC00
        syl.append({"i": cp // 588, "m": (cp % 588) // 28, "f": cp % 28})
    for idx, s in enumerate(syl):
        nxt = syl[idx + 1] if idx + 1 < len(syl) else None
        before_c = s["f"] != 0 and nxt is not None and nxt["i"] != 11
        before_v = s["f"] != 0 and nxt is not None and nxt["i"] == 11
        is_last = s["f"] != 0 and nxt is None
        if is_last or before_c:
            if s["f"] in (2, 24, 3, 9):
                s["f"] = 1
            elif s["f"] in (19, 20, 22, 23, 25):
                s["f"] = 7
            elif s["f"] in (26, 18, 14):
                s["f"] = 17
            elif s["f"] == 5:
                s["f"] = 4
            elif s["f"] in (11, 12, 13):
                s["f"] = 8
            elif s["f"] == 10:
                s["f"] = 16
        if s["f"] in (27, 6, 15):
            without = {6: 4, 15: 8, 27: 0}
            if nxt is not None:
                if nxt["i"] in (0, 3, 12, 9):
                    s["f"] = without[s["f"]]
                    nxt["i"] = {0: 15, 3: 16, 12: 14, 9: 10}[nxt["i"]]
                elif nxt["i"] == 2:
                    s["f"] = 4 if s["f"] == 27 else without[s["f"]]
                elif nxt["i"] == 11:
                    s["f"] = without[s["f"]]
                elif nxt["i"] == 5:
                    if s["f"] == 15:
                        s["f"] = 8
                elif s["f"] == 27:
                    s["f"] = 0
            else:
                s["f"] = without[s["f"]]
        if s["f"] in _DOUBLE_FINAL and nxt is not None and nxt["i"] == 11:
            first, second = _DOUBLE_FINAL[s["f"]]
            s["f"] = first
            nxt["i"] = _FINAL_TO_INITIAL[second]
        if nxt is not None and before_v and nxt["i"] == 11 and s["f"] not in (21, 0):
            nxt["i"] = _FINAL_TO_INITIAL[s["f"]]
            s["f"] = 0
    return [
        _INITIAL[s["i"]] + _MEDIAL[s["m"]] + _CODa7.get(s["f"], _FINAL[s["f"]] or "")
        for s in syl
    ]


def _is_hangul(ch):
    return 0xAC00 <= ord(ch) <= 0xD7A3


def _is_kana(ch):
    return 0x3040 <= ord(ch) <= 0x30FF


def _is_han(ch):
    o = ord(ch)
    return (0x3400 <= o <= 0x4DBF or 0x4E00 <= o <= 0x9FFF
            or 0xF900 <= o <= 0xFAFF or 0x20000 <= o <= 0x2A6DF)


def _fold_kana(ch):
    o = ord(ch)
    return chr(o - 0x60) if 0x30A1 <= o <= 0x30FA else ch


def _kana_at(chars, i, kana, combos):
    if i >= len(chars):
        return None
    folded = _fold_kana(chars[i])
    if folded not in kana:
        return None
    nxt = chars[i + 1] if i + 1 < len(chars) else ""
    combo = combos.get(folded + _fold_kana(nxt)) if nxt else None
    if combo and nxt:
        return combo, 2
    return kana[folded], 1


def romanize_groups(text):
    """Extension annotate() grouping without HTML: returns list of
    (base, reading_or_None, char_start, char_len) covering CJK groups."""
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
    has_kana = any(_is_kana(c) for c in chars)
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
            roms = [han_map.get(c) for c in run]
            if all(roms):
                flush_buffer()
                groups.append(("".join(run), " ".join(roms), i, len(run)))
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
        flush_buffer()
        i += 1
    flush_buffer()
    return groups
