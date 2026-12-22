"""Chinese pinyin ruby spacing/layout helper."""

import math

from backend.lyrics.render.fonts import _text_width

_RUBY_FS_ZH = 24


def _expand_text_for_ruby_zh(text, groups, font_key="han", ruby_key=None, ruby_fs=None):
    """Insert a uniform number of regular spaces between Han characters
    (chosen from the widest adjacent pinyin pair) so each fixed-size
    pinyin syllable fits in its Han cell without shrinking or overlapping,
    and stays centered over its character."""
    text = text or ""
    ruby_fs = ruby_fs or _RUBY_FS_ZH
    ruby_script = ruby_key or font_key
    space_w = _text_width(" ", 52, script=font_key) or 15.0
    infos = []
    # Always separate Han characters by at least one uniform regular space
    # when pinyin ruby is shown, then add more only when a wide adjacent
    # syllable pair needs extra room.
    uniform_n = 1
    for _base, reading, cs, clen in groups:
        seg = text[cs:cs + clen] if clen > 0 else ""
        syllables = [s for s in str(reading or "").split(" ") if s] if reading else []
        info = {
            "reading": reading, "cs": cs, "clen": clen, "seg": seg,
            "syllables": syllables, "mode": "none",
        }
        if reading and clen > 0:
            if clen > 1 and len(syllables) == clen:
                info["mode"] = "uniform"
                cw = [_text_width(ch, 52, script=font_key) for ch in seg]
                sw = [_text_width(s, ruby_fs, script=ruby_script) for s in syllables]
                for k in range(clen - 1):
                    need = (
                        (sw[k] + sw[k + 1]) * 0.5 + 1.0
                        - (cw[k] + cw[k + 1]) * 0.5
                    ) / space_w
                    if need > 0:
                        uniform_n = max(uniform_n, int(math.ceil(need - 0.02)))
            elif clen == 1:
                info["mode"] = "single"
            else:
                info["mode"] = "average"
        infos.append(info)
    uniform_n = max(0, min(4, uniform_n))
    ins_before = [0] * (len(text) + 1)
    parts, spans = [], []
    pos = 0
    out_len = 0
    for info in infos:
        cs, clen, seg = info["cs"], info["clen"], info["seg"]
        reading, mode = info["reading"], info["mode"]
        head = text[pos:cs]
        parts.append(head)
        out_len += len(head)
        if not reading or clen <= 0:
            parts.append(seg)
            out_len += len(seg)
        elif mode == "uniform":
            n = uniform_n
            if n > 0:
                for k in range(1, clen):
                    ins_before[cs + k] += n
                exp = (" " * n).join(list(seg))
            else:
                exp = seg
            spans.append((out_len, len(exp), reading))
            parts.append(exp)
            out_len += len(exp)
        elif mode == "single":
            rw = _text_width(reading, ruby_fs, script=ruby_script)
            cw = _text_width(seg, 52, script=font_key)
            extra = (rw - cw) * 0.92
            n = int(round(extra / space_w)) if extra > 0 else 0
            before = n // 2
            ins_before[cs] += before
            ins_before[cs + clen] += n - before
            exp = " " * before + seg + " " * (n - before)
            spans.append((out_len, len(exp), reading))
            parts.append(exp)
            out_len += len(exp)
        else:
            rw = _text_width(reading, ruby_fs, script=ruby_script)
            sw_seg = _text_width(seg, 52, script=font_key)
            extra = (rw - sw_seg) * 0.92
            if extra > 0 and clen > 1:
                n = int(round(extra / ((clen - 1) * space_w)))
                if n > 0:
                    for k in range(1, clen):
                        ins_before[cs + k] += n
                    exp = (" " * n).join(list(seg))
                else:
                    exp = seg
            elif extra > 0:
                n = int(round(extra / space_w))
                before = n // 2
                ins_before[cs] += before
                ins_before[cs + clen] += n - before
                exp = " " * before + seg + " " * (n - before)
            else:
                exp = seg
            spans.append((out_len, len(exp), reading))
            parts.append(exp)
            out_len += len(exp)
        pos = cs + clen
    parts.append(text[pos:])
    return "".join(parts), spans, ins_before
