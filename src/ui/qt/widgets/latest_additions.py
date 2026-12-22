"""Read-only three-row Latest Additions table widget."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QWidget

from ui.qt.snapshot import _queue_col_layout
from ui.qt.theme import _CAT_PALETTE, FG, TREE_BG, _s


class LatestAdditionsView(QWidget):
    """Read-only three-row table of the latest tracks added to the queue."""

    ROWS = 3
    ROW_GAP = 1.0
    HEADER_H = 0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows: list[dict] = []
        self.show_adder = False
        self.ROW_H = _s(34)
        self.setFixedHeight(self.ROWS * self.ROW_H + _s(8))
        self._row_font = QFont("Segoe UI")
        self._row_font.setPixelSize(_s(14))
        self._row_font_bold = QFont(self._row_font)
        self._row_font_bold.setWeight(QFont.Bold)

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
        bg_grad = QLinearGradient(0.0, 0.0, 0.0, float(h))
        bg_grad.setColorAt(0.0, QColor("#1c2f45"))
        bg_grad.setColorAt(1.0, QColor("#132235"))
        p.fillRect(self.rect(), QBrush(bg_grad))
        row_w = w - float(_s(12))
        cols = _queue_col_layout(row_w, self.show_adder)
        fmt = QFontMetrics(self._row_font)
        for i in range(self.ROWS):
            if i >= len(self.rows):
                break
            row = self.rows[i]
            y = i * self.ROW_H
            rect = QRectF(float(_s(6)), y, row_w,
                          self.ROW_H - self.ROW_GAP)
            even_bg, odd_bg, fg = _CAT_PALETTE.get(
                row.get("cat", ""), (TREE_BG, TREE_BG, FG)
            )
            base = QColor(odd_bg if (i % 2) else even_bg)
            row_grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
            row_grad.setColorAt(0.0, base.lighter(118))
            row_grad.setColorAt(1.0, base.darker(108))
            p.setPen(QPen(QColor(255, 255, 255, 24), 1.0))
            p.setBrush(QBrush(row_grad))
            p.drawRoundedRect(rect, float(_s(4)), float(_s(4)))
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
