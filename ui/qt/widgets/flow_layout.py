"""Wrapping flow layout used by the Next Up transport/lyrics cards."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import QLayout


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
