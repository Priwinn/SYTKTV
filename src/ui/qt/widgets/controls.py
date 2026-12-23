"""Shared Qt controls, window hooks and small widget-factory helpers."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QEvent, QObject, QTimer, Qt, Signal
from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QComboBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QProxyStyle,
    QPushButton, QSizePolicy, QSlider, QStyle, QStyleOptionButton,
    QVBoxLayout, QWidget,
)

from ui.qt.effects import apply_shadow
from ui.qt.theme import CYAN, FG, PINK, _report, _s
from ui.qt.widgets.thin_slider import ThinSlider


class _UpdateRelay(QObject):
    updated = Signal(object)


class _RootWindow(QWidget):
    def __init__(self, on_close, on_state_change=None):
        super().__init__()
        self._on_close = on_close
        self._on_state_change = on_state_change

    def changeEvent(self, event):
        if event.type() == QEvent.WindowStateChange:
            try:
                if self._on_state_change:
                    self._on_state_change()
            except Exception:
                pass
        super().changeEvent(event)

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
        if event.type() in (QEvent.Resize, QEvent.Show):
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

    def setCurrentText(self, text):
        # Re-emit when programmatically re-selecting the current item so
        # callers that re-apply a setting still get the change signal.
        same = (str(text) == self.currentText())
        super().setCurrentText(text)
        if same:
            self.currentTextChanged.emit(str(text))


# ---- widget factory helpers (also exposed as Menu methods) ----

def make_caption(text: str) -> QLabel:
    w = QLabel(text)
    w.setObjectName("caption")
    w.setFixedHeight(_s(16))
    return w


def make_button(text: str, obj: str = "", width: int = 126,
                height: int = 44, radius: Optional[int] = None,
                size: Optional[int] = None) -> QPushButton:
    b = QPushButton(text)
    if obj:
        b.setObjectName(obj)
    b.setFixedSize(_s(width), _s(height))
    b.setCursor(Qt.PointingHandCursor)
    # Tab-focusable, but mouse clicks do not leave a sticky focus outline.
    b.setFocusPolicy(Qt.TabFocus)
    if radius is not None or size is not None:
        bits = []
        if radius is not None:
            bits.append(f"border-radius: {_s(radius)}px;")
        if size is not None:
            bits.append(f"font-size: {_s(size)}px;")
        b.setStyleSheet("QPushButton { " + " ".join(bits) + " }")
    if obj != "advHeader":
        apply_shadow(b, blur=8, y_offset=2, alpha=120)
    return b


def bind_tip(widget, tip: str):
    try:
        if widget is not None and tip:
            widget.setToolTip(tip)
    except Exception:
        pass
    return widget


def make_slider_block(menu, title: str, color_obj: str, width: int = 286):
    box = QWidget()
    box.setFixedWidth(_s(width))
    lay = QVBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(_s(5))
    top = QHBoxLayout()
    top.setContentsMargins(0, 0, 0, 0)
    top.setSpacing(0)
    cap = menu._caption(title)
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


def make_field(menu, grid: QGridLayout, row: int, col: int, caption: str,
               kind: str, value: str = "", values: Optional[list[str]] = None,
               password: bool = False):
    box = QWidget()
    lay = QVBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(_s(1))
    cap = menu._caption(caption)
    cap.setObjectName("fieldCaption")
    cap.setFixedHeight(_s(14))
    lay.addWidget(cap)
    if kind == "combo":
        w = ReliableComboBox()
        w.addItems(list(values or [value]))
        w.setFixedHeight(_s(24))
    else:
        w = QLineEdit(str(value or ""))
        w.setFixedHeight(_s(24))
        if password:
            w.setEchoMode(QLineEdit.Password)
    lay.addWidget(w)
    grid.addWidget(box, row, col)
    return w, cap


class SignButton(QPushButton):
    """Push button that centers its +/- glyph ink in the full button rect."""

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        # Use the proper minus glyph so it matches the plus sign's width/height.
        self._glyph = "\u2212" if text == "-" else text

    def paintEvent(self, event):
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        opt.text = ""
        p = QPainter(self)
        self.style().drawControl(QStyle.CE_PushButton, opt, p, self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        font = self.font()
        font.setBold(True)
        path = QPainterPath()
        path.addText(0.0, 0.0, font, self._glyph)
        bounds = path.boundingRect()
        center = QRectF(self.rect()).center()
        p.translate(center.x() - bounds.center().x(),
                    center.y() - bounds.center().y())
        p.fillPath(path, QColor("#f3f7ff"))


def make_hold_button(menu, text: str, callback, size: int = 34) -> QPushButton:
    b = SignButton(text)
    b.setObjectName("step")
    b.setFixedSize(_s(size), _s(size))
    b.setCursor(Qt.PointingHandCursor)
    b.setFocusPolicy(Qt.TabFocus)
    font = b.font()
    font.setPixelSize(_s(15))
    font.setBold(True)
    b.setFont(font)
    b.setStyleSheet(
        f"QPushButton {{ border-radius: {_s(5)}px; font-size: {_s(15)}px; }}"
    )
    apply_shadow(b, blur=8, y_offset=2, alpha=120)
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


def bind_text_apply(entry: QLineEdit, getter, setter, ok_msg: str, label: str):
    def _apply():
        try:
            # editingFinished also fires on plain focus loss; re-applying an
            # unchanged value would e.g. restart the remote cache server.
            if entry.text() == str(getter() or ""):
                return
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
