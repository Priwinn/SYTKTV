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


# Standard Pronunciation Art.20 exceptions: ㄴ+ㄹ is pronounced ㄴ+ㄴ
# (not liquidized to ㄹ+ㄹ) in these Sino-Korean words (신문로 etc.).
_N_R_TO_N_WORDS = (
    "의견란", "임진란", "생산량", "결단력", "공권력", "동원령",
    "상견례", "횡단로", "이원론", "입원료", "구근류", "신문로",
)


def _hangul_run_romaji(run):
    """Port of extension hangulRunRomaji (contextual RR).

    Standard Pronunciation rules applied syllable-by-syllable: final
    neutralization, ㅎ handling, palatalization before ㅣ (Art.17),
    nasalization of obstruent finals before ㄴ/ㅁ (Art.18), ㄹ onset
    becoming ㄴ after nasal/obstruent finals (Art.19), liquidization
    of adjacent ㄴ/ㄹ (Art.20), double/single final liaison. ㄹ is
    r before a vowel and l before a consonant/finally; a ㄹ onset
    following a ㄹ coda (incl. liquidized ones) renders l, giving
    the RR ㄹㄹ -> ll transcription (설날 seollal, 빨리 ppalli).
    Tensification is not transcribed, per RR rules."""
    syl = []
    for ch in run:
        cp = ord(ch) - 0xAC00
        syl.append({"i": cp // 588, "m": (cp % 588) // 28, "f": cp % 28})
    # Boundary indices (left syllable of the pair) where ㄴ+ㄹ stays ㄴ+ㄴ.
    n_r_boundary = set()
    for word in _N_R_TO_N_WORDS:
        start = run.find(word)
        while start != -1:
            for off in range(len(word) - 1):
                a, b = syl[start + off], syl[start + off + 1]
                if a["f"] == 4 and b["i"] == 5:
                    n_r_boundary.add(start + off)
            start = run.find(word, start + 1)
    # 잡+히/혀 aspiration boundary (잡혀 [자펴] japyeo; nouns like 묵호
    # keep ㅎ, so this stays stem-specific).
    h_asp_boundary = {
        idx for idx in range(len(run) - 1)
        if run[idx] == "잡" and syl[idx]["f"] == 17
        and syl[idx + 1]["i"] == 18 and syl[idx + 1]["m"] in (6, 20)
    }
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
        # 2.5) Palatalization before ㅣ (Art.17): ㄷ/ㅌ/ㅅ finals move to
        # the next onset as ㅈ/ㅊ; ㄷ before 히 becomes ㅊ.
        if nxt is not None and nxt["m"] == 20:
            if nxt["i"] == 11 and s["f"] == 7:
                s["f"] = 0
                nxt["i"] = 12
            elif nxt["i"] == 11 and s["f"] in (25, 19):
                s["f"] = 0
                nxt["i"] = 14
            elif nxt["i"] == 11 and s["f"] == 13:
                s["f"] = 8
                nxt["i"] = 14
            elif nxt["i"] == 18 and s["f"] == 7:
                s["f"] = 0
                nxt["i"] = 14
        if idx in h_asp_boundary and nxt is not None:
            # 잡혀 -> 자펴: ㅂ+ㅎ merge to ㅍ (renders p, ㅎ dropped).
            s["f"] = 0
            nxt["i"] = 17
        # 3) Double-final liaison: second half moves to next onset.
        if s["f"] in _DOUBLE_FINAL and nxt is not None and nxt["i"] == 11:
            first, second = _DOUBLE_FINAL[s["f"]]
            s["f"] = first
            nxt["i"] = _FINAL_TO_INITIAL[second]
        # 4) Assimilation (Art.18-20):
        # - ㄹ onset after a final: ㄴ-final liquidizes to ㄹ (Art.20,
        #   unless an exception word), after ㅁ/ㅇ finals becomes ㄴ
        #   (Art.19), after ㄱ/ㅂ finals becomes ㄴ and the final
        #   nasalizes to ㅇ/ㅁ.
        # - Obstruent final (ㄱ/ㄷ/ㅂ) before a ㄴ/ㅁ onset nasalizes
        #   to ㅇ/ㄴ/ㅁ (Art.18).
        # - ㄹ final before a ㄴ onset: the ㄴ becomes ㄹ (Art.20).
        if nxt is not None:
            if nxt["i"] == 5:
                if s["f"] == 4:
                    if idx in n_r_boundary:
                        nxt["i"] = 2
                    else:
                        s["f"] = 8
                elif s["f"] in (16, 21):
                    nxt["i"] = 2
                elif s["f"] == 1:
                    s["f"] = 21
                    nxt["i"] = 2
                elif s["f"] == 17:
                    s["f"] = 16
                    nxt["i"] = 2
            elif nxt["i"] in (2, 6) and s["f"] in (1, 7, 17):
                s["f"] = {1: 21, 7: 4, 17: 16}[s["f"]]
            elif s["f"] == 8 and nxt["i"] == 2:
                nxt["i"] = 5
        # 5) Single-final liaison: final moves to next onset (except ㅇ).
        if nxt is not None and before_v and nxt["i"] == 11 and s["f"] not in (21, 0):
            nxt["i"] = _FINAL_TO_INITIAL[s["f"]]
            s["f"] = 0
    tokens = []
    for idx, s in enumerate(syl):
        # ㄹ onset after a ㄹ coda renders l (RR: ㄹㄹ -> ll).
        init = "l" if (s["i"] == 5 and idx > 0 and syl[idx - 1]["f"] == 8) else _INITIAL[s["i"]]
        tokens.append(init + _MEDIAL[s["m"]] + _CODa7.get(s["f"], _FINAL[s["f"]] or ""))
    return tokens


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
