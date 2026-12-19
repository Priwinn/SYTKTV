"""Thin custom-painted slider used for System Volume and Voice Mix."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QRadialGradient
from PySide6.QtWidgets import QSizePolicy, QSlider

from ui.qt.theme import CYAN, _s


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
        # Thin, borderless rail with a subtle vertical gradient.
        rail_grad = QLinearGradient(0.0, cy - th / 2.0, 0.0, cy + th / 2.0)
        rail_grad.setColorAt(0.0, QColor("#22344a"))
        rail_grad.setColorAt(1.0, QColor("#36506c"))
        p.setPen(Qt.NoPen)
        p.setBrush(rail_grad)
        p.drawRoundedRect(QRectF(x0, cy - th / 2.0, x1 - x0, th), rad, rad)
        # Gradient-filled portion up to the knob.
        cx = self._x_from_value(self.value())
        fw = max(0.0, cx - x0)
        if fw > 0.0:
            fill_grad = QLinearGradient(x0, cy, x0 + max(fw, 1.0), cy)
            fill_grad.setColorAt(0.0, QColor(self._accent))
            fill_grad.setColorAt(1.0, QColor(self._accent).lighter(140))
            p.setBrush(fill_grad)
            p.drawRoundedRect(QRectF(x0, cy - th / 2.0, fw, th), rad, rad)
        # Soft accent halo around the borderless dial.
        halo = QColor(self._accent)
        halo.setAlpha(75)
        p.setBrush(halo)
        p.drawEllipse(QPointF(cx, cy), r * 1.55, r * 1.55)
        p.setBrush(QColor(0, 0, 0, 85))
        p.drawEllipse(QPointF(cx, cy + r * 0.22), r, r)
        # Glossy gradient knob, centered on the rounded rail ends at extremes.
        knob_grad = QRadialGradient(cx - r * 0.35, cy - r * 0.42, r * 1.55)
        knob_grad.setColorAt(0.0, QColor("#ffffff"))
        knob_grad.setColorAt(0.65, QColor("#eef6ff"))
        knob_grad.setColorAt(1.0, QColor("#c7d8ea"))
        p.setBrush(knob_grad)
        p.drawEllipse(QPointF(cx, cy), r, r)
