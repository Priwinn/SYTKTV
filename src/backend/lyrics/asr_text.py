"""ASR text tokenization, phonetic alignment keys, and script guards."""

import re
import threading
import unicodedata


def _asr_lang_base(language):
    return str(language or "").lower().split("-")[0]


def _asr_is_cjk_ch(ch):
    o = ord(ch)
    return (
        0x3040 <= o <= 0x30FF
        or 0x3400 <= o <= 0x9FFF
        or 0xF900 <= o <= 0xFAFF
        or 0x20000 <= o <= 0x2A6DF
    )


def _asr_tokenize_line(text, lang_base):
    """Split corrected lyric text into word tokens: whitespace words for
    Latin/Korean, characters for Chinese/Japanese (matching Cohere ASR
    word granularity for karaoke)."""
    text = unicodedata.normalize("NFKC", text or "").strip()
    if not text:
        return []
    if lang_base in ("zh", "ja"):
        tokens, buf = [], ""
        for ch in text:
            if ch.isspace():
                if buf:
                    tokens.append(buf)
                    buf = ""
                continue
            if _asr_is_cjk_ch(ch):
                if buf:
                    tokens.append(buf)
                    buf = ""
                tokens.append(ch)
            elif ch.isalnum() or ch in "'’":
                buf += ch
            # punctuation is dropped in CJK tokens (matches Cohere output)
        if buf:
            tokens.append(buf)
        return tokens
    return text.split()


def _asr_norm_token(tok):
    s = unicodedata.normalize("NFKC", tok or "").lower()
    return "".join(ch for ch in s if ch.isalnum())


def _asr_strip_tone(s):
    return "".join(
        ch for ch in unicodedata.normalize("NFD", s or "")
        if unicodedata.category(ch) != "Mn"
    )


def _asr_align_keys(tokens, lang_base):
    """Produce phonetic/normalized alignment keys per token.

    - zh Hanzi -> toneless pinyin
    - ja Kanji/Kana -> normalized romaji
    - ko Hangul -> NFD jamo decomposition (partial syllable similarity)
    - others -> lowercase NFKC alphanumeric
    """
    keys = []
    cache = {}
    for tok in tokens:
        if tok in cache:
            keys.append(cache[tok])
            continue
        has_han = any(
            0x3400 <= ord(c) <= 0x9FFF or 0xF900 <= ord(c) <= 0xFAFF
            for c in tok
        )
        has_kana = any(
            0x3040 <= ord(c) <= 0x30FF or 0xFF66 <= ord(c) <= 0xFF9D
            for c in tok
        )
        has_hangul = any(0xAC00 <= ord(c) <= 0xD7A3 for c in tok)

        if lang_base == "zh" and has_han:
            try:
                from backend.services.romanization import romanize_groups

                out = ""
                for base, reading, _s, _l in romanize_groups(tok, "zh"):
                    if reading:
                        out += _asr_strip_tone(reading).replace(" ", "")
                    else:
                        out += _asr_norm_token(base)
                key = out or _asr_norm_token(tok)
            except Exception:
                key = _asr_norm_token(tok)
        elif lang_base == "ja" and (has_han or has_kana):
            if tok in ("は", "ハ"):
                key = "ha"
            elif tok in ("へ", "ヘ"):
                key = "he"
            else:
                try:
                    from backend.services.romanization import romanize_groups

                    out = ""
                    for base, reading, _s, _l in romanize_groups(tok, "ja"):
                        out += _asr_norm_token(reading or base)
                    key = out or _asr_norm_token(tok)
                except Exception:
                    key = _asr_norm_token(tok)
        elif has_hangul:
            s = unicodedata.normalize("NFKC", tok or "").lower()
            decomposed = "".join(
                ch for ch in unicodedata.normalize("NFD", s)
                if ch.isalnum() or (0x1100 <= ord(ch) <= 0x11FF)
            )
            key = decomposed or _asr_norm_token(tok)
        else:
            key = _asr_norm_token(tok)
        cache[tok] = key
        keys.append(key)
    return keys


def _norm_script_text(text):
    return "".join(
        ch for ch in unicodedata.normalize("NFKC", text or "").lower()
        if ch.isalnum()
    )


def _has_stray_latin_in_cjk(corr_text, raw_text, lrc_norm):
    """Detect stray single-letter Latin artifacts like 'A' inside CJK lines."""
    cjk_cnt = sum(1 for ch in corr_text if _asr_is_cjk_ch(ch) or 0xAC00 <= ord(ch) <= 0xD7A3)
    if cjk_cnt < 3:
        return False
    latin_tokens = re.findall(r"[A-Za-z]+", corr_text)
    raw_latin = set(w.lower() for w in re.findall(r"[A-Za-z]+", raw_text))
    for lt in latin_tokens:
        low = lt.lower()
        if len(lt) == 1 and low not in raw_latin and low not in (lrc_norm or ""):
            return True
    return False


_OPENCC_T2S = None
_OPENCC_LOCK = threading.Lock()


def _zh_to_simplified(text):
    """Deterministically convert Traditional Chinese to Simplified Chinese."""
    s = str(text or "")
    if not s:
        return s
    global _OPENCC_T2S
    if _OPENCC_T2S is None:
        with _OPENCC_LOCK:
            if _OPENCC_T2S is None:
                try:
                    from opencc import OpenCC

                    _OPENCC_T2S = OpenCC("t2s")
                except Exception:
                    _OPENCC_T2S = False
    if _OPENCC_T2S:
        try:
            s = _OPENCC_T2S.convert(s)
        except Exception:
            pass
    # OpenCC t2s leaves 著 unchanged (for 著作/著名); in lyrics 著 after verbs
    # (哭著/說著/看著) is almost always Simplified 着.
    return re.sub(
        r"(?<![显顯原名编編合论論巨专專])著(?![名作称稱述])",
        "着",
        s,
    )
