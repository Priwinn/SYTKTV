"""PySide6 Next Up window for playlist player.

Player-facing API: ``Menu(player)`` with ``start()``, ``stop()`` and
``schedule_update(queue)``.
"""

from __future__ import annotations

import io
import os
import tempfile
import threading
import time
from typing import Optional

from PIL import Image, ImageDraw

from PySide6.QtCore import (
    QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal,
)
from PySide6.QtGui import (
    QColor, QFont, QFontMetrics, QGuiApplication, QLinearGradient,
    QPainter, QPainterPath, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractScrollArea, QApplication, QComboBox, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLayout, QLineEdit, QProxyStyle, QPushButton,
    QScrollArea, QScrollBar, QSizePolicy, QSlider, QStyle, QVBoxLayout,
    QWidget,
)

from backend.services.cohere_config import (
    ASR_MODEL_DEFAULT,
    COHERE_MODEL_OPTIONS,
    cohere_model_label,
    normalize_cohere_model,
)
from backend.services.separator_config import (
    SEPARATOR_PRESETS,
    normalize_separator_preset,
    separator_preset_label,
)
from backend.services.media_ids import spotify_track_id, youtube_video_id
from ui.window_utils import (
    _latest_queue_tracks,
    _make_brand_icon,
    _make_qr_images,
)


# Refined slate palette matching the approved PySide6 mockup.
BG = "#141f2e"
PANEL = "#1d2c40"
CARD = "#24374e"
FIELD = "#132033"
EDGE = "#334b66"
TREE_BG = "#192739"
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
    ("YouTube unprocessed", "#5b144d", "#f0abfc"),
    ("YouTube processed", "#dc2626", "#ffffff"),
    ("Spotify unprocessed", "#103a2b", "#86efac"),
    ("Spotify processed", "#16a34a", "#ffffff"),
]

# Global size multiplier for the Qt UI.
UI_SCALE = 1.5


def _s(value) -> int:
    return max(1, int(float(value) * UI_SCALE + 0.5))


def _report(context: str, err: Exception) -> None:
    print(f"[Menu] {context}: {err}")


def _pil_to_pixmap(img: Image.Image, dpr: float = 2.0) -> QPixmap:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    pm = QPixmap()
    pm.loadFromData(buf.getvalue(), "PNG")
    pm.setDevicePixelRatio(float(dpr))
    return pm


def _queue_col_layout(row_w: float, show_adder: bool):
    delete_reserve = float(_s(30))
    avail = max(float(_s(80)), row_w - delete_reserve)
    if show_adder:
        idx_w = max(float(_s(34)), avail * 0.04)
        title_w = max(float(_s(100)), avail * 0.46)
        artist_w = max(float(_s(80)), avail * 0.30)
        adder_w = max(float(_s(50)), avail - idx_w - title_w - artist_w)
        return [
            ("idx", 0.0, idx_w),
            ("title", idx_w, title_w),
            ("artist", idx_w + title_w, artist_w),
            ("adder", idx_w + title_w + artist_w, adder_w),
        ]
    idx_w = max(float(_s(34)), avail * 0.04)
    title_w = max(float(_s(120)), avail * 0.54)
    artist_w = max(float(_s(90)), avail - idx_w - title_w)
    return [
        ("idx", 0.0, idx_w),
        ("title", idx_w, title_w),
        ("artist", idx_w + title_w, artist_w),
    ]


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


def _build_qss(down_path: str | None = None) -> str:
    arrow = down_path.replace("\\", "/") if down_path and os.path.exists(down_path) else ""
    arrow_rule = (
        f"image: url({arrow}); width: {_s(12)}px; height: {_s(12)}px;"
        if arrow else ""
    )
    return f"""
QWidget#root, QWidget#content {{ background: {BG}; }}
QScrollArea#mainScroll {{ background: {BG}; border: none; }}
QFrame#card {{ background: {PANEL}; border: {_s(1)}px solid {EDGE}; border-radius: {_s(18)}px; }}
QFrame#tableCard {{ background: {TREE_BG}; border: {_s(1)}px solid {EDGE}; border-radius: {_s(16)}px; }}
QFrame#qrCard {{ background: {PANEL}; border: {_s(1)}px solid {EDGE}; border-radius: {_s(16)}px; }}

QLabel {{ background: transparent; color: {FG}; font-family: "Segoe UI"; }}
QLabel#caption {{ color: {DIM}; font-size: {_s(11)}px; font-weight: 700; }}
QLabel#legendTitle {{ color: {DIM}; font-size: {_s(11)}px; font-weight: 700; }}

QPushButton {{
    background: #2b4059; color: #eef2ff; border: {_s(1)}px solid #3b506a;
    border-radius: {_s(10)}px; padding: 0px; font-family: "Segoe UI";
    font-size: {_s(15)}px; font-weight: 700;
}}
QPushButton:hover {{ background: #36506e; border-color: #587697; }}
QPushButton:pressed {{ background: #22344b; border-color: #587697; }}
QPushButton#pink {{ background: #db2777; color: #ffffff; }}
QPushButton#pink:hover {{ background: #ec4899; }}
QPushButton#danger {{ background: #7f1d2d; color: #fecdd3; }}
QPushButton#danger:hover {{ background: #9f2a3c; }}
QPushButton#go {{ background: #059669; color: #ffffff; }}
QPushButton#go:hover {{ background: #10b981; }}
QPushButton#mini {{ border-radius: {_s(10)}px; font-size: {_s(12)}px; }}
QPushButton#step {{ border-radius: {_s(10)}px; font-size: {_s(15)}px; }}
QPushButton#advHeader {{
    background: transparent; color: {FG}; border: none; padding: 0px;
    text-align: left; font-size: {_s(15)}px; font-weight: 700;
}}
QPushButton#advHeader:hover {{ color: {CYAN}; }}
QPushButton#advHeader:pressed {{ color: {DIM}; }}

QComboBox {{
    background: {FIELD}; color: {FG}; border: {_s(1)}px solid #3b506a;
    border-radius: {_s(10)}px; padding: 0px {_s(10)}px; font-family: "Segoe UI";
    font-size: {_s(13)}px; font-weight: 600;
}}
QComboBox:hover {{ border-color: #587697; }}
QComboBox::drop-down {{ border: none; width: {_s(28)}px; }}
QComboBox::down-arrow {{ {arrow_rule} }}
QComboBox QAbstractItemView {{
    background: {FIELD}; color: {FG}; border: {_s(1)}px solid #3b506a;
    selection-background-color: #2a3f58; outline: none;
}}
QComboBox QAbstractItemView::item {{
    min-height: {_s(24)}px; padding: {_s(3)}px {_s(8)}px;
}}

QLineEdit {{
    background: {FIELD}; color: {FG}; border: {_s(1)}px solid #3b506a;
    border-radius: {_s(9)}px; padding: 0px {_s(9)}px; font-family: "Segoe UI";
    font-size: {_s(13)}px; selection-background-color: #0ea5b7;
}}
QLineEdit:focus {{ border-color: {CYAN}; }}

QSlider {{ background: transparent; border: none; }}

QScrollBar:vertical {{
    background: transparent; width: {_s(10)}px; margin: {_s(2)}px;
}}
QScrollBar::handle:vertical {{
    background: #3a5068; border-radius: {_s(4)}px; min-height: {_s(30)}px;
}}
QScrollBar::handle:vertical:hover {{ background: #4c6685; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}

QToolTip {{
    background: #132033; color: {FG}; border: {_s(1)}px solid #3b506a;
    padding: {_s(4)}px {_s(6)}px; font-family: "Segoe UI"; font-size: {_s(12)}px;
}}
"""


class _UpdateRelay(QObject):
    updated = Signal(object)


class _RootWindow(QWidget):
    def __init__(self, on_close):
        super().__init__()
        self._on_close = on_close

    def closeEvent(self, event):
        try:
            if self._on_close:
                self._on_close()
        except Exception:
            pass
        event.accept()


class _ResizeHook(QObject):
    def __init__(self, widget: QWidget, callback):
        super().__init__(widget)
        self._cb = callback
        widget.installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize:
            try:
                self._cb()
            except Exception:
                pass
        return False


