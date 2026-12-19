"""Character-class predicates and kana lookup helpers."""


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
