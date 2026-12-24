"""PySide6 Next Up window for playlist player.

Player-facing API: ``Menu(player)`` with ``start()``, ``stop()`` and
``schedule_update(queue)``.

This module is a thin compatibility facade over :mod:`ui.qt`; it re-exports
``Menu`` plus the theme, widget and helper names that existing callers and
tests import from ``ui.menu_window_qt``.
"""

from __future__ import annotations

from ui.qt import theme as _theme
from ui.qt.menu import Menu
from ui.qt.snapshot import _queue_col_layout
from ui.qt.theme import (
    BG,
    CARD,
    CYAN,
    DIM,
    EDGE,
    FIELD,
    FG,
    GREEN,
    LEGEND,
    PANEL,
    PINK,
    RED,
    TREE_BG,
    _CAT_PALETTE,
    _assets_dir,
    _build_qss,
    _ensure_chevron_assets,
    _pil_to_pixmap,
    _report,
    _s,
)
from ui.qt.widgets.controls import (
    GradientStrip,
    ReliableComboBox,
    _DropDownStyle,
    _ResizeHook,
    _RootWindow,
    _UpdateRelay,
)
from ui.qt.widgets.flow_layout import FlowLayout
from ui.qt.widgets.latest_additions import LatestAdditionsView
from ui.qt.widgets.queue_view import QueueView
from ui.qt.widgets.scrolling_line import ScrollingLine
from ui.qt.widgets.thin_slider import ThinSlider

__all__ = [
    "BG", "PANEL", "CARD", "FIELD", "EDGE", "TREE_BG", "FG", "DIM",
    "CYAN", "PINK", "GREEN", "RED", "_CAT_PALETTE", "LEGEND", "UI_SCALE",  # noqa: F822  (see __getattr__)
    "_s", "_report", "_pil_to_pixmap", "_queue_col_layout", "_assets_dir",
    "_ensure_chevron_assets", "_build_qss",
    "_UpdateRelay", "_RootWindow", "_ResizeHook", "GradientStrip",
    "_DropDownStyle", "ReliableComboBox", "FlowLayout", "ThinSlider",
    "ScrollingLine", "QueueView", "LatestAdditionsView", "Menu",
]


def __getattr__(name):
    if name == "UI_SCALE":
        return _theme.UI_SCALE
    raise AttributeError(name)