class GradientStrip(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(_s(5))
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        g = QLinearGradient(0, 0, self.width(), 0)
        g.setColorAt(0.0, QColor(CYAN))
        g.setColorAt(0.5, QColor("#818cf8"))
        g.setColorAt(1.0, QColor(PINK))
        path = QPainterPath()
        h = float(self.height())
        path.addRoundedRect(QRectF(0, 0, self.width(), h), h / 2.0, h / 2.0)
        p.fillPath(path, g)


class _DropDownStyle(QProxyStyle):
    """Fusion-based style that always drops combo lists below their field
    instead of using Fusion's overlay popup-menu placement."""

    def __init__(self):
        super().__init__("Fusion")

    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.SH_ComboBox_Popup:
            return 0
        return super().styleHint(hint, option, widget, returnData)


class ReliableComboBox(QComboBox):
    """QComboBox variant used across the Qt UI (standard Qt click/dropdown
    behavior; dropdown direction is fixed by _DropDownStyle below)."""


class FlowLayout(QLayout):
    """Simple wrapping layout that centers each row of widgets."""

    def __init__(self, parent=None, h_spacing=12, v_spacing=10):
        super().__init__(parent)
        self._items = []
        self._h = int(h_spacing)
        self._v = int(v_spacing)
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, int(width), 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect, test_only):
        m = self.contentsMargins()
        left = rect.x() + m.left()
        right = rect.x() + rect.width() - m.right()
        avail = max(1, right - left)
        rows = []
        row = []
        row_w = 0
        for item in self._items:
            hint = item.sizeHint()
            w = hint.width()
            if row and row_w + self._h + w > avail:
                rows.append((row, row_w))
                row = []
                row_w = 0
            if row:
                row_w += self._h
            row.append(item)
            row_w += w
        if row:
            rows.append((row, row_w))
        y = rect.y() + m.top()
        for row_items, total_w in rows:
            x = left + max(0, (avail - total_w) // 2)
            line_h = max(item.sizeHint().height() for item in row_items)
            for item in row_items:
                sz = item.sizeHint()
                if not test_only:
                    yy = y + (line_h - sz.height()) // 2
                    item.setGeometry(QRect(QPoint(x, yy), sz))
                x += sz.width() + self._h
            y += line_h + self._v
        result_h = y - self._v + m.bottom() - rect.y() if rows else m.top() + m.bottom()
        return max(0, result_h)


class ThinSlider(QSlider):
    """Thin borderless slider with a compact knob and custom painting.

    The knob center travels from the center of the left rounded track end to
    the center of the right rounded track end (rather than the knob edges
    reaching the widget edges)."""

    def __init__(self, accent: str = CYAN, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self._accent = QColor(accent)
        self._track_h = float(_s(4))
        self._knob_d = float(_s(12))
        self._dragging = False
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(_s(18))
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.valueChanged.connect(self.update)
        self.rangeChanged.connect(self.update)

    def set_accent(self, color: str):
        self._accent = QColor(color)
        self.update()

    def _x_from_value(self, value) -> float:
        r = self._knob_d / 2.0
        span = max(0.0, float(self.width()) - self._knob_d)
        rng = float(self.maximum() - self.minimum())
        frac = 0.5 if rng <= 0 else (float(value) - self.minimum()) / rng
        frac = max(0.0, min(1.0, frac))
        return r + frac * span

    def _value_from_x(self, x: float) -> int:
        r = self._knob_d / 2.0
        span = max(1.0, float(self.width()) - self._knob_d)
        frac = max(0.0, min(1.0, (float(x) - r) / span))
        return int(round(self.minimum() + frac * (self.maximum() - self.minimum())))

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._dragging = True
            self.setSliderDown(True)
            self.setValue(self._value_from_x(event.position().x()))
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._dragging and (event.buttons() & Qt.LeftButton):
            self.setValue(self._value_from_x(event.position().x()))
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._dragging:
            self._dragging = False
            self.setSliderDown(False)
            self.setValue(self._value_from_x(event.position().x()))
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w = float(self.width())
        h = float(self.height())
        th = self._track_h
        r = self._knob_d / 2.0
        pad = (self._knob_d - th) / 2.0
        cy = h / 2.0
        x0 = pad
        x1 = max(x0, w - pad)
        rad = th / 2.0
        p.setPen(Qt.NoPen)
        # Thin, borderless rail.
        p.setBrush(QColor("#3a4e68"))
        p.drawRoundedRect(QRectF(x0, cy - th / 2.0, x1 - x0, th), rad, rad)
        # Filled portion up to the knob.
        cx = self._x_from_value(self.value())
        fw = max(0.0, cx - x0)
        if fw > 0.0:
            p.setBrush(self._accent)
            p.drawRoundedRect(QRectF(x0, cy - th / 2.0, fw, th), rad, rad)
        # Borderless dial, centered on the rounded rail ends at the extremes.
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QPointF(cx, cy), r, r)


class ScrollingLine(QWidget):
    """Single-line header with a pinned prefix and auto-scrolling text."""

    def __init__(self, prefix: str, prefix_color: str, font_px: int = 29, parent=None):
        super().__init__(parent)
        self._prefix = prefix
        self._prefix_color = QColor(prefix_color)
        self._text = ""
        self._font = QFont("Segoe UI")
        self._font.setPixelSize(int(font_px))
        self._font.setWeight(QFont.Bold)
        self._fm = QFontMetrics(self._font)
        self._offset = 0.0
        self._gap_text = float(_s(80))
        self._gap_prefix = float(_s(10))
        self._edge_pad = float(_s(4))
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._tick)
        self.setFixedHeight(max(_s(36), self._fm.height() + _s(7)))
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_text(self, text: str):
        text = str(text or "")
        if text == self._text:
            return
        self._text = text
        self._offset = 0.0
        self._update_anim()
        self.update()

    def _metrics(self):
        w = max(1, self.width())
        pfx_w = float(self._fm.horizontalAdvance(self._prefix))
        content_x = pfx_w + self._gap_prefix
        avail = max(1.0, w - content_x)
        tw = float(max(1, self._fm.horizontalAdvance(self._text)))
        return w, content_x, avail, tw

    def _overflowing(self) -> bool:
        _w, _cx, avail, tw = self._metrics()
        return tw > avail - self._edge_pad

    def _update_anim(self):
        try:
            if self.isVisible() and self._overflowing():
                if not self._timer.isActive():
                    self._timer.start()
            else:
                self._timer.stop()
        except Exception:
            pass

    def _tick(self):
        try:
            _w, _cx, avail, tw = self._metrics()
            if tw <= avail - self._edge_pad or not self._text:
                self._timer.stop()
                self.update()
                return
            cycle = tw + self._gap_text
            self._offset += 2.5 * UI_SCALE
            if self._offset >= cycle:
                self._offset -= cycle
            self.update()
        except Exception:
            pass

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_anim()

    def showEvent(self, event):
        super().showEvent(event)
        self._update_anim()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        w = self.width()
        h = self.height()
        p.fillRect(self.rect(), QColor(BG))
        p.setFont(self._font)
        fm = self._fm
        baseline = (h - fm.height()) / 2.0 + fm.ascent()
        pfx_w = fm.horizontalAdvance(self._prefix)
        p.setPen(self._prefix_color)
        p.drawText(QPointF(0, baseline), self._prefix)
        content_x = pfx_w + self._gap_prefix
        avail = max(1.0, w - content_x)
        if not self._text:
            return
        p.save()
        p.setClipRect(QRectF(content_x, 0, avail, h))
        tw = float(max(1, fm.horizontalAdvance(self._text)))
        p.setPen(QColor(FG))
        if tw <= avail - self._edge_pad:
            x = content_x + max(0.0, (avail - tw) / 2.0)
            p.drawText(QPointF(x, baseline), self._text)
        else:
            cycle = tw + self._gap_text
            x1 = content_x - self._offset
            for xx in (x1, x1 + cycle):
                if xx < content_x + avail + self._gap_prefix and xx + tw > content_x - self._gap_prefix:
                    p.drawText(QPointF(xx, baseline), self._text)
        p.restore()


