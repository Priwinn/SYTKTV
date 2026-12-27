"""Palette, scaling, QSS and small rendering helpers for the Qt UI."""

from __future__ import annotations

import io
import math
import os
import tempfile

from PIL import Image, ImageDraw
from PySide6.QtGui import QColor, QFont, QPixmap


# Refined slate palette matching the approved PySide6 mockup.
BG = "#141f2e"
PANEL = "#1d2c40"
CARD = "#24374e"
FIELD = "#132033"
EDGE = "#334b66"
TREE_BG = "#192739"
# Segoe UI has no Chinese characters. Without a named fallback, Windows draws
# simplified-only characters in a different font from the others in a title.
UI_FONTS = ["Segoe UI", "Microsoft YaHei UI"]
UI_FONT_CSS = ", ".join(f'"{name}"' for name in UI_FONTS)

FG = "#f1f5f9"
DIM = "#93a4bd"
CYAN = "#22d3ee"
PINK = "#f472b6"
GREEN = "#22c55e"
RED = "#ef4444"

_CAT_PALETTE = {
    "yt_raw": ("#5b144d", "#451039", "#f0abfc"),
    "yt_pre": ("#dc2626", "#b91c1c", "#ffffff"),
    "sp_raw": ("#103a2b", "#0b2a1f", "#86efac"),
    "sp_pre": ("#16a34a", "#15803d", "#ffffff"),
}

LEGEND = [
    ("YT raw", "#5b144d", "#f0abfc"),
    ("YT ready", "#dc2626", "#ffffff"),
    ("Spotify raw", "#103a2b", "#86efac"),
    ("Spotify ready", "#16a34a", "#ffffff"),
]

# Global size multiplier for the Qt UI. The base was tuned on the reference
# logical available area below; other screens scale by area (linear diagonal)
# so layout proportions stay consistent across resolutions and OS DPI scales.
_BASE_UI_SCALE = 1.5
_REF_SCREEN_W = 2048.0
_REF_SCREEN_H = 1104.0
_MIN_UI_SCALE = 0.85
_MAX_UI_SCALE = 3.0
UI_SCALE = _BASE_UI_SCALE


def _scale_for_geometry(width, height) -> float:
    """Return a linear UI scale matching the target logical screen area."""
    try:
        w = float(width)
        h = float(height)
    except Exception:
        return _BASE_UI_SCALE
    if w <= 0 or h <= 0:
        return _BASE_UI_SCALE
    ratio = math.sqrt((w * h) / (_REF_SCREEN_W * _REF_SCREEN_H))
    return max(_MIN_UI_SCALE, min(_MAX_UI_SCALE, _BASE_UI_SCALE * ratio))


def _set_ui_scale(scale) -> float:
    global UI_SCALE
    try:
        value = float(scale)
    except Exception:
        value = _BASE_UI_SCALE
    UI_SCALE = max(_MIN_UI_SCALE, min(_MAX_UI_SCALE, value))
    return UI_SCALE


def apply_ui_scale_for_screen(screen) -> float:
    """Set the global UI scale from a screen's available geometry."""
    try:
        if screen is not None:
            geo = screen.availableGeometry()
            if geo.width() > 0 and geo.height() > 0:
                return _set_ui_scale(_scale_for_geometry(geo.width(), geo.height()))
    except Exception:
        pass
    return _set_ui_scale(_BASE_UI_SCALE)


def _ui_scale() -> float:
    return UI_SCALE


def _s(value) -> int:
    return max(1, int(float(value) * UI_SCALE + 0.5))


def _report(context: str, err: Exception) -> None:
    print(f"[Menu] {context}: {err}")


def _shade_hex(color: str, factor: int = 125) -> str:
    """Return a darker hex variant of ``color`` (QColor darker factor)."""
    c = QColor(color)
    if not c.isValid():
        return color
    return c.darker(max(100, int(factor))).name()


def _pil_to_pixmap(img: Image.Image, dpr: float = 2.0) -> QPixmap:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    pm = QPixmap()
    pm.loadFromData(buf.getvalue(), "PNG")
    pm.setDevicePixelRatio(float(dpr))
    return pm


