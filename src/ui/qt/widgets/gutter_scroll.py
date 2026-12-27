"""Vertical scroll area whose content width never changes."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtWidgets import QFrame, QScrollArea


class GutterScroll(QScrollArea):
    """Always reserves the scroll bar's width and draws the bar only when
    there is something to scroll. A bar that comes and goes changes the width
    of the content, which makes wrapping rows jump."""

    def __init__(self, name: str, parent=None):
        super().__init__(parent)
        self.setObjectName(name)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        bar = self.verticalScrollBar()
        # The stylesheet hides the handle of a disabled bar.
        bar.setEnabled(False)
        bar.rangeChanged.connect(lambda low, high: bar.setEnabled(high > low))

    def gutter(self) -> int:
        self.ensurePolished()
        return self.verticalScrollBar().sizeHint().width()

    def minimumSizeHint(self) -> QSize:
        """Wide enough for the content: there is no horizontal scrolling."""
        hint = super().minimumSizeHint()
        content = self.widget()
        if content is not None:
            hint.setWidth(content.minimumSizeHint().width() + self.gutter())
        return hint

    def eventFilter(self, watched, event):
        if event.type() == QEvent.LayoutRequest and watched is self.widget():
            self.updateGeometry()
        return super().eventFilter(watched, event)
