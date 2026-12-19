"""Japanese kana/kanji readings via pykakasi and extension tables."""

import re

from .chars import _is_han, _kana_at

_pykakasi = None
_pykakasi_failed = False


def _get_pykakasi():
    global _pykakasi, _pykakasi_failed
    if _pykakasi is not None or _pykakasi_failed:
        return _pykakasi
    try:
        from pykakasi import kakasi

        _pykakasi = kakasi()
    except Exception:
        _pykakasi_failed = True
    return _pykakasi


def _hira_to_romaji(hira, tables, last_vowel):
    """Hepburn romaji for a hiragana string (kanaAt logic with combos,
    sokuon doubling, long-vowel macron). Returns (romaji, last_vowel)."""
    kana_map = tables["kana"]
    combos = tables["kana_combo"]
    macron = tables["macron"]
    chars = list(hira)
    out = []
    i = 0
    while i < len(chars):
        ch = chars[i]
        if ch == "ー":
            rom = macron.get(last_vowel) if last_vowel else None
            if rom:
                out.append(rom)
            i += 1
            continue
        if ch in ("っ", "ッ"):
            nxt = _kana_at(chars, i + 1, kana_map, combos)
            if nxt and nxt[0] and not re.match(r"[aeiou]", nxt[0]):
                out.append(nxt[0][0])
            i += 1
            continue
        u = _kana_at(chars, i, kana_map, combos)
        if not u:
            out.append(ch)
            i += 1
            continue
        rom = u[0]
        out.append(rom)
        v = re.findall(r"[aeiouāīūēō]", rom)
        if v:
            last_vowel = v[-1]
        i += u[1]
    # Normalize long-o notation: とおり (toori) and とうり (touri) are
    # the same ō spelled two ways depending on pykakasi's kana choice;
    # our convention writes ō as "ou" (toukyou, kinou, joshou).
    return "".join(out).replace("oo", "ou"), last_vowel


# People counter (人) readings for digit+人 forms, which pykakasi
# segments as digits + にん (2人 -> '2 nin' instead of futari).
_PEOPLE_COUNTERS = {
    1: "hitori", 2: "futari", 3: "sannin", 4: "yonin", 5: "gonin",
    6: "rokunin", 7: "shichinin", 8: "hachinin", 9: "kyuunin", 10: "juunin",
}
_KANJI_DIGITS = "零一二三四五六七八九"


def _to_kanji_numeral(n):
    """Arabic int -> kanji numeral (only <10000; '' otherwise)."""
    if n == 0:
        return "零"
    if not (0 < n < 10000):
        return ""
    out = ""
    rem = n
    for val, unit_ch in ((1000, "千"), (100, "百"), (10, "十")):
        d, rem = divmod(rem, val)
        if d:
            out += unit_ch if d == 1 else _KANJI_DIGITS[d] + unit_ch
    if rem:
        out += _KANJI_DIGITS[rem]
    return out


def _people_counter_reading(n, tables):
    if n in _PEOPLE_COUNTERS:
        return _PEOPLE_COUNTERS[n]
    kakasi = _get_pykakasi()
    if kakasi is None:
        return None
    kanji = _to_kanji_numeral(n)
    if not kanji:
        return None
    try:
        hira = "".join(p["hira"] for p in kakasi.convert(kanji + "人"))
        rom, _v = _hira_to_romaji(hira, tables, "")
        return rom or None
    except Exception:
        return None


def _fix_digit_people_groups(groups, tables):
    """Merge adjacent [digits][人...] groups into digit+人 counter
    readings (2人 -> futari) in both the pykakasi and fallback paths."""
    out = []
    i = 0
    while i < len(groups):
        base, reading, start, length = groups[i]
        if reading and base.isdigit() and i + 1 < len(groups):
            nb, nr, ns, nl = groups[i + 1]
            if ns == start + length and nb.startswith("人") and nr and nr.startswith("nin"):
                try:
                    n_val = int(base)
                except Exception:
                    n_val = None
                rom = _people_counter_reading(n_val, tables) if n_val is not None else None
                if rom:
                    out.append((base + "人", rom, start, length + 1))
                    suffix = nb[1:]
                    if suffix:
                        srom = nr[3:]
                        if suffix == "を" and srom == "wo":
                            srom = "o"
                        elif suffix == "は" and srom == "ha":
                            srom = "wa"
                        elif suffix == "へ" and srom == "he":
                            srom = "e"
                        out.append((suffix, srom or None, ns + 1, len(suffix)))
                    i += 2
                    continue
        out.append(groups[i])
        i += 1
    return out


