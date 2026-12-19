"""Korean (hangul) Revised Romanization."""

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
