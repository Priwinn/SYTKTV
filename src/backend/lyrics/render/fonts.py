"""Font discovery, per-script metrics, and text width measurement."""
import os

_REPO_ROOT = os.path.dirname(
    os.path.dirname(
        os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )
    )
)

_pil_fonts = {}

# Rendered-advance factors measured against mpv/libass: most CJK fonts
# render at ~0.75-0.78x their nominal advance, while Windows KaiTi renders
# at ~1.0x when installed (its space is also full-width). Per-script
# measurement fonts match the \fn pinning and font actually used.
_USER_FONT_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA", ""), "Microsoft", "Windows", "Fonts"
)
_FONT_FILES = {
    "malgun": (r"C:\Windows\Fonts\malgunbd.ttf", r"C:\Windows\Fonts\malgun.ttf"),
    "han": (
        r"C:\Windows\Fonts\simkai.ttf",
        os.path.join(_USER_FONT_DIR, "simkai.ttf"),
        r"C:\Windows\Fonts\msyhbd.ttc",
    ),
    "kana": (r"C:\Windows\Fonts\YuGothB.ttc", r"C:\Windows\Fonts\YuGothR.ttc"),
    "arial": ("arial.ttf", r"C:\Windows\Fonts\arial.ttf"),
}
_FONT_FACTOR = {"malgun": 0.75, "han": 0.776, "kana": 0.77, "arial": 1.0}
_FONT_FAMILY = {"malgun": "Malgun Gothic", "han": "KaiTi", "kana": "Yu Gothic", "arial": "Arial"}

# Downloaded brush-calligraphy fonts (data/preprocess_models/fonts/) only
# resolvable by mpv once copied into C:\Windows\Fonts (mpv's embedded
# fontconfig ignores per-user dirs and FONTCONFIG_FILE). When present
# there they take precedence per script class.
_BRUSH_FONTS = {
    "han": ("MaShanZheng-Regular.ttf", "Ma Shan Zheng", 0.76),
    "kana": ("YujiSyuku-Regular.ttf", "Yuji Syuku", 0.76),
    "malgun": ("NanumBrushScript-Regular.ttf", "Nanum Brush Script", 0.75),
}
_font_spec_cache = {}


def _font_spec(cls):
    """(family, measurement files, render factor) for a script class,
    preferring installed brush-calligraphy fonts when available."""
    if cls in _font_spec_cache:
        return _font_spec_cache[cls]
    spec = (_FONT_FAMILY[cls], _FONT_FILES[cls], _FONT_FACTOR[cls])
    if cls == "han":
        kai = next(
            (
                p for p in (
                    r"C:\Windows\Fonts\simkai.ttf",
                    os.path.join(_USER_FONT_DIR, "simkai.ttf"),
                )
                if os.path.isfile(p)
            ),
            None,
        )
        if kai:
            spec = ("KaiTi", (kai,), 1.0)
        else:
            spec = ("KaiTi", (r"C:\Windows\Fonts\msyhbd.ttc",), 0.776)
    brush = _BRUSH_FONTS.get(cls)
    if brush:
        fname, family, factor = brush
        if os.path.exists(os.path.join(r"C:\Windows\Fonts", fname)):
            local = os.path.join(
                _REPO_ROOT, "data", "preprocess_models", "fonts", fname
            )
            files = (local, os.path.join(r"C:\Windows\Fonts", fname))
            spec = (family, files, factor)
    _font_spec_cache[cls] = spec
    return spec


def _char_script(ch):
    o = ord(ch)
    if 0xAC00 <= o <= 0xD7A3:
        return "malgun"
    if 0x3040 <= o <= 0x30FF or 0xFF66 <= o <= 0xFF9D:
        return "kana"
    if 0x3400 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF or 0x20000 <= o <= 0x2A6DF:
        return "han"
    return "arial"


def _line_font_key(text, family=None):
    """Font key for a line (event \\fn pinning). With a known song script
    family the whole track uses one CJK font (ja -> Yu Gothic for han and
    kana alike, ko -> Malgun, zh -> KaiTi for han); without one, fall
    back to the line's dominant script."""
    if family == "ja":
        return "kana"
    if family == "ko":
        return "malgun"
    if family == "zh":
        for ch in text or "":
            if _char_script(ch) == "han":
                return "han"
        for ch in text or "":
            if _char_script(ch) == "kana":
                return "kana"
        return "arial"
    counts = {}
    for ch in text or "":
        k = _char_script(ch)
        if k != "arial":
            counts[k] = counts.get(k, 0) + 1
    if not counts:
        return "arial"
    return max(counts.items(), key=lambda kv: kv[1])[0]


def _pil_font(script, size):
    key = (script, size)
    if key not in _pil_fonts:
        font = None
        try:
            from PIL import ImageFont

            for cand in _font_spec(script)[1]:
                try:
                    font = ImageFont.truetype(cand, size)
                    break
                except Exception:
                    continue
        except Exception:
            font = None
        _pil_fonts[key] = font
    return _pil_fonts[key]


def _text_width(s, size=52, cjk=None, script=None):
    """Rendered width (PlayRes px) of a string at font size, measured with
    the same per-script fonts mpv/libass renders (with empirical CJK
    scale factors). script forces one font ("yu"/"malgun"/"arial");
    cjk=True/False is the legacy forced-Yu/Arial shorthand."""
    if script is None and cjk is not None:
        script = "han" if cjk else "arial"
    if script is not None:
        font = _pil_font(script, size)
        if font is not None:
            try:
                return float(font.getlength(s)) * _font_spec(script)[2]
            except Exception:
                pass
    else:
        total = 0.0
        run, run_script = "", None
        ok = True
        for ch in s:
            k = _char_script(ch)
            if run and k != run_script:
                font = _pil_font(run_script, size)
                if font is None:
                    ok = False
                    break
                total += float(font.getlength(run)) * _font_spec(run_script)[2]
                run = ""
            run += ch
            run_script = k
        if ok and run:
            font = _pil_font(run_script, size)
            if font is not None:
                total += float(font.getlength(run)) * _font_spec(run_script)[2]
                return total
    import unicodedata

    scale = size / 52.0
    w = 0.0
    for ch in s:
        if ch == " ":
            w += 14.0
        elif unicodedata.east_asian_width(ch) in ("W", "F"):
            w += 52.0
        else:
            w += 27.0
    return w * scale
