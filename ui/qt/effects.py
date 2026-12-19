"""Visual effect helpers (soft drop shadows) for the PySide6 UI."""

from __future__ import annotations

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QGraphicsDropShadowEffect

from ui.qt.theme import _s


def apply_shadow(widget, *, blur=18, y_offset=5, alpha=115, color="#000000"):
    """Attach a soft drop shadow to a widget.

    Blur radius and vertical offset use the UI scale so shadows stay
    proportional at the global 1.5x sizing.
    """
    if widget is None:
        return None
    try:
        effect = QGraphicsDropShadowEffect(widget)
        effect.setBlurRadius(float(max(1, _s(blur))))
        effect.setOffset(0.0, float(_s(y_offset)))
        c = QColor(color)
        c.setAlpha(int(alpha))
        effect.setColor(c)
        widget.setGraphicsEffect(effect)
        return effect
    except Exception:
        return None
