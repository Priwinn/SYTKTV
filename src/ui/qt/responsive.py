"""Portrait/landscape responsive layout switching for the Next Up window."""

from __future__ import annotations

from PySide6.QtGui import QGuiApplication

from ui.qt.theme import _report, _s


class ResponsiveLayoutMixin:
    """Mixin providing orientation detection and two-column landscape layout."""

    @staticmethod
    def _clear_box_layout(layout):
        """Remove layout items without deleting the section widgets."""
        if layout is None:
            return
        while layout.count():
            item = layout.takeAt(0)
            # Widgets stay parented/alive and are re-added by the new layout;
            # spacers/stretch items are simply discarded.
            _ = item

    def _is_landscape_layout(self) -> bool:
        """True when the current window (or target screen) is landscape."""
        width = height = 0
        try:
            if self.window is not None and self.window.isVisible():
                width, height = self.window.width(), self.window.height()
        except Exception:
            width = height = 0
        if width <= 0 or height <= 0:
            screen = getattr(self, "_fullscreen_screen", None)
            if screen is None:
                try:
                    swapped = (
                        self._screen_swapped()
                        if hasattr(self, "_screen_swapped") else False
                    )
                    screen = self._pick_target_screen(
                        QGuiApplication.screens(), QGuiApplication.primaryScreen(),
                        swapped=swapped,
                    )
                except Exception:
                    screen = None
            try:
                if screen is not None:
                    geo = screen.availableGeometry()
                    width, height = geo.width(), geo.height()
            except Exception:
                width = height = 0
        if width <= 0 or height <= 0:
            return False
        # Small hysteresis around square avoids layout flapping at 1:1.
        return width >= height * 1.1

    def _apply_responsive_layout(self, force=False):
        """Switch between the portrait stack and the landscape two-column view."""
        if self.window is None or self._body_layout is None:
            return
        if self._applying_layout:
            return
        landscape = self._is_landscape_layout()
        if not force and landscape == self._layout_landscape:
            return
        self._applying_layout = True
        try:
            self._layout_landscape = landscape
            self._clear_box_layout(self._body_layout)
            self._clear_box_layout(self._left_layout)
            self._clear_box_layout(self._right_layout)
            if self._left_scroll.widget() is not None:
                self._left_scroll.takeWidget()
            if landscape:
                # Left column: controls. Right column: Queue + Latest Additions.
                for widget in (
                    self._transport_card, self._lyrics_card,
                    self._advanced_card, self._qr_widget, self._legend_widget,
                ):
                    self._left_layout.addWidget(widget)
                self._left_layout.addStretch(1)
                self._right_layout.addWidget(self._table_card, 1)
                self._right_layout.addWidget(self._latest_card, 0)
                self._left_scroll.setWidget(self._left_panel)
                # setWidget() turns this on; keep the window background.
                self._left_panel.setAutoFillBackground(False)
                self._body_layout.addWidget(self._left_scroll, 0, 0)
                # The scroll bar's gutter is part of the gap between columns.
                self._body_layout.setHorizontalSpacing(
                    max(0, _s(12) - self._left_scroll.gutter())
                )
                self._body_layout.addWidget(self._right_panel, 0, 1)
                self._body_layout.setColumnStretch(0, 11)
                self._body_layout.setColumnStretch(1, 9)
                self._body_layout.setRowStretch(0, 1)
                self._left_scroll.show()
                self._right_panel.show()
            else:
                # Portrait: original single stacked column.
                for widget in (
                    self._transport_card, self._lyrics_card,
                    self._advanced_card, self._qr_widget, self._legend_widget,
                ):
                    self._left_layout.addWidget(widget)
                self._left_layout.addWidget(self._table_card, 1)
                self._left_layout.addWidget(self._latest_card, 0)
                self._body_layout.addWidget(self._left_panel, 0, 0, 1, 2)
                self._body_layout.setColumnStretch(0, 1)
                self._body_layout.setColumnStretch(1, 0)
                self._body_layout.setRowStretch(0, 1)
                self._left_scroll.hide()
                self._right_panel.hide()
            self._left_panel.show()
            self._body_host.updateGeometry()
            self._sync_slider_widths()
        except Exception as e:
            _report("Responsive layout failed", e)
        finally:
            self._applying_layout = False