class QueueView(QAbstractScrollArea):
    """Custom-painted queue table with drag reorder, double-click next,
    per-row cache delete and progress overlays."""

    ROW_H = _s(34)
    HEADER_H = _s(32)

    def __init__(self, menu):
        super().__init__()
        self.menu = menu
        self.player = menu.player
        self.rows: list[dict] = []
        self.show_adder = False
        self.selected: Optional[int] = None
        self._hover_row: Optional[int] = None
        self._hover_del: Optional[int] = None
        self._dragging = False
        self._drag_from: Optional[int] = None
        self._drag_to: Optional[int] = None
        self._suppress_double_until = 0.0
        self._progress: dict[int, tuple[str, Optional[float], str]] = {}
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumHeight(_s(150))
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.verticalScrollBar().valueChanged.connect(lambda _v: self.viewport().update())
        self._row_font = QFont("Segoe UI")
        self._row_font.setPixelSize(_s(14))
        self._row_font_bold = QFont(self._row_font)
        self._row_font_bold.setWeight(QFont.Bold)
        self._small_font = QFont("Segoe UI")
        self._small_font.setPixelSize(_s(11))
        self._small_font.setWeight(QFont.Bold)
        self._head_font = QFont(self._row_font)
        self._head_font.setPixelSize(_s(14))
        self._head_font.setWeight(QFont.Bold)

    # ---- data / progress ----
    def set_rows(self, rows: list[dict], show_adder: bool):
        self.rows = list(rows)
        self.show_adder = bool(show_adder)
        if self.selected is not None and self.selected >= len(self.rows):
            self.selected = None
        if self._hover_row is not None and self._hover_row >= len(self.rows):
            self._hover_row = None
            self._hover_del = None
        if self._drag_from is not None and self._drag_from >= len(self.rows):
            self._dragging = False
            self._drag_from = None
            self._drag_to = None
        self._update_scrollbars()
        self.viewport().update()

    def set_progress(self, mapping: dict):
        if mapping == self._progress:
            return
        self._progress = dict(mapping)
        self.viewport().update()

    def _update_scrollbars(self):
        bar = self.verticalScrollBar()
        vp_h = max(1, self.viewport().height())
        body_h = max(1, vp_h - self.HEADER_H)
        content_h = len(self.rows) * self.ROW_H + 8
        bar.setPageStep(body_h)
        bar.setSingleStep(self.ROW_H)
        bar.setRange(0, max(0, content_h - body_h))
        self.viewport().update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_scrollbars()

    # ---- geometry ----
    def _col_layout(self, row_w: float):
        return _queue_col_layout(row_w, self.show_adder)

    def _row_at(self, y: float) -> Optional[int]:
        if y < self.HEADER_H:
            return None
        rel = y - self.HEADER_H + self.verticalScrollBar().value()
        idx = int(rel // self.ROW_H)
        if 0 <= idx < len(self.rows):
            return idx
        return None

    def _delete_hit(self, x: float) -> bool:
        w = self.viewport().width()
        cx = w - float(_s(10) + _s(14))
        return abs(x - cx) <= float(_s(15))

    # ---- painting ----
    def paintEvent(self, _event):
        p = QPainter(self.viewport())
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        w = self.viewport().width()
        h = self.viewport().height()
        p.fillRect(0, 0, w, h, QColor(TREE_BG))
        scroll = self.verticalScrollBar().value()
        body_h = max(0, h - self.HEADER_H)
        p.save()
        p.setClipRect(QRectF(0, self.HEADER_H, w, body_h))
        p.translate(0.0, float(self.HEADER_H - scroll))
        if not self.rows:
            p.setFont(self._row_font)
            p.setPen(QColor(DIM))
            p.drawText(QRectF(0, self.HEADER_H, w, max(float(_s(60)), body_h)),
                       Qt.AlignCenter, "Queue is empty")
        else:
            row_w = w - float(_s(12))
            cols = self._col_layout(row_w)
            fmt = p.fontMetrics()
            for i, row in enumerate(self.rows):
                y = i * self.ROW_H
                if y + self.ROW_H < scroll - _s(2):
                    continue
                if y > scroll + body_h + _s(2):
                    break
                rect = QRectF(float(_s(6)), y + float(_s(2)), row_w, self.ROW_H - 2.0 * _s(2))
                even_bg, odd_bg, fg = _CAT_PALETTE.get(
                    row.get("cat", ""), (TREE_BG, TREE_BG, FG)
                )
                bg = odd_bg if (i % 2) else even_bg
                hl_idx = self._drag_to if self._dragging else self.selected
                if hl_idx == i:
                    bg, fg = "#db2777", "#ffffff"
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(bg))
                p.drawRoundedRect(rect, float(_s(8)), float(_s(8)))

                # Progress overlay pinned to the top edge of the row.
                prog = self._progress.get(i)
                if prog is not None:
                    stage, frac, accent = prog
                    clip = QPainterPath()
                    clip.addRoundedRect(rect, float(_s(8)), float(_s(8)))
                    p.save()
                    p.setClipPath(clip, Qt.IntersectClip)
                    bar_h = float(_s(12))
                    p.fillRect(QRectF(rect.left(), rect.top(), rect.width(), bar_h),
                               QColor("#2a1e4a"))
                    if frac is None:
                        bw = rect.width()
                        txt = str(stage)
                    else:
                        fr = max(0.0, min(1.0, float(frac)))
                        bw = max(0.0, rect.width() * fr)
                        txt = f"{stage} {int(round(fr * 100))}%"
                    if bw > 0:
                        p.fillRect(QRectF(rect.left(), rect.top(), bw, bar_h),
                                   QColor(accent))
                    p.setFont(self._small_font)
                    p.setPen(QColor("#dbe7f7"))
                    p.drawText(QRectF(rect.left() + _s(4), rect.top(),
                                      rect.width() - 2.0 * _s(4), bar_h),
                               Qt.AlignRight | Qt.AlignVCenter, txt)
                    p.restore()

                # Columns.
                x0 = rect.left()
                for col_name, cx, cw in cols:
                    if col_name == "idx":
                        text = str(row.get("idx", i + 1))
                        p.setFont(self._row_font)
                        p.setPen(QColor(fg))
                        p.drawText(QRectF(x0 + cx, rect.top(), cw - float(_s(6)), rect.height()),
                                   Qt.AlignRight | Qt.AlignVCenter, text)
                    else:
                        p.setFont(self._row_font_bold if col_name == "title" else self._row_font)
                        p.setPen(QColor(fg))
                        if col_name == "title":
                            text = str(row.get("title", "") or "")
                        elif col_name == "artist":
                            text = str(row.get("artist", "") or "")
                        else:
                            text = str(row.get("adder", "") or "")
                        text = fmt.elidedText(
                            text, Qt.ElideRight,
                            max(_s(8), int(cw - float(_s(10)))),
                        )
                        p.drawText(QRectF(x0 + cx + _s(4), rect.top(),
                                          cw - 2.0 * _s(4), rect.height()),
                                   Qt.AlignLeft | Qt.AlignVCenter, text)

                # Delete cache control for cached/processed rows.
                if row.get("cached"):
                    cx = w - float(_s(10) + _s(14))
                    cy = rect.center().y()
                    hovered = (self._hover_row == i)
                    active = (self._hover_del == i)
                    if hovered:
                        p.setPen(QPen(QColor("#ffffff" if active else "#fca5a5"),
                                     float(_s(1))))
                        p.setBrush(QColor("#dc2626" if active else "#7f1d1d"))
                        p.drawEllipse(QPointF(cx, cy), float(_s(9)), float(_s(9)))
                    p.setPen(QPen(QColor("#ffffff" if hovered else fg), float(_s(2))))
                    r = float(_s(4.5 if hovered else 4.0))
                    p.drawLine(QPointF(cx - r, cy - r), QPointF(cx + r, cy + r))
                    p.drawLine(QPointF(cx - r, cy + r), QPointF(cx + r, cy - r))
        p.restore()

        # Fixed header.
        p.fillRect(QRectF(0, 0, w, self.HEADER_H), QColor(TREE_BG))
        p.setPen(QPen(QColor("#2c425a"), float(_s(1))))
        p.drawLine(QPointF(float(_s(8)), self.HEADER_H - float(_s(0.5))),
                   QPointF(w - float(_s(8)), self.HEADER_H - float(_s(0.5))))
        p.setFont(self._head_font)
        p.setPen(QColor("#67e8f9"))
        row_w = w - float(_s(12))
        cols = self._col_layout(row_w)
        x0 = float(_s(6))
        for col_name, cx, cw in cols:
            if col_name == "idx":
                text = "#"
                align = Qt.AlignRight | Qt.AlignVCenter
                pad = float(_s(6))
            else:
                text = {"title": "Title", "artist": "Artist", "adder": "Adder"}.get(col_name, col_name)
                align = Qt.AlignLeft | Qt.AlignVCenter
                pad = float(_s(4))
            if col_name != "idx":
                p.drawText(QRectF(x0 + cx + pad, 0, cw - pad - float(_s(4)),
                                  self.HEADER_H), align, text)
            else:
                p.drawText(QRectF(x0 + cx, 0, cw - pad, self.HEADER_H), align, text)

    # ---- mouse interaction ----
    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            super().mousePressEvent(event)
            return
        pos = event.position()
        idx = self._row_at(pos.y())
        if idx is None:
            event.accept()
            return
        row = self.rows[idx]
        if row.get("cached") and self._delete_hit(pos.x()):
            self._dragging = False
            self._drag_from = None
            self._drag_to = None
            self._suppress_double_until = time.time() + 0.5
            self._hover_row = None
            self._hover_del = None
            self.viewport().setCursor(Qt.ArrowCursor)
            self.menu._delete_track_cache(row.get("track"))
            self.viewport().update()
            event.accept()
            return
        self._dragging = True
        self._drag_from = idx
        self._drag_to = idx
        self.selected = idx
        self.viewport().update()
        event.accept()

    def mouseMoveEvent(self, event):
        pos = event.position()
        if self._dragging and (event.buttons() & Qt.LeftButton) and self._drag_from is not None:
            idx = self._row_at(pos.y())
            if idx is not None:
                self._drag_to = idx
                self.selected = idx
                self.viewport().update()
            event.accept()
            return
        idx = self._row_at(pos.y())
        hov_row = None
        hov_del = None
        if idx is not None:
            if self.rows[idx].get("cached"):
                hov_row = idx
                if self._delete_hit(pos.x()):
                    hov_del = idx
        if hov_row != self._hover_row or hov_del != self._hover_del:
            self._hover_row = hov_row
            self._hover_del = hov_del
            self.viewport().update()
            self.viewport().setCursor(Qt.PointingHandCursor if hov_del is not None else Qt.ArrowCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._dragging:
            from_idx = self._drag_from
            target_y = event.position().y()
            to_idx = self._row_at(target_y)
            self._dragging = False
            self._drag_from = None
            self._drag_to = None
            if from_idx is not None:
                self.selected = None
                try:
                    with self.player._playlist_lock:
                        if 0 <= from_idx < len(self.player._queue):
                            item = self.player._queue.pop(from_idx)
                            if to_idx is None:
                                self.player._queue.append(item)
                            else:
                                if from_idx < to_idx:
                                    to_idx = max(0, to_idx)
                                insert_at = min(max(0, to_idx), len(self.player._queue))
                                self.player._queue.insert(insert_at, item)
                    self.player.update_menu_file()
                except Exception as e:
                    _report("Tree drag release handler failed", e)
            self.viewport().update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() != Qt.LeftButton:
            super().mouseDoubleClickEvent(event)
            return
        if time.time() < self._suppress_double_until:
            event.accept()
            return
        pos = event.position()
        idx = self._row_at(pos.y())
        if idx is None or (self.rows[idx].get("cached") and self._delete_hit(pos.x())):
            event.accept()
            return
        self._dragging = False
        self._drag_from = None
        self._drag_to = None
        try:
            with self.player._playlist_lock:
                if 0 <= idx < len(self.player._queue):
                    track = self.player._queue.pop(idx)
                    self.player._queue.insert(0, track)
                    print(f"Moved '{track.title}' to next position")
            self.player.update_menu_file()
        except Exception as e:
            _report("Tree double-click handler failed", e)
        event.accept()

    def leaveEvent(self, event):
        if self._hover_row is not None or self._hover_del is not None:
            self._hover_row = None
            self._hover_del = None
            self.viewport().setCursor(Qt.ArrowCursor)
            self.viewport().update()
        super().leaveEvent(event)


class LatestAdditionsView(QWidget):
    """Read-only three-row table of the latest tracks added to the queue."""

    ROWS = 3
    ROW_H = _s(34)
    HEADER_H = _s(32)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows: list[dict] = []
        self.show_adder = False
        self.setFixedHeight(self.HEADER_H + self.ROWS * self.ROW_H + _s(8))
        self._row_font = QFont("Segoe UI")
        self._row_font.setPixelSize(_s(14))
        self._row_font_bold = QFont(self._row_font)
        self._row_font_bold.setWeight(QFont.Bold)
        self._head_font = QFont(self._row_font)
        self._head_font.setPixelSize(_s(14))
        self._head_font.setWeight(QFont.Bold)

    def set_rows(self, rows: list[dict], show_adder: bool):
        self.rows = list(rows or [])[:self.ROWS]
        self.show_adder = bool(show_adder)
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        w = self.width()
        h = self.height()
        p.fillRect(self.rect(), QColor(TREE_BG))
        row_w = w - float(_s(12))
        cols = _queue_col_layout(row_w, self.show_adder)
        fmt = QFontMetrics(self._row_font)
        for i in range(self.ROWS):
            if i >= len(self.rows):
                break
            row = self.rows[i]
            y = self.HEADER_H + i * self.ROW_H
            rect = QRectF(float(_s(6)), y + float(_s(2)), row_w,
                          self.ROW_H - 2.0 * _s(2))
            even_bg, odd_bg, fg = _CAT_PALETTE.get(
                row.get("cat", ""), (TREE_BG, TREE_BG, FG)
            )
            bg = odd_bg if (i % 2) else even_bg
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(bg))
            p.drawRoundedRect(rect, float(_s(8)), float(_s(8)))
            x0 = rect.left()
            for col_name, cx, cw in cols:
                if col_name == "idx":
                    text = str(row.get("idx", i + 1))
                    p.setFont(self._row_font)
                    p.setPen(QColor(fg))
                    p.drawText(
                        QRectF(x0 + cx, rect.top(), cw - float(_s(6)), rect.height()),
                        Qt.AlignRight | Qt.AlignVCenter, text,
                    )
                else:
                    p.setFont(self._row_font_bold if col_name == "title" else self._row_font)
                    p.setPen(QColor(fg))
                    if col_name == "title":
                        text = str(row.get("title", "") or "")
                    elif col_name == "artist":
                        text = str(row.get("artist", "") or "")
                    else:
                        text = str(row.get("adder", "") or "")
                    text = fmt.elidedText(
                        text, Qt.ElideRight,
                        max(_s(8), int(cw - float(_s(10)))),
                    )
                    p.drawText(
                        QRectF(x0 + cx + _s(4), rect.top(),
                               cw - 2.0 * float(_s(4)), rect.height()),
                        Qt.AlignLeft | Qt.AlignVCenter, text,
                    )
        # Fixed header, matching the main queue table.
        p.fillRect(QRectF(0, 0, w, self.HEADER_H), QColor(TREE_BG))
        p.setPen(QPen(QColor("#2c425a"), float(_s(1))))
        p.drawLine(QPointF(float(_s(8)), self.HEADER_H - float(_s(0.5))),
                   QPointF(w - float(_s(8)), self.HEADER_H - float(_s(0.5))))
        p.setFont(self._head_font)
        p.setPen(QColor("#67e8f9"))
        x0 = float(_s(6))
        for col_name, cx, cw in cols:
            if col_name == "idx":
                text = "#"
                align = Qt.AlignRight | Qt.AlignVCenter
                pad = float(_s(6))
            else:
                text = {"title": "Title", "artist": "Artist", "adder": "Adder"}.get(col_name, col_name)
                align = Qt.AlignLeft | Qt.AlignVCenter
                pad = float(_s(4))
            if col_name != "idx":
                p.drawText(QRectF(x0 + cx + pad, 0, cw - pad - float(_s(4)),
                                  self.HEADER_H), align, text)
            else:
                p.drawText(QRectF(x0 + cx, 0, cw - pad, self.HEADER_H),
                           align, text)