def _ja_groups_pykakasi(text, tables):
    """Japanese groups via pykakasi morphological segmentation:
    one ruby group per segment with context-correct readings."""
    kakasi = _get_pykakasi()
    if kakasi is None:
        return None
    try:
        parts = kakasi.convert(text)
    except Exception:
        return None
    if "".join(p["orig"] for p in parts) != text:
        return None  # segmentation must partition the input exactly
    roms = []
    last_vowel = ""
    for idx, p in enumerate(parts):
        orig = p["orig"]
        rom, last_vowel = _hira_to_romaji(p["hira"], tables, last_vowel)
        # Particle pronunciations differ from dictionary kana readings:
        # は wa, へ e, を o — standalone, segment-initial (をしよう・へと
        # style segments pykakasi did not attach to the preceding noun),
        # or segment-final.
        if orig == "は":
            rom = "wa"
        elif orig == "へ":
            rom = "e"
        elif orig == "を":
            rom = "o"
        elif orig.startswith("を") and rom.startswith("wo"):
            rom = "o" + rom[2:]
        elif (orig.startswith("へ") and len(orig) > 1
              and orig[1] in "ともはにをのやが" and rom.startswith("he")):
            rom = "e" + rom[2:]
        elif orig.endswith("へ") and rom.endswith("he") and not orig.startswith("へ"):
            # Noun+へ merged into one segment (のもとへ, 彼方へ).
            rom = rom[:-2] + "e"
        elif orig.endswith("を") and rom.endswith("wo"):
            rom = rom[:-2] + "o"
        elif orig.endswith("は") and rom.endswith("ha") and (
            any(_is_han(c) for c in orig)
            or orig.endswith(("では", "までは", "からは", "とは", "には"))
            or (idx > 0 and len(orig) <= 3 and orig[0] in "でにとはがもへやかま")
        ):
            # Segment-final は as particle (君は-style merges, particle
            # chains like では/までは). All-kana stems ending in は
            # (ははは laughter, はは mother) keep their ha.
            rom = rom[:-2] + "wa"
        # 一日 = tsuitachi (1st of month) by default, but ichinichi
        # (one day) in duration contexts (…周期を一日で息しよう).
        if orig in ("一日", "一日で"):
            _prev = [q["orig"] for q in parts[:idx]]
            _prev_text = "".join(_prev)
            _nxt = parts[idx + 1]["orig"] if idx + 1 < len(parts) else ""
            _nxt2 = parts[idx + 2]["orig"] if idx + 2 < len(parts) else ""
            _dur = (
                "周期" in _prev_text
                or any(o.endswith("年") for o in _prev)
                or _prev_text.endswith("年")
            )
            # Collocation 一日で息… (in one day, breathe) is ichinichi
            # even when ASR line-splitting hid the 周期 context.
            _iki = (
                (orig == "一日" and _nxt.startswith("で") and _nxt2.startswith("息"))
                or (orig == "一日で" and _nxt.startswith("息"))
            )
            _de_ok = _nxt.startswith("で") or orig == "一日で"
            if _de_ok and (_dur or _iki):
                rom = "ichinichi" + rom[len("tsuitachi"):] if rom.startswith("tsuitachi") else rom
        # 君: pronoun (kimi) at sentence start / before a particle /
        # after verb-adjective endings; honorific suffix (kun) after a
        # name (pykakasi gives kun always).
        if orig == "君":
            prev = parts[idx - 1] if idx > 0 else None
            nxt = parts[idx + 1]["orig"] if idx + 1 < len(parts) else ""
            prev_is_name = bool(prev) and len(prev["orig"]) >= 2 and not prev["hira"].endswith(
                ("な", "い", "く", "る", "た", "だ", "ます", "です"))
            if prev_is_name:
                rom = "kun"
            elif idx == 0 or (nxt and nxt[0] in "がはのにへともをや") or (
                prev and prev["hira"] and prev["hira"][-1] in "なだた"
            ):
                rom = "kimi"
        v = re.findall(r"[aeiouāīūēō]", rom or "")
        if v:
            last_vowel = v[-1]
        roms.append(rom)
    # Cross-segment sokuon: a segment ending in っ/ッ (持っ|て, 作っ|て)
    # lost its doubling because the next kana is in the following
    # segment. Append that segment's first romaji consonant here so
    # the っ segment itself carries the geminate (mot+te).
    for idx in range(len(parts) - 1):
        if parts[idx]["hira"].endswith(("っ", "ッ")):
            nxt_rom = roms[idx + 1] or ""
            if nxt_rom and not re.match(r"[aeiouāīūēō]", nxt_rom):
                roms[idx] = (roms[idx] or "") + nxt_rom[0]
    groups = []
    pos = 0
    for p, rom in zip(parts, roms):
        orig = p["orig"]
        groups.append((orig, rom or None, pos, len(orig)))
        pos += len(orig)
    return _fix_digit_people_groups(groups, tables)
