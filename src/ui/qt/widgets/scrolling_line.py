"""Single-line auto-scrolling header widget (Playing/Next)."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import QSizePolicy, QWidget

from ui.qt.theme import FG, _s, _ui_scale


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
            self._offset += 2.5 * _ui_scale()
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