class Menu:
    """PySide6 Next Up window."""

    def __init__(self, player):
        self.player = player
        self.app: Optional[QApplication] = None
        self._owns_app = False
        self.window: Optional[QWidget] = None
        self._running = threading.Event()
        self._ui_ready = False
        self._stopping = False
        self._relay: Optional[_UpdateRelay] = None
        self._sig_lock = threading.Lock()
        self._last_queue_sig = None
        self._last_snapshot: list = []
        self._cache_delete_busy: set = set()
        self._qr_widget: Optional[QWidget] = None
        self._qr_layout: Optional[QHBoxLayout] = None
        self._qr_visible = False
        self._qr_urls_key = None
        self._qr_images_refs: list = []
        self._refresh_timer: Optional[QTimer] = None
        self._progress_timer: Optional[QTimer] = None
        self._adv_body: Optional[QWidget] = None
        self._adv_header: Optional[QPushButton] = None
        self._advanced_expanded = False
        self._np_last_text = "(nothing)"
        self._last_progress = None
        self._sysvol_scale: Optional[QSlider] = None
        self._sysvol_value_lbl: Optional[QLabel] = None
        self._sysvol_box: Optional[QWidget] = None
        self._vr_mix_box: Optional[QWidget] = None
        self._card1: Optional[QFrame] = None
        self._vr_mix_scale: Optional[QSlider] = None
        self._vr_mix_value_lbl: Optional[QLabel] = None
        self._vr_mix_controller = None
        self._offset_lbl: Optional[QLabel] = None
        self._font_lbl: Optional[QLabel] = None
        self._queue_view: Optional[QueueView] = None
        self._latest_view: Optional[LatestAdditionsView] = None
        self._top_ticker: Optional[ScrollingLine] = None
        self._np_ticker: Optional[ScrollingLine] = None

    # ---- lifecycle ----
    def start(self):
        if self.window is not None:
            return
        self._running.set()
        self._stopping = False
        app = QApplication.instance()
        if app is None:
            app = QApplication(["sytktv"])
            self._owns_app = True
        self.app = app
        try:
            self._qt_style = _DropDownStyle()
            app.setStyle(self._qt_style)
        except Exception:
            try:
                app.setStyle("Fusion")
            except Exception:
                pass
        try:
            down_path, _right_path = _ensure_chevron_assets()
            app.setStyleSheet(_build_qss(down_path))
        except Exception as e:
            _report("Stylesheet setup failed", e)
        try:
            app.setQuitOnLastWindowClosed(True)
        except Exception:
            pass
        self._build_ui()
        self._ui_ready = True
        self._start_timers()
        self._place_window()
        try:
            self._toggle_qr_display()
        except Exception as e:
            _report("QR display failed", e)
        self._refresh_loop()

    def run_event_loop(self):
        if self.app is None:
            return 0
        prev_handler = None
        try:
            import signal

            def _sigint(_signum, _frame):
                try:
                    self.stop()
                except Exception:
                    pass

            prev_handler = signal.signal(signal.SIGINT, _sigint)
        except Exception:
            prev_handler = None
        try:
            return int(self.app.exec())
        finally:
            if prev_handler is not None:
                try:
                    import signal

                    signal.signal(signal.SIGINT, prev_handler)
                except Exception:
                    pass

    def stop(self):
        if self._stopping:
            return
        if not self._running.is_set() and self.window is None:
            return
        self._stopping = True
        self._running.clear()
        self._ui_ready = False
        try:
            save_cfg = getattr(self.player, "save_ui_config", None)
            if callable(save_cfg):
                save_cfg()
        except Exception:
            pass
        try:
            restore = getattr(self.player, "_restore_app_routing", None)
            if callable(restore):
                restore()
        except Exception:
            pass
        for timer in (self._refresh_timer, self._progress_timer):
            try:
                if timer is not None:
                    timer.stop()
            except Exception:
                pass
        try:
            if self.window is not None:
                self.window.hide()
        except Exception:
            pass
        try:
            if self.app is not None:
                self.app.quit()
        finally:
            self.window = None
            self._ui_ready = False

    # ---- thread-safe queue updates ----
    def schedule_update(self, queue_snapshot: list):
        try:
            if not self._running.is_set() or not self._ui_ready or self._relay is None:
                return
            try:
                _ready = self.player.preprocess_ready_ids()
            except Exception:
                _ready = set()
            try:
                _sp_ready = self.player.spotify_capture_ready_ids()
            except Exception:
                _sp_ready = set()

            def _row_cat(t):
                if getattr(t, "platform", None) == "spotify":
                    sid = spotify_track_id(
                        getattr(t, "uri", None) or getattr(t, "url", "") or ""
                    )
                    return "sp_pre" if sid and sid in _sp_ready else "sp_raw"
                vid = youtube_video_id(getattr(t, "url", "") or "")
                return "yt_pre" if vid and vid in _ready else "yt_raw"

            def _display(t):
                try:
                    fn = getattr(self.player, "display_title_artist", None)
                    if callable(fn):
                        dt, da = fn(t)
                        return (
                            dt or getattr(t, "title", "") or "",
                            da or getattr(t, "artist", "") or "",
                        )
                except Exception:
                    pass
                return (
                    getattr(t, "title", "") or "",
                    getattr(t, "artist", "") or "",
                )

            displays = [_display(t) for t in queue_snapshot]
            cats = [_row_cat(t) for t in queue_snapshot]
            latest_tracks = _latest_queue_tracks(queue_snapshot, 3)
            latest_displays = [_display(t) for t in latest_tracks]
            latest_cats = [_row_cat(t) for t in latest_tracks]
            show_adder = bool(getattr(self.player, "_show_adder_nextup", False))
            sig = (
                tuple((getattr(t, "url", "") or getattr(t, "title", "")) for t in queue_snapshot),
                tuple(displays),
                tuple(cats),
                tuple(
                    (
                        getattr(t, "url", "") or getattr(t, "title", ""),
                        latest_displays[i] if i < len(latest_displays) else ("", ""),
                        latest_cats[i] if i < len(latest_cats) else "",
                    )
                    for i, t in enumerate(latest_tracks)
                ),
                show_adder,
            )
            with self._sig_lock:
                if sig == self._last_queue_sig:
                    return
                self._last_queue_sig = sig
            payload = (
                list(queue_snapshot), displays, cats, show_adder,
                latest_tracks, latest_displays, latest_cats,
            )
            self._relay.updated.emit(payload)
        except Exception:
            pass

    def _apply_queue_update(self, payload):
        try:
            (
                snapshot, displays, cats, show_adder,
                latest_tracks, latest_displays, latest_cats,
            ) = payload
            if not self._running.is_set():
                return
            self._last_snapshot = list(snapshot)
            rows = []
            for i, t in enumerate(snapshot):
                title, artist = displays[i] if i < len(displays) else ("", "")
                ab = getattr(t, "added_by_name", None) or getattr(t, "added_by_id", None)
                ab_txt = ""
                if show_adder and ab:
                    ab_txt = str(ab)[:18]
                cat = cats[i] if i < len(cats) else "yt_raw"
                rows.append({
                    "idx": i + 1,
                    "track": t,
                    "title": title,
                    "artist": artist,
                    "adder": ab_txt,
                    "cat": cat,
                    "cached": cat in ("yt_pre", "sp_pre"),
                })
            if self._queue_view is not None:
                self._queue_view.set_rows(rows, show_adder)
            queue_pos_by_id = {
                id(t): pos for pos, t in enumerate(snapshot, start=1)
            }
            latest_rows = []
            for i, t in enumerate(latest_tracks):
                title, artist = (
                    latest_displays[i] if i < len(latest_displays) else ("", "")
                )
                ab = getattr(t, "added_by_name", None) or getattr(t, "added_by_id", None)
                ab_txt = ""
                if show_adder and ab:
                    ab_txt = str(ab)[:18]
                cat = latest_cats[i] if i < len(latest_cats) else "yt_raw"
                latest_rows.append({
                    "idx": queue_pos_by_id.get(id(t), i + 1),
                    "track": t,
                    "title": title,
                    "artist": artist,
                    "adder": ab_txt,
                    "cat": cat,
                    "cached": cat in ("yt_pre", "sp_pre"),
                })
            if self._latest_view is not None:
                self._latest_view.set_rows(latest_rows, show_adder)
            if snapshot:
                first_title, first_artist = displays[0] if displays else ("", "")
                parts = [p for p in (first_title, first_artist) if p]
                top_text = " — ".join(parts) if parts else "(none)"
            else:
                top_text = "(none)"
            if self._top_ticker is not None:
                self._top_ticker.set_text(top_text)
        except Exception as e:
            _report("Queue update failed", e)

    # ---- helpers ----
    def _caption(self, text: str) -> QLabel:
        w = QLabel(text)
        w.setObjectName("caption")
        w.setFixedHeight(_s(16))
        return w

    def _make_button(self, text: str, obj: str = "", width: int = 126,
                     height: int = 44, radius: Optional[int] = None,
                     size: Optional[int] = None) -> QPushButton:
        b = QPushButton(text)
        if obj:
            b.setObjectName(obj)
        b.setFixedSize(_s(width), _s(height))
        b.setCursor(Qt.PointingHandCursor)
        if radius is not None or size is not None:
            bits = []
            if radius is not None:
                bits.append(f"border-radius: {_s(radius)}px;")
            if size is not None:
                bits.append(f"font-size: {_s(size)}px;")
            b.setStyleSheet("QPushButton { " + " ".join(bits) + " }")
        return b

    def _bind_tip(self, widget, tip: str):
        try:
            if widget is not None and tip:
                widget.setToolTip(tip)
        except Exception:
            pass
        return widget

    def _make_slider_block(self, title: str, color_obj: str, width: int = 286):
        box = QWidget()
        box.setFixedWidth(_s(width))
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(_s(5))
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(0)
        cap = self._caption(title)
        val = QLabel("0%")
        val.setStyleSheet(f"color: {FG}; font-size: {_s(11)}px; font-weight: 700;")
        val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        top.addWidget(cap)
        top.addStretch(1)
        top.addWidget(val)
        lay.addLayout(top)
        slider = ThinSlider(CYAN if color_obj == "sysvol" else PINK)
        slider.setObjectName(color_obj)
        slider.setRange(0, 100)
        lay.addWidget(slider)
        return box, slider, val, cap

    def _make_field(self, grid: QGridLayout, row: int, col: int, caption: str,
                    kind: str, value: str = "", values: Optional[list[str]] = None,
                    password: bool = False):
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(_s(3))
        cap = self._caption(caption)
        lay.addWidget(cap)
        if kind == "combo":
            w = ReliableComboBox()
            w.addItems(list(values or [value]))
            w.setFixedHeight(_s(30))
        else:
            w = QLineEdit(str(value or ""))
            w.setFixedHeight(_s(30))
            if password:
                w.setEchoMode(QLineEdit.Password)
        lay.addWidget(w)
        grid.addWidget(box, row, col)
        return w, cap

    def _make_hold_button(self, text: str, callback, size: int = 34) -> QPushButton:
        b = self._make_button(text, "step", width=size, height=size, radius=10, size=15)
        repeat_delay = QTimer(b)
        repeat_delay.setSingleShot(True)
        repeat_delay.setInterval(400)
        repeat_timer = QTimer(b)
        repeat_timer.setInterval(150)

        def _first():
            try:
                callback()
            finally:
                repeat_delay.start()

        def _repeat_start():
            try:
                callback()
            finally:
                repeat_timer.start()

        def _repeat_step():
            try:
                callback()
            except Exception:
                pass

        def _stop():
            repeat_delay.stop()
            repeat_timer.stop()

        repeat_delay.timeout.connect(_repeat_start)
        repeat_timer.timeout.connect(_repeat_step)
        b.pressed.connect(_first)
        b.released.connect(_stop)
        return b

    # ---- UI construction ----
    def _build_ui(self):
        self._relay = _UpdateRelay()
        self._relay.updated.connect(self._apply_queue_update, Qt.QueuedConnection)
        root = _RootWindow(self._on_close)
        root.setObjectName("root")
        root.setWindowTitle("Next Up")
        root.setMinimumSize(_s(960), _s(600))
        self.window = root

        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        scroll = QScrollArea()
        scroll.setObjectName("mainScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        content = QWidget()
        content.setObjectName("content")
        scroll.setWidget(content)
        root_layout.addWidget(scroll)

        outer = QVBoxLayout(content)
        outer.setContentsMargins(_s(20), _s(14), _s(20), _s(14))
        outer.setSpacing(0)

        self._np_ticker = ScrollingLine("Playing:", CYAN, _s(29))
        self._top_ticker = ScrollingLine("Next:", PINK, _s(29))
        self._np_ticker.set_text("(nothing)")
        self._top_ticker.set_text("(none)")
        outer.addWidget(self._np_ticker)
        outer.addWidget(self._top_ticker)
        outer.addSpacing(_s(2))
        outer.addWidget(GradientStrip())
        outer.addSpacing(_s(10))

        # ---- Card 1: transport + VR ----
        card1 = QFrame()
        card1.setObjectName("card")
        self._card1 = card1
        c1 = QVBoxLayout(card1)
        c1.setContentsMargins(_s(16), _s(12), _s(16), _s(12))
        c1.setSpacing(_s(10))

        r1 = FlowLayout(h_spacing=_s(12), v_spacing=_s(10))
        b_next = self._make_button("Next", obj="pink")
        b_shuffle = self._make_button("Shuffle")
        b_next.clicked.connect(self._next_track)
        b_shuffle.clicked.connect(self._shuffle_queue)
        self._bind_tip(b_next, "Skip to the next song.")
        self._bind_tip(b_shuffle, "Mix up the songs coming up next.")
        r1.addWidget(b_next)
        r1.addWidget(b_shuffle)

        sys_box, sys_slider, sys_val, sys_cap = self._make_slider_block(
            "System Volume", "sysvol", 286
        )
        self._bind_tip(sys_cap, "Windows system output volume.")
        self._sysvol_scale = sys_slider
        self._sysvol_value_lbl = sys_val
        self._sysvol_box = sys_box
        try:
            sv_init = self.player.get_system_volume()
        except Exception:
            sv_init = None
        if sv_init is None:
            sv_init = 0.5
        try:
            sv_init = max(0.0, min(1.0, float(sv_init)))
        except Exception:
            sv_init = 0.5
        sv_int = int(round(sv_init * 100.0))
        sys_slider.setValue(sv_int)
        sys_val.setText(f"{sv_int}%")

        def _on_sysvol_change(value):
            try:
                v = float(value)
                sys_val.setText(f"{int(round(v))}%")
                self.player.set_system_volume(v / 100.0)
            except Exception as e:
                _report("System volume change failed", e)

        sys_slider.valueChanged.connect(_on_sysvol_change)
        r1.addWidget(sys_box)

        b_quit = self._make_button("Quit", obj="danger")
        b_quit.clicked.connect(self._quit_app)
        self._bind_tip(b_quit, "Stop music and close the app.")
        r1.addWidget(b_quit)
        c1.addLayout(r1)

        r2 = FlowLayout(h_spacing=_s(12), v_spacing=_s(10))
        b_vron = self._make_button("VR ON", obj="go")
        b_vroff = self._make_button("VR OFF")
        b_vron.clicked.connect(self._vr_on)
        b_vroff.clicked.connect(self._vroff)
        self._bind_tip(b_vron, "Turn vocal removal on using your saved voice mix.")
        self._bind_tip(b_vroff, "Turn vocal removal off and restore normal sound.")
        r2.addWidget(b_vron)
        r2.addWidget(b_vroff)

        mix_box, mix_slider, mix_val, mix_cap = self._make_slider_block(
            "Voice Mix", "mix", 286
        )
        self._bind_tip(
            mix_cap,
            "How loud the singer is: 0% = instrumental only, 100% = full vocals.",
        )
        self._vr_mix_scale = mix_slider
        self._vr_mix_value_lbl = mix_val
        self._vr_mix_box = mix_box
        try:
            self._vr_mix_controller = self.player.get_demucs_mix_controller()
        except Exception:
            self._vr_mix_controller = None
        mix_init = 0.2
        if self._vr_mix_controller is not None:
            try:
                mix_init = float(self._vr_mix_controller.get_vocal_mix())
            except Exception:
                mix_init = 0.2
        mix_int = int(round(max(0.0, min(1.0, mix_init)) * 100.0))
        mix_slider.setValue(mix_int)
        mix_val.setText(f"{mix_int}%")

        def _on_mix_change(value):
            try:
                v = float(value)
                if self._vr_mix_controller is not None:
                    self._vr_mix_controller.set_vocal_mix(v / 100.0)
                mix_val.setText(f"{int(round(v))}%")
            except Exception as e:
                _report("Voice mix change failed", e)

        mix_slider.valueChanged.connect(_on_mix_change)
        r2.addWidget(mix_box)

        # VR output selector.
        out_box = QWidget()
        out_box.setFixedWidth(_s(126))
        out_lay = QVBoxLayout(out_box)
        out_lay.setContentsMargins(0, 0, 0, 0)
        out_lay.setSpacing(_s(3))
        out_cap = self._caption("Output")
        self._bind_tip(
            out_cap,
            "Audio output for vocal-removal playback. 'Default' uses your current output.",
        )
        out_lay.addWidget(out_cap)
        self._vr_out_combo = ReliableComboBox()
        try:
            vr_devices = self.player.list_vr_output_devices()
        except Exception:
            vr_devices = []
        out_names = ["Default"] + [n for _i, n in vr_devices]
        self._vr_out_combo.addItems(out_names)
        initial_out = "Default"
        try:
            cur_idx = self.player.resolve_vr_output_index()
            for idx, name in vr_devices:
                if idx == cur_idx and (
                    getattr(self.player, "_vr_output_override", None) is not None
                    or getattr(self.player, "_vr_output_device_pref", None)
                ):
                    initial_out = name
                    break
        except Exception:
            pass
        if initial_out in out_names:
            self._vr_out_combo.setCurrentText(initial_out)
        self._vr_out_combo.setFixedHeight(_s(34))
        self._vr_out_combo.currentTextChanged.connect(self._on_vr_out_selected)
        out_lay.addWidget(self._vr_out_combo)
        r2.addWidget(out_box)
        c1.addLayout(r2)
        _ResizeHook(card1, self._sync_slider_widths)
        outer.addWidget(card1)
        outer.addSpacing(_s(10))

        # ---- Card 2: lyrics / offset / font ----
        card2 = QFrame()
        card2.setObjectName("card")
        c2 = FlowLayout(card2, h_spacing=_s(7), v_spacing=_s(10))
        c2.setContentsMargins(_s(16), _s(10), _s(16), _s(12))

        def _combo_block(title, values, initial, width, tooltip=None):
            box = QWidget()
            lay = QVBoxLayout(box)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(_s(4))
            cap = self._caption(title)
            if tooltip:
                self._bind_tip(cap, tooltip)
            lay.addWidget(cap)
            cb = ReliableComboBox()
            cb.addItems(list(values))
            if initial in list(values):
                cb.setCurrentText(initial)
            cb.setFixedSize(_s(width), _s(34))
            lay.addWidget(cb)
            return box, cb

        try:
            lyr_init = str(self.player.get_lyrics_source()).capitalize()
        except Exception:
            lyr_init = "Auto"
        if lyr_init not in ("Auto", "LRC", "CC", "ASR"):
            lyr_init = "Auto"
        box, self._lyr_combo = _combo_block(
            "Lyrics", ["Auto", "LRC", "CC", "ASR"], lyr_init, 126,
            "Auto picks best. LRC = timed lyrics, CC = video captions, ASR = audio transcript.",
        )
        self._lyr_combo.currentTextChanged.connect(self._on_lyr_selected)
        c2.addWidget(box)

        try:
            lines_init = str(int(self.player.get_display_lines()))
        except Exception:
            lines_init = "1"
        if lines_init not in ("1", "2", "3"):
            lines_init = "1"
        box, self._lines_combo = _combo_block(
            "Lines", ["1", "2", "3"], lines_init, 100,
            "Lyric lines shown on screen at once.",
        )
        self._lines_combo.currentTextChanged.connect(self._on_lines_selected)
        c2.addWidget(box)

        try:
            rom_init = str(self.player.get_romanization_mode()).capitalize()
        except Exception:
            rom_init = "Above"
        if rom_init not in ("Off", "Above", "Only"):
            rom_init = "Above"
        box, self._rom_combo = _combo_block(
            "Romaji", ["Off", "Above", "Only"], rom_init, 104,
            "Off hides pronunciation; Above puts it over lyrics; Only shows just the pronunciation.",
        )
        self._rom_combo.currentTextChanged.connect(self._on_rom_selected)
        c2.addWidget(box)

        # Offset stepper.
        try:
            off_init = float(self.player.current_offset())
        except Exception:
            off_init = 0.0
        off_box = QWidget()
        off_lay = QVBoxLayout(off_box)
        off_lay.setContentsMargins(0, 0, 0, 0)
        off_lay.setSpacing(_s(4))
        off_cap = self._caption("Offset")
        self._bind_tip(off_cap, "Sync lyrics in 0.5-second steps. Hold - or + to repeat.")
        off_lay.addWidget(off_cap)
        off_row = QHBoxLayout()
        off_row.setContentsMargins(0, 0, 0, 0)
        off_row.setSpacing(_s(4))
        off_minus = self._make_hold_button("-", lambda: self._offset_step(-0.5))
        off_plus = self._make_hold_button("+", lambda: self._offset_step(0.5))
        self._bind_tip(off_minus, "Lyrics 0.5 seconds earlier (hold to repeat).")
        self._bind_tip(off_plus, "Lyrics 0.5 seconds later (hold to repeat).")
        self._offset_lbl = QLabel(f"{off_init:+.1f}s")
        self._offset_lbl.setAlignment(Qt.AlignCenter)
        self._offset_lbl.setFixedSize(_s(66), _s(34))
        self._offset_lbl.setStyleSheet(
            f"color: {FG}; font-size: {_s(14)}px; font-weight: 700;"
        )
        off_row.addWidget(off_minus)
        off_row.addWidget(self._offset_lbl)
        off_row.addWidget(off_plus)
        off_lay.addLayout(off_row)
        c2.addWidget(off_box)

        # Font scale stepper.
        try:
            font_init = float(self.player.get_subtitle_scale())
        except Exception:
            font_init = 1.0
        font_box = QWidget()
        font_lay = QVBoxLayout(font_box)
        font_lay.setContentsMargins(0, 0, 0, 0)
        font_lay.setSpacing(_s(4))
        font_cap = self._caption("Font")
        self._bind_tip(font_cap, "Change lyric text size. Hold - or + to repeat.")
        font_lay.addWidget(font_cap)
        font_row = QHBoxLayout()
        font_row.setContentsMargins(0, 0, 0, 0)
        font_row.setSpacing(_s(4))
        fs_minus = self._make_hold_button("-", lambda: self._font_step(-0.1))
        fs_plus = self._make_hold_button("+", lambda: self._font_step(0.1))
        self._bind_tip(fs_minus, "Lyric text 10% smaller (hold to repeat).")
        self._bind_tip(fs_plus, "Lyric text 10% bigger (hold to repeat).")
        self._font_lbl = QLabel(f"{int(round(font_init * 100))}%")
        self._font_lbl.setAlignment(Qt.AlignCenter)
        self._font_lbl.setFixedSize(_s(66), _s(34))
        self._font_lbl.setStyleSheet(
            f"color: {FG}; font-size: {_s(14)}px; font-weight: 700;"
        )
        font_row.addWidget(fs_minus)
        font_row.addWidget(self._font_lbl)
        font_row.addWidget(fs_plus)
        font_lay.addLayout(font_row)
        c2.addWidget(font_box)
        outer.addWidget(card2)
        outer.addSpacing(_s(10))

        # ---- Card 3: Advanced ----
        card3 = QFrame()
        card3.setObjectName("card")
        c3 = QVBoxLayout(card3)
        c3.setContentsMargins(_s(16), _s(10), _s(16), _s(12))
        c3.setSpacing(_s(6))
        self._adv_header = self._make_button("▸  Advanced", "advHeader", width=160, height=28)
        self._adv_header.setStyleSheet("")
        self._adv_header.clicked.connect(self._toggle_advanced)
        self._bind_tip(self._adv_header, "Show or hide advanced settings.")
        hrow = QHBoxLayout()
        hrow.setContentsMargins(0, 0, 0, 0)
        hrow.addWidget(self._adv_header)
        hrow.addStretch(1)
        c3.addLayout(hrow)
        self._adv_body = QWidget()
        adv_lay = QVBoxLayout(self._adv_body)
        adv_lay.setContentsMargins(0, 0, 0, 0)
        adv_lay.setSpacing(_s(6))
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(_s(12))
        grid.setVerticalSpacing(_s(8))

        try:
            pre_h = int(self.player.get_preprocess_height())
        except Exception:
            pre_h = 720
        q_vals = ["360p", "480p", "720p", "1080p"]
        q_init = f"{pre_h}p"
        if q_init not in q_vals:
            q_init = "720p"
        w_qual, cap_qual = self._make_field(
            grid, 0, 0, "Quality", "combo", values=q_vals
        )
        w_qual.setCurrentText(q_init)
        self._bind_tip(cap_qual, "Video quality for downloaded YouTube songs.")
        self._pre_q_combo = w_qual
        w_qual.currentTextChanged.connect(self._on_pre_quality)

        try:
            cache_init = int(self.player.get_preprocess_cache_mb())
        except Exception:
            cache_init = 2048
        self._cache_entry, cap_cache = self._make_field(
            grid, 0, 1, "Cache MB", "entry", str(cache_init)
        )
        self._bind_tip(
            cap_cache,
            "Storage limit for saved songs; songs played longest ago are removed first.",
        )
        self._cache_entry.editingFinished.connect(self._apply_cache_mb)

        try:
            sep_init = bool(self.player.get_preprocess_sep_parallel())
        except Exception:
            sep_init = True
        self._sep_combo, cap_sep = self._make_field(
            grid, 0, 2, "Separator", "combo",
            values=["Parallel", "Sequential"],
        )
        self._sep_combo.setCurrentText("Parallel" if sep_init else "Sequential")
        self._bind_tip(
            cap_sep,
            "Vocal-removal mode: Parallel is faster; Sequential uses less memory.",
        )
        self._sep_combo.currentTextChanged.connect(self._on_sep_mode)

        try:
            batch_init = int(self.player.get_preprocess_sep_batch())
        except Exception:
            batch_init = 1
        self._batch_entry, cap_batch = self._make_field(
            grid, 0, 3, "Batch", "entry", str(batch_init)
        )
        self._bind_tip(
            cap_batch,
            "Parts processed at once; higher is faster but uses more memory.",
        )
        self._batch_entry.editingFinished.connect(self._apply_sep_batch)

        try:
            sp_cap_init = bool(self.player.get_spotify_capture_enabled())
        except Exception:
            sp_cap_init = False
        self._sp_cap_combo, cap_sp = self._make_field(
            grid, 1, 0, "Spotify", "combo", values=["Off", "On"],
        )
        self._sp_cap_combo.setCurrentText("On" if sp_cap_init else "Off")
        self._bind_tip(
            cap_sp,
            "Save Spotify songs automatically for lyrics and vocal removal.",
        )
        self._sp_cap_combo.currentTextChanged.connect(self._on_sp_cap)

        try:
            llm_fix_init = bool(self.player.get_preprocess_llm_asr_correct())
        except Exception:
            llm_fix_init = True
        self._llm_fix_combo, cap_llm = self._make_field(
            grid, 1, 1, "LLM ASR", "combo", values=["Off", "On"],
        )
        self._llm_fix_combo.setCurrentText("On" if llm_fix_init else "Off")
        self._bind_tip(cap_llm, "Use AI to fix automatic lyrics before saving.")
        self._llm_fix_combo.currentTextChanged.connect(self._on_llm_fix)

        cohere_labels = [label for label, _mid in COHERE_MODEL_OPTIONS]
        try:
            cohere_init = normalize_cohere_model(self.player.get_cohere_model())
        except Exception:
            cohere_init = ASR_MODEL_DEFAULT
        self._cohere_combo, cap_cohere = self._make_field(
            grid, 3, 0, "ASR Model", "combo", values=cohere_labels,
        )
        cur_cohere = cohere_model_label(cohere_init)
        if cur_cohere not in cohere_labels:
            cur_cohere = cohere_labels[0]
        self._cohere_combo.setCurrentText(cur_cohere)
        self._bind_tip(
            cap_cohere,
            "Speech-recognition model used for lyrics: Cohere 2, Cohere 2 Nano, "
            "or Gemini Transcribe 1 (falls back to Cohere 2 if unavailable).",
        )
        self._cohere_combo.currentTextChanged.connect(self._on_cohere_model)

        sep_preset_labels = [label for _key, label, _w in SEPARATOR_PRESETS]
        try:
            sep_preset_init = normalize_separator_preset(
                self.player.get_separator_preset()
            )
        except Exception:
            sep_preset_init = normalize_separator_preset("")
        self._sep_preset_combo, cap_sep_preset = self._make_field(
            grid, 3, 1, "Separator Model", "combo", values=sep_preset_labels,
        )
        cur_sep_preset = separator_preset_label(sep_preset_init)
        if cur_sep_preset not in sep_preset_labels:
            cur_sep_preset = sep_preset_labels[0]
        self._sep_preset_combo.setCurrentText(cur_sep_preset)
        self._bind_tip(
            cap_sep_preset,
            "Choose the voice-removal model. The options run from highest "
            "performance (heaviest load) to lightest load: best 3-model "
            "ensemble, best 2-model ensemble, second-best 2-model ensemble, "
            "then the best single model.",
        )
        self._sep_preset_combo.currentTextChanged.connect(
            self._on_separator_preset
        )

        try:
            model_init = str(self.player.get_llm_correct_model())
        except Exception:
            model_init = "gemini-4-hydrogen"
        self._model_entry, cap_model = self._make_field(
            grid, 1, 2, "AI Model", "entry", model_init,
        )
        self._bind_tip(cap_model, "AI model used to correct automatic lyrics.")
        self._bind_text_apply(
            self._model_entry,
            self.player.get_llm_correct_model,
            self.player.set_llm_correct_model,
            "AI lyric model updated.",
            "AI lyric model",
        )

        try:
            sp_id_init = str(self.player.get_spotify_client_id() or "")
        except Exception:
            sp_id_init = ""
        self._sp_id_entry, cap_spid = self._make_field(
            grid, 1, 3, "Spotify ID", "entry", sp_id_init,
        )
        self._bind_tip(cap_spid, "Spotify app client ID used to connect to Spotify.")
        self._bind_text_apply(
            self._sp_id_entry,
            self.player.get_spotify_client_id,
            self.player.set_spotify_client_id,
            "Spotify client ID updated.",
            "Spotify ID",
        )

        try:
            sp_secret_init = str(self.player.get_spotify_client_secret() or "")
        except Exception:
            sp_secret_init = ""
        self._sp_secret_entry, cap_sps = self._make_field(
            grid, 2, 0, "Spotify Secret", "entry", sp_secret_init, password=True,
        )
        self._bind_tip(cap_sps, "Spotify app client secret used to connect to Spotify.")
        self._bind_text_apply(
            self._sp_secret_entry,
            self.player.get_spotify_client_secret,
            self.player.set_spotify_client_secret,
            "Spotify client secret updated.",
            "Spotify Secret",
        )

        try:
            gemini_init = str(self.player.get_gemini_api_key() or "")
        except Exception:
            gemini_init = ""
        self._gemini_entry, cap_gem = self._make_field(
            grid, 2, 1, "Gemini Key", "entry", gemini_init, password=True,
        )
        self._bind_tip(cap_gem, "Google Gemini API key used for AI lyrics features.")
        self._bind_text_apply(
            self._gemini_entry,
            self.player.get_gemini_api_key,
            self.player.set_gemini_api_key,
            "Gemini API key updated.",
            "Gemini Key",
        )

        try:
            yt_url_init = str(self.player.get_youtube_playlist_url() or "")
        except Exception:
            yt_url_init = ""
        self._yt_link_entry, cap_ytl = self._make_field(
            grid, 2, 2, "YouTube Link", "entry", yt_url_init,
        )
        self._bind_tip(cap_ytl, "YouTube playlist link to load.")
        self._bind_text_apply(
            self._yt_link_entry,
            self.player.get_youtube_playlist_url,
            self.player.set_youtube_playlist_url,
            "YouTube playlist link updated.",
            "YouTube Link",
        )

        try:
            sp_url_init = str(self.player.get_spotify_playlist_url() or "")
        except Exception:
            sp_url_init = ""
        self._sp_link_entry, cap_spl = self._make_field(
            grid, 2, 3, "Spotify Link", "entry", sp_url_init,
        )
        self._bind_tip(cap_spl, "Spotify playlist link to load.")
        self._bind_text_apply(
            self._sp_link_entry,
            self.player.get_spotify_playlist_url,
            self.player.set_spotify_playlist_url,
            "Spotify playlist link updated.",
            "Spotify Link",
        )

        for col in range(4):
            grid.setColumnStretch(col, 1)
        adv_lay.addLayout(grid)

        adv_btns = QHBoxLayout()
        adv_btns.setContentsMargins(0, _s(4), 0, 0)
        adv_btns.setSpacing(_s(12))
        adv_btns.addStretch(1)
        b_reset_counts = self._make_button("Reset Counts", "mini", 118, 32, radius=10, size=12)
        b_adder = self._make_button("Adder", "mini", 76, 32, radius=10, size=12)
        b_qr = self._make_button("QR", "mini", 58, 32, radius=10, size=12)
        b_reset_cache = self._make_button("Reset Cache", "mini", 118, 32, radius=10, size=12)
        b_reset_counts.clicked.connect(self._reset_counts)
        b_adder.clicked.connect(self._toggle_adder)
        b_qr.clicked.connect(self._toggle_qr_display)
        b_reset_cache.clicked.connect(self._reset_cache)
        self._bind_tip(b_reset_counts, "Set every song's play count to zero.")
        self._bind_tip(b_adder, "Show or hide who added each song.")
        self._bind_tip(b_qr, "Show or hide scannable codes for the playlists.")
        self._bind_tip(b_reset_cache, "Delete all saved YouTube songs and lyrics.")
        for b in (b_reset_counts, b_adder, b_qr, b_reset_cache):
            adv_btns.addWidget(b)
        adv_btns.addStretch(1)
        adv_lay.addLayout(adv_btns)
        self._adv_body.setVisible(False)
        c3.addWidget(self._adv_body)
        outer.addWidget(card3)
        outer.addSpacing(_s(10))

        # ---- Default-visible centered QR cards above Legend ----
        self._qr_widget = QWidget()
        self._qr_layout = QHBoxLayout(self._qr_widget)
        self._qr_layout.setContentsMargins(0, 0, 0, 0)
        # Separate the two QR cards by one displayed QR-image width.
        self._qr_layout.setSpacing(max(1, int(round(_s(264) / 2.0))))
        self._qr_widget.setVisible(False)
        outer.addWidget(self._qr_widget)
        outer.addSpacing(_s(8))

        # ---- Legend ----
        leg_widget = QWidget()
        leg = QHBoxLayout(leg_widget)
        leg.setContentsMargins(0, 0, 0, 0)
        leg.setSpacing(_s(8))
        leg.addStretch(1)
        leg_title = QLabel("Legend")
        leg_title.setObjectName("legendTitle")
        leg.addWidget(leg_title)
        for text, bg, fg in LEGEND:
            chip = QLabel(text)
            chip.setStyleSheet(
                f"background: {bg}; color: {fg}; border-radius: {_s(8)}px;"
                f"padding: {_s(3)}px {_s(10)}px; font-size: {_s(12)}px; font-weight: 700;"
            )
            chip.setFixedHeight(_s(24))
            leg.addWidget(chip)
        leg.addStretch(1)
        outer.addWidget(leg_widget)
        outer.addSpacing(_s(8))

        # ---- Queue table ----
        table_card = QFrame()
        table_card.setObjectName("tableCard")
        tlay = QVBoxLayout(table_card)
        tlay.setContentsMargins(_s(14), _s(10), _s(14), _s(10))
        tlay.setSpacing(0)
        self._queue_view = QueueView(self)
        tlay.addWidget(self._queue_view)
        outer.addWidget(table_card, 1)

        # ---- Latest Additions: three newest tracks added to the queue ----
        latest_card = QFrame()
        latest_card.setObjectName("tableCard")
        llay = QVBoxLayout(latest_card)
        llay.setContentsMargins(_s(14), _s(8), _s(14), _s(10))
        llay.setSpacing(_s(4))
        latest_title = QLabel("Latest Additions")
        latest_title.setObjectName("caption")
        llay.addWidget(latest_title)
        self._latest_view = LatestAdditionsView()
        llay.addWidget(self._latest_view)
        outer.addSpacing(_s(10))
        outer.addWidget(latest_card)

        # Initial state.
        self._sync_slider_widths()
        self._sync_now_playing()

    def _sync_slider_widths(self):
        """Keep both slider blocks the same width; shrink together on narrow
        windows so the transport rows stay on one line."""
        if not self._card1 or not self._sysvol_box or not self._vr_mix_box:
            return
        try:
            avail = self._card1.contentsRect().width() - 2 * _s(16)
            spacing = _s(12)
            item_w = _s(126)
            slider_w = avail - 3 * item_w - 3 * spacing
            slider_w = max(_s(170), min(_s(286), slider_w))
            self._sysvol_box.setFixedWidth(slider_w)
            self._vr_mix_box.setFixedWidth(slider_w)
        except Exception:
            pass

    def _bind_text_apply(self, entry: QLineEdit, getter, setter, ok_msg: str, label: str):
        def _apply():
            try:
                res = setter(entry.text())
                if res is not None:
                    text = str(res)
                    if text != entry.text():
                        entry.setText(text)
                if ok_msg:
                    print(ok_msg)
            except Exception as e:
                _report(f"{label} failed", e)

        entry.editingFinished.connect(_apply)

    def _place_window(self):
        if self.window is None:
            return
        try:
            screens = QGuiApplication.screens()
            primary = QGuiApplication.primaryScreen()
            target = None
            if len(screens) > 1 and primary is not None:
                for s in screens:
                    if s is not primary:
                        target = s
                        break
            if target is not None:
                geo = target.geometry()
                self.window.setGeometry(geo)
                self.window.showMaximized()
            else:
                avail = (primary.availableGeometry() if primary is not None else QRect(0, 0, _s(1250), _s(900)))
                h = min(_s(900), max(_s(600), avail.height() - _s(50)))
                w = min(_s(1250), max(_s(960), avail.width() - _s(40)))
                self.window.resize(w, h)
                self.window.show()
            self._set_dark_titlebar()
        except Exception as e:
            _report("Window placement failed", e)
            try:
                self.window.resize(_s(1250), _s(900))
                self.window.show()
            except Exception:
                pass

    def _set_dark_titlebar(self):
        if os.name != "nt" or self.window is None:
            return
        try:
            import ctypes

            hwnd = int(self.window.winId())
            value = ctypes.c_int(1)
            for attr in (20, 19):
                if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)
                ) == 0:
                    break
        except Exception:
            pass

    def _start_timers(self):
        self._refresh_timer = QTimer(self.window)
        self._refresh_timer.setInterval(1000)
        self._refresh_timer.timeout.connect(self._refresh_loop)
        self._refresh_timer.start()
        self._progress_timer = QTimer(self.window)
        self._progress_timer.setInterval(150)
        self._progress_timer.timeout.connect(self._progress_tick)
        self._progress_timer.start()

    # ---- periodic updates ----
    def _refresh_loop(self):
        try:
            if not self._running.is_set():
                return
            try:
                with self.player._playlist_lock:
                    q = list(self.player._queue)
            except Exception:
                q = []
            self._sync_vr_mix_slider()
            self.schedule_update(q)
            self._sync_now_playing()
            self._sync_offset_label()
            self._refresh_progress()
        except Exception as e:
            _report("Refresh loop failed", e)

    def _progress_tick(self):
        if not self._running.is_set():
            return
        try:
            self._sync_now_playing()
            self._refresh_progress()
        except Exception:
            pass

    def _sync_now_playing(self):
        try:
            ticker = self._np_ticker
            if ticker is None:
                return
            try:
                info = self.player.current_playing_info()
            except Exception:
                info = None
            if info:
                parts = [
                    p for p in (
                        info.get("title") or "",
                        info.get("artist") or "",
                    ) if p
                ]
                txt = " — ".join(parts) if parts else "(nothing)"
            else:
                txt = "(nothing)"
            if self._np_last_text == txt:
                return
            self._np_last_text = txt
            ticker.set_text(txt)
        except Exception:
            pass

    def _sync_offset_label(self):
        try:
            lbl = self._offset_lbl
            if lbl is None:
                return
            v = float(self.player.current_offset())
            txt = f"{v:+.1f}s"
            if lbl.text() != txt:
                lbl.setText(txt)
        except Exception:
            pass

    def _sync_vr_mix_slider(self):
        scale = self._vr_mix_scale
        if scale is None or self._vr_mix_controller is None:
            return
        try:
            if scale.isSliderDown():
                return
            target = int(round(float(self._vr_mix_controller.get_vocal_mix()) * 100.0))
            current = int(scale.value())
            if abs(target - current) > 1:
                scale.blockSignals(True)
                scale.setValue(target)
                scale.blockSignals(False)
                if self._vr_mix_value_lbl is not None:
                    self._vr_mix_value_lbl.setText(f"{target}%")
        except Exception:
            pass

    def _refresh_progress(self):
        try:
            mapping = {}
            snap = self._last_snapshot or []
            try:
                prog = self.player.preprocess_progress()
            except Exception:
                prog = None
            if prog:
                vid, stage, frac = prog
                for i, t in enumerate(snap):
                    if youtube_video_id(getattr(t, "url", "") or "") == vid:
                        mapping[i] = (str(stage), frac, CYAN)
                        break
            try:
                sp_prog = self.player.spotify_capture_progress()
            except Exception:
                sp_prog = None
            if sp_prog:
                sid, stage, frac = sp_prog
                for i, t in enumerate(snap):
                    if getattr(t, "platform", None) != "spotify":
                        continue
                    tsid = spotify_track_id(
                        getattr(t, "uri", None) or getattr(t, "url", "") or ""
                    )
                    if tsid and tsid == sid:
                        mapping[i] = (str(stage), frac, GREEN)
                        break
            if self._queue_view is not None:
                self._queue_view.set_progress(mapping)
        except Exception:
            pass

    # ---- controls ----
    def _shuffle_queue(self):
        try:
            self.player.shuffle_queue_within_tiers()
            print("Queue shuffled within tiers (NextUp window)")
            self.player.update_menu_file()
        except Exception as e:
            _report("Shuffle queue failed", e)

    def _next_track(self):
        try:
            self.player._play_next_from_queue()
            self.player.update_menu_file()
        except Exception as e:
            _report("Play next track failed", e)

    def _reset_counts(self):
        try:
            cleared = self.player.reset_play_counts()
            print(f"Play counts reset from NextUp window ({cleared} entries cleared)")
        except Exception as e:
            _report("Play count reset failed", e)

    def _toggle_adder(self):
        try:
            self.player.toggle_show_adder_menu()
            self.player.update_menu_file()
        except Exception as e:
            _report("Toggle adder failed", e)

    def _vr_on(self):
        try:
            self.player.activate_demucs_vr()
        except Exception as e:
            _report("VR ON failed", e)

    def _vroff(self):
        try:
            self.player.deactivate_demucs_vr()
        except Exception as e:
            _report("VR OFF failed", e)

    def _toggle_advanced(self):
        try:
            self._advanced_expanded = not self._advanced_expanded
            self._adv_body.setVisible(self._advanced_expanded)
            self._adv_header.setText("▾  Advanced" if self._advanced_expanded else "▸  Advanced")
            if self._advanced_expanded and self.window is not None:
                # Grow an unmaximized window if Advanced would squeeze the queue.
                try:
                    if not self.window.isMaximized():
                        hint = self.window.sizeHint()
                        primary = QGuiApplication.primaryScreen()
                        max_h = (
                            primary.availableGeometry().height() - _s(40)
                            if primary else _s(1000)
                        )
                        target_h = min(max_h, max(self.window.height(), hint.height()))
                        if target_h > self.window.height():
                            self.window.resize(self.window.width(), target_h)
                except Exception:
                    pass
        except Exception as e:
            _report("Toggle Advanced failed", e)

    def _on_pre_quality(self, text: str):
        try:
            h = int(str(text).lower().replace("p", ""))
            self.player.set_preprocess_height(h)
            print(f"Advanced quality: {h}p")
        except Exception as e:
            _report("Advanced quality failed", e)

    def _apply_cache_mb(self):
        try:
            mb = int(float(self._cache_entry.text()))
            self.player.set_preprocess_cache_mb(mb)
            val = str(int(self.player.get_preprocess_cache_mb()))
            if self._cache_entry.text() != val:
                self._cache_entry.setText(val)
            print(f"Advanced cache limit: {val}MB")
        except Exception as e:
            _report("Advanced cache limit failed", e)

    def _on_sep_mode(self, text: str):
        try:
            parallel = str(text).strip().lower() == "parallel"
            self.player.set_preprocess_sep_parallel(parallel)
            print(f"Advanced separator mode: {text}")
        except Exception as e:
            _report("Advanced separator mode failed", e)

    def _apply_sep_batch(self):
        try:
            batch = int(float(self._batch_entry.text()))
            self.player.set_preprocess_sep_batch(batch)
            val = str(int(self.player.get_preprocess_sep_batch()))
            if self._batch_entry.text() != val:
                self._batch_entry.setText(val)
            print(f"Advanced separator batch: {val}")
        except Exception as e:
            _report("Advanced separator batch failed", e)

    def _on_sp_cap(self, text: str):
        try:
            enabled = str(text).strip().lower() == "on"
            self.player.set_spotify_capture_enabled(enabled)
            print(f"Spotify cable capture: {text}")
        except Exception as e:
            _report("Spotify capture toggle failed", e)

    def _on_llm_fix(self, text: str):
        try:
            enabled = str(text).strip().lower() == "on"
            self.player.set_preprocess_llm_asr_correct(enabled)
            print(f"Advanced LLM ASR correction: {text}")
        except Exception as e:
            _report("Advanced LLM ASR correction failed", e)

    def _on_cohere_model(self, label: str):
        try:
            mid = dict(COHERE_MODEL_OPTIONS).get(
                str(label).strip(), normalize_cohere_model(label)
            )
            res = self.player.set_cohere_model(mid)
            if res is not None:
                mid = normalize_cohere_model(res)
            print(f"Advanced ASR model: {cohere_model_label(mid)}")
        except Exception as e:
            _report("Advanced ASR model failed", e)

    def _on_separator_preset(self, label: str):
        try:
            key = normalize_separator_preset(label)
            res = self.player.set_separator_preset(key)
            if res is not None:
                key = normalize_separator_preset(res)
            print(f"Advanced separator preset: {separator_preset_label(key)}")
        except Exception as e:
            _report("Advanced separator preset failed", e)

    def _on_vr_out_selected(self, name: str):
        try:
            if name == "Default":
                self.player.set_vr_output_selection("Default")
                print("VR output: system default (captured at VR ON)")
            else:
                res = self.player.set_vr_output_selection(name)
                print(f"VR output: {res}")
        except Exception as e:
            _report("VR output select failed", e)

    def _on_lyr_selected(self, text: str):
        try:
            self.player.set_lyrics_source(str(text).lower())
            print(f"Lyrics source: {text}")
        except Exception as e:
            _report("Lyrics source failed", e)

    def _on_lines_selected(self, text: str):
        try:
            self.player.set_display_lines(int(text))
            print(f"Display lines: {text}")
        except Exception as e:
            _report("Display lines failed", e)

    def _on_rom_selected(self, text: str):
        try:
            self.player.set_romanization_mode(str(text).lower())
            print(f"Romanization: {text}")
        except Exception as e:
            _report("Romanization mode failed", e)

    def _offset_step(self, delta: float):
        try:
            v = self.player.adjust_offset(delta)
            if self._offset_lbl is not None:
                self._offset_lbl.setText(f"{v:+.1f}s")
        except Exception as e:
            _report("Offset failed", e)

    def _font_step(self, delta: float):
        try:
            v = self.player.adjust_subtitle_scale(delta)
            if self._font_lbl is not None:
                self._font_lbl.setText(f"{int(round(v * 100))}%")
        except Exception as e:
            _report("Font size failed", e)

    def _reset_cache(self):
        def _do():
            try:
                removed, failed = self.player.reset_preprocess_cache()
                print(f"Advanced cache reset: {removed} entries removed, {failed} failed", flush=True)
            except Exception as e:
                _report("Reset cache failed", e)

        threading.Thread(target=_do, daemon=True).start()

    def _toggle_qr_display(self):
        try:
            if self._qr_widget is None:
                return
            if self._qr_visible:
                self._qr_widget.setVisible(False)
                self._qr_visible = False
                return
            youtube_url = getattr(self.player, "_youtube_url", "")
            spotify_url = getattr(self.player, "_spotify_url", "")
            if not spotify_url and not youtube_url:
                return
            urls_key = (spotify_url, youtube_url)
            if self._qr_urls_key != urls_key:
                lay = self._qr_layout
                while lay.count():
                    item = lay.takeAt(0)
                    w = item.widget()
                    if w is not None:
                        w.deleteLater()
                self._qr_images_refs = []
                lay.addStretch(1)
                qr_items = [
                    (n, u) for n, u in (
                        ("Spotify", spotify_url),
                        ("YouTube", youtube_url),
                    ) if u
                ]
                # Render at 2x for crisp high-DPI display (132 logical px, scaled).
                qr_target_px = _s(264)
                qr_images = _make_qr_images(qr_items, target_px=qr_target_px)
                if qr_images:
                    # Gap between the two QR cards equals one displayed QR width.
                    actual_px = max(1, int(round(qr_images[0][1].size[0] / 2.0)))
                    lay.setSpacing(actual_px)
                for name, pil_img in qr_images:
                    card = QFrame()
                    card.setObjectName("qrCard")
                    cl = QVBoxLayout(card)
                    cl.setContentsMargins(_s(11), _s(10), _s(11), _s(10))
                    cl.setSpacing(_s(6))
                    img_lbl = QLabel()
                    pm = _pil_to_pixmap(pil_img, 2.0)
                    img_lbl.setPixmap(pm)
                    img_lbl.setAlignment(Qt.AlignCenter)
                    self._qr_images_refs.append(pm)
                    cl.addWidget(img_lbl)
                    brow = QHBoxLayout()
                    brow.setContentsMargins(0, 0, 0, 0)
                    brow.setSpacing(_s(6))
                    brow.addStretch(1)
                    icon_lbl = QLabel()
                    ipm = _pil_to_pixmap(_make_brand_icon(name, _s(36)), 2.0)
                    icon_lbl.setPixmap(ipm)
                    self._qr_images_refs.append(ipm)
                    brow.addWidget(icon_lbl)
                    is_yt = name.lower().startswith("you")
                    brand = QLabel(name)
                    brand.setStyleSheet(
                        f"color: {'#ff453a' if is_yt else '#1ed760'};"
                        f"font-size: {_s(14)}px; font-weight: 700;"
                    )
                    brow.addWidget(brand)
                    brow.addStretch(1)
                    cl.addLayout(brow)
                    lay.addWidget(card, 0, Qt.AlignVCenter)
                lay.addStretch(1)
                self._qr_urls_key = urls_key
            self._qr_widget.setVisible(True)
            self._qr_visible = True
        except Exception as e:
            _report("Toggle QR display failed", e)

    def _delete_track_cache(self, track):
        try:
            if track is None:
                return
            key = (
                getattr(track, "platform", ""),
                getattr(track, "url", "") or getattr(track, "title", ""),
            )
            if key in self._cache_delete_busy:
                return
            self._cache_delete_busy.add(key)
            title = getattr(track, "title", "") or ""

            def _do():
                try:
                    r, f = self.player.delete_track_cache(track)
                    print(f"Deleted cache for '{title}': {r} removed, {f} failed", flush=True)
                except Exception as e:
                    _report("Delete track cache failed", e)
                finally:
                    self._cache_delete_busy.discard(key)
                    try:
                        self.player.update_menu_file()
                    except Exception:
                        pass

            threading.Thread(target=_do, daemon=True).start()
        except Exception as e:
            _report("Delete track cache failed", e)

    def _quit_app(self):
        try:
            try:
                self.player.save_ui_config()
            except Exception:
                pass
            self.player.stop_current(wait_after=False)
            try:
                self.player.shutdown()
            except Exception:
                pass
            self.player.stop_auto_refresh()
            self.player.stop_menu_window()
            os._exit(0)
        except Exception as e:
            _report("Quit app failed", e)
            try:
                self.stop()
            except Exception:
                pass

    def _on_close(self):
        if not self._stopping:
            self.stop()