def _assets_dir() -> str:
    path = os.path.join(tempfile.gettempdir(), "sytktv_qt_assets")
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        pass
    return path


def _ensure_chevron_assets() -> tuple[str, str]:
    folder = _assets_dir()
    down_path = os.path.join(folder, "chevron_down.png")
    right_path = os.path.join(folder, "chevron_right.png")
    for path, down in ((down_path, True), (right_path, False)):
        if os.path.exists(path):
            continue
        try:
            im = Image.new("RGBA", (24, 24), (0, 0, 0, 0))
            d = ImageDraw.Draw(im)
            if down:
                d.line([(6, 9), (12, 15), (18, 9)], fill=(147, 164, 189, 255), width=3, joint="curve")
            else:
                d.line([(9, 6), (15, 12), (9, 18)], fill=(147, 164, 189, 255), width=3, joint="curve")
            im.save(path)
        except Exception:
            pass
    return down_path, right_path


def ui_font(px: int) -> QFont:
    font = QFont()
    font.setFamilies(UI_FONTS)
    font.setPixelSize(px)
    return font


def _build_qss(down_path: str | None = None) -> str:
    arrow = down_path.replace("\\", "/") if down_path and os.path.exists(down_path) else ""
    arrow_rule = (
        f"image: url({arrow}); width: {_s(12)}px; height: {_s(12)}px;"
        if arrow else ""
    )
    return f"""
QWidget#root, QWidget#content {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #091320, stop:0.5 #0f1e30, stop:1 #172b40);
}}
QScrollArea#mainScroll, QScrollArea#leftScroll {{ background: transparent; border: none; }}
QFrame#card {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #263d56, stop:0.45 #1f334a, stop:1 #17283b);
    border: 1px solid #3b5878;
    border-radius: {_s(9)}px;
}}
QFrame#card[collapsed="true"] {{ border-radius: {_s(9)}px; }}
QFrame#tableCard {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #1d3046, stop:1 #132235);
    border: 1px solid #304b67;
    border-radius: {_s(8)}px;
}}
QFrame#qrCard {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #28425d, stop:1 #1a2c41);
    border: 1px solid #456586;
    border-radius: {_s(8)}px;
}}

QLabel {{ background: transparent; color: {FG}; font-family: {UI_FONT_CSS}; }}
QLabel#caption {{ color: #9db2cc; font-size: {_s(11)}px; font-weight: 700; }}
QLabel#fieldCaption {{ color: #9db2cc; font-size: {_s(10)}px; font-weight: 700; }}
QLabel#legendTitle {{ color: #9db2cc; font-size: {_s(11)}px; font-weight: 700; }}

QPushButton {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #375473, stop:0.5 #2b4360, stop:1 #21364e);
    color: #f3f7ff; border: 1px solid #4b6b8c;
    border-radius: {_s(5)}px; padding: 0px; font-family: {UI_FONT_CSS};
    font-size: {_s(15)}px; font-weight: 700;
}}
QPushButton:hover {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #45678d, stop:0.5 #365577, stop:1 #29445f);
    border-color: #7098bc;
}}
QPushButton:pressed {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #1d3046, stop:1 #18283b);
    border-color: #5b80a3;
}}
QPushButton:focus {{ border-color: #67e8f9; }}
QPushButton#pink {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #f472b6, stop:0.5 #ec4899, stop:1 #be185d);
    border-color: #f9a8d4; color: #ffffff;
}}
QPushButton#pink:hover {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #f9a8d4, stop:0.5 #f472b6, stop:1 #db2777);
    border-color: #fbcfe8;
}}
QPushButton#pink:pressed {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #be185d, stop:1 #9d174d);
}}
QPushButton#danger {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #ef4444, stop:0.5 #dc2626, stop:1 #b91c1c);
    border-color: #fca5a5; color: #ffffff;
}}
QPushButton#danger:hover {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #f87171, stop:0.5 #ef4444, stop:1 #dc2626);
    border-color: #fecaca;
}}
QPushButton#go {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #34d399, stop:0.5 #10b981, stop:1 #047857);
    border-color: #6ee7b7; color: #ffffff;
}}
QPushButton#go:hover {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #6ee7b7, stop:0.5 #34d399, stop:1 #059669);
    border-color: #a7f3d0;
}}
QPushButton#mini {{ border-radius: {_s(4)}px; font-size: {_s(12)}px; }}
QPushButton#cornerQuit {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #dc2626, stop:0.6 #b91c1c, stop:1 #7f1d1d);
    color: #fee2e2; border: 1px solid #fca5a5;
    border-radius: {_s(2.5)}px; padding: 0px; font-family: {UI_FONT_CSS};
    font-size: {_s(16)}px; font-weight: 700;
}}
QPushButton#cornerQuit:hover {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #f87171, stop:1 #dc2626);
    color: #ffffff; border-color: #fee2e2;
}}
QPushButton#cornerQuit:pressed {{ background: #991b1b; }}
QPushButton#cornerSwap {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #38bdf8, stop:0.6 #0284c7, stop:1 #075985);
    border: 1px solid #7dd3fc;
    border-radius: {_s(2.5)}px; padding: 0px;
}}
QPushButton#cornerSwap:hover {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #7dd3fc, stop:1 #0ea5e9);
    border-color: #bae6fd;
}}
QPushButton#cornerSwap:pressed {{ background: #0369a1; }}
QPushButton#step {{ border-radius: {_s(5)}px; font-size: {_s(15)}px; }}
QPushButton#advHeader {{
    background: transparent; color: {FG}; border: none; padding: 0px;
    text-align: left; font-size: {_s(11)}px; font-weight: 700;
}}
QPushButton#advHeader:hover {{ color: {CYAN}; }}
QPushButton#advHeader:pressed {{ color: {DIM}; }}

QComboBox {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #0d192a, stop:1 #132439);
    color: {FG}; border: 1px solid #36516f;
    border-radius: {_s(5)}px; padding: 0px {_s(10)}px; font-family: {UI_FONT_CSS};
    font-size: {_s(13)}px; font-weight: 600;
}}
QComboBox:hover {{ border-color: #5e83a8; }}
QComboBox:focus {{ border-color: {CYAN}; }}
QComboBox::drop-down {{ border: none; width: {_s(28)}px; }}
QComboBox::down-arrow {{ {arrow_rule} }}
QComboBox QAbstractItemView {{
    background: #101d2e; color: {FG}; border: 1px solid #456482;
    selection-background-color: #2b4a68; selection-color: #ffffff; outline: none;
}}
QComboBox QAbstractItemView::item {{
    min-height: {_s(24)}px; padding: {_s(3)}px {_s(8)}px;
}}

QLineEdit {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #0d192a, stop:1 #132439);
    color: {FG}; border: 1px solid #36516f;
    border-radius: {_s(4.5)}px; padding: 0px {_s(9)}px; font-family: {UI_FONT_CSS};
    font-size: {_s(13)}px; selection-background-color: #0ea5b7;
}}
QLineEdit:hover {{ border-color: #5e83a8; }}
QLineEdit:focus {{ border-color: {CYAN}; }}

QSlider {{ background: transparent; border: none; }}

QScrollBar:vertical {{
    background: transparent; width: {_s(10)}px; margin: {_s(2)}px;
}}
QScrollBar::handle:vertical {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #3a5878, stop:1 #4d7195);
    border: 1px solid #5d82a6;
    border-radius: {_s(2)}px; min-height: {_s(30)}px;
}}
QScrollBar::handle:vertical:hover {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #4a6b8d, stop:1 #628ab1);
}}
QScrollBar::handle:vertical:disabled {{ background: transparent; border: none; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}

QToolTip {{
    background: #101d2e; color: {FG}; border: 1px solid #4f7091;
    border-radius: {_s(4)}px;
    padding: {_s(4)}px {_s(6)}px; font-family: {UI_FONT_CSS}; font-size: {_s(12)}px;
}}
"""
