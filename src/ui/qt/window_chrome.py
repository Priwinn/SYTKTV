"""Window placement, fullscreen toggling and hover corner quit controls."""

from __future__ import annotations

import os

from PySide6.QtCore import QPointF, QRect, QSize, QTimer, Qt
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QIcon,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
    QShortcut,
)
from PySide6.QtWidgets import QPushButton

from ui.qt.effects import apply_shadow
from ui.qt.screen_roles import ScreenRolesMixin
from ui.qt.theme import _report, _s
from ui.qt.widgets.controls import _ResizeHook


def _make_swap_icon(px):
    """Square loop made of two arrows pointing at each other's tail."""
    dpr = 2
    side = max(8, int(px) * dpr)
    pm = QPixmap(side, side)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    color = QColor("#e0f2fe")
    pen = QPen(color)
    pen.setWidthF(max(1.4, float(px) * 0.085))
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    s = float(px)
    x0, x1 = s * 0.25, s * 0.75
    y0, y1 = s * 0.25, s * 0.75
    mid = s * 0.5
    head = s * 0.15
    half = s * 0.11
    # Top/right arrow: left-mid -> top-left -> top-right -> down to right-mid.
    p.drawLine(QPointF(x0, mid), QPointF(x0, y0))
    p.drawLine(QPointF(x0, y0), QPointF(x1, y0))
    p.drawLine(QPointF(x1, y0), QPointF(x1, mid - head))
    p.setBrush(color)
    p.drawPolygon(QPolygonF([
        QPointF(x1, mid),
        QPointF(x1 - half, mid - head),
        QPointF(x1 + half, mid - head),
    ]))
    # Bottom/left arrow: right-mid -> bottom-right -> bottom-left -> up to left-mid.
    p.setBrush(Qt.NoBrush)
    p.drawLine(QPointF(x1, mid), QPointF(x1, y1))
    p.drawLine(QPointF(x1, y1), QPointF(x0, y1))
    p.drawLine(QPointF(x0, y1), QPointF(x0, mid + head))
    p.setBrush(color)
    p.drawPolygon(QPolygonF([
        QPointF(x0, mid),
        QPointF(x0 - half, mid + head),
        QPointF(x0 + half, mid + head),
    ]))
    p.end()
    return QIcon(pm)


class WindowChromeMixin(ScreenRolesMixin):
    """Mixin providing fullscreen/maximize and top-right corner buttons."""

    def _install_fullscreen_shortcuts(self, root):
        try:
            self._esc_shortcut = QShortcut(QKeySequence(Qt.Key_Escape), root)
            self._esc_shortcut.setContext(Qt.WindowShortcut)
            self._esc_shortcut.activated.connect(self._exit_fullscreen)
            self._f11_shortcut = QShortcut(QKeySequence(Qt.Key_F11), root)
            self._f11_shortcut.setContext(Qt.WindowShortcut)
            self._f11_shortcut.activated.connect(self._toggle_fullscreen)
        except Exception as e:
            _report("Fullscreen shortcuts failed", e)

    def _create_corner_buttons(self, root):
        bsize = _s(28)
        self._quit_button = QPushButton("✕", root)
        self._quit_button.setObjectName("cornerQuit")
        self._quit_button.setFixedSize(bsize, bsize)
        self._quit_button.setCursor(Qt.PointingHandCursor)
        self._quit_button.setFocusPolicy(Qt.TabFocus)
        self._quit_button.setToolTip("Quit the app.")
        self._quit_button.clicked.connect(lambda: self._quit_app())
        apply_shadow(self._quit_button, blur=6, y_offset=2, alpha=130)
        self._quit_button.show()

        self._screen_swap_btn = QPushButton(root)
        self._screen_swap_btn.setObjectName("cornerSwap")
        self._screen_swap_btn.setFixedSize(bsize, bsize)
        self._screen_swap_btn.setIcon(_make_swap_icon(bsize))
        self._screen_swap_btn.setIconSize(QSize(bsize, bsize))
        self._screen_swap_btn.setCursor(Qt.PointingHandCursor)
        self._screen_swap_btn.setFocusPolicy(Qt.TabFocus)
        self._screen_swap_btn.clicked.connect(lambda: self._toggle_screen_swap())
        apply_shadow(self._screen_swap_btn, blur=6, y_offset=2, alpha=130)
        self._screen_swap_btn.show()
        self._sync_screen_swap_button()
        self._position_corner_buttons()
        self._quit_resize_hook = _ResizeHook(root, self._position_corner_buttons)

    def _create_quit_button(self, root):
        self._create_corner_buttons(root)

    def _apply_screen_min_size(self, screen):
        """Keep the scaled minimum window size inside the current screen
        (portrait/secondary monitors can be narrower than the 1.5x minimum)."""
        if self.window is None:
            return
        try:
            if screen is not None:
                avail = screen.availableGeometry()
                min_w = min(_s(960), max(1, avail.width()))
                min_h = min(_s(600), max(1, avail.height()))
            else:
                min_w, min_h = _s(960), _s(600)
            self.window.setMinimumSize(min_w, min_h)
        except Exception:
            pass

    def _windowed_geometry_for_screen(self, screen) -> QRect:
        avail = QRect(0, 0, _s(1250), _s(900))
        if screen is not None:
            try:
                avail = screen.availableGeometry()
            except Exception:
                pass
        min_w = min(_s(960), max(1, avail.width()))
        min_h = min(_s(600), max(1, avail.height()))
        max_w = min(_s(1250), max(1, avail.width()))
        max_h = min(_s(900), max(1, avail.height()))
        h = min(max_h, max(min_h, avail.height() - _s(50)))
        w = min(max_w, max(min_w, avail.width() - _s(40)))
        x = avail.x() + max(0, (avail.width() - w) // 2)
        y = avail.y() + max(0, (avail.height() - h) // 2)
        return QRect(x, y, w, h)

    def _maximized_client_geometry_for_screen(self, screen) -> QRect:
        """Client rect a maximized window gets on this screen. Used as the
        launch normal geometry so fullscreen -> maximized keeps the same size
        instead of flashing the normal geometry first."""
        avail = QRect(0, 0, _s(1250), _s(900))
        if screen is not None:
            try:
                avail = screen.availableGeometry()
            except Exception:
                pass
        caption = 0
        try:
            if os.name == "nt":
                import ctypes

                dpr = float(screen.devicePixelRatio()) if screen is not None else 1.0
                try:
                    cap_px = ctypes.windll.user32.GetSystemMetricsForDpi(
                        4, int(round(96.0 * dpr))
                    )  # SM_CYCAPTION
                except Exception:
                    cap_px = ctypes.windll.user32.GetSystemMetrics(4)
                caption = int(round(cap_px / max(1.0, dpr)))
        except Exception:
            caption = 0
        if caption <= 0 or caption >= avail.height():
            return QRect(avail)
        return QRect(
            avail.x(), avail.y() + caption, avail.width(), avail.height() - caption
        )

    def _place_window(self):
        if self.window is None:
            return
        try:
            screens = QGuiApplication.screens()
            primary = QGuiApplication.primaryScreen()
            target = self._pick_target_screen(
                screens, primary, swapped=self._screen_swapped()
            )
            self._windowed_geometry = self._windowed_geometry_for_screen(target)
            self._fullscreen_screen = target
            self._apply_screen_min_size(target)
            if target is not None:
                try:
                    self.window.setGeometry(
                        self._maximized_client_geometry_for_screen(target)
                    )
                except Exception:
                    try:
                        self.window.setGeometry(target.geometry())
                    except Exception:
                        pass
            self.window.showFullScreen()
            self._sync_responsive_layout()
            self._sync_fullscreen_button()
            self._position_quit_button()
            self._set_dark_titlebar()
        except Exception as e:
            _report("Window placement failed", e)
            try:
                if self._windowed_geometry is None:
                    self._windowed_geometry = self._windowed_geometry_for_screen(None)
                self.window.setGeometry(self._windowed_geometry)
                self.window.show()
                self._sync_responsive_layout()
            except Exception:
                pass

    def _sync_responsive_layout(self):
        """Re-evaluate portrait/landscape layout after window state changes."""
        fn = getattr(self, "_apply_responsive_layout", None)
        if callable(fn):
            try:
                fn()
            except Exception:
                pass

    def _screen_for_window(self):
        if self.window is not None:
            try:
                screen = self.window.screen()
                if screen is not None:
                    return screen
            except Exception:
                pass
        try:
            return self._fullscreen_screen or QGuiApplication.primaryScreen()
        except Exception:
            return self._fullscreen_screen

    def _on_window_state_change(self):
        self._sync_fullscreen_button()
        if self.window is None:
            return
        self._sync_responsive_layout()
        try:
            if self.window.isMaximized() and not self.window.isFullScreen():
                self._schedule_maximize_check()
        except Exception:
            pass

    def _schedule_maximize_check(self):
        try:
            timer = getattr(self, "_maximize_check_timer", None)
            if timer is None:
                timer = QTimer(self.window)
                timer.setSingleShot(True)
                timer.setInterval(220)
                timer.timeout.connect(self._ensure_maximized_to_screen)
                self._maximize_check_timer = timer
            timer.start()
        except Exception:
            pass

    def _ensure_maximized_to_screen(self):
        """Re-maximize if the window manager left a maximized window
        smaller than the available screen area."""
        if self.window is None:
            return
        try:
            if not self.window.isMaximized() or self.window.isFullScreen():
                return
            screen = self._screen_for_window()
            if screen is None:
                return
            avail = screen.availableGeometry()
            frame = self.window.frameGeometry()
            tol = max(4, _s(4))
            too_small = (
                frame.left() > avail.left() + tol
                or frame.top() > avail.top() + tol
                or frame.right() < avail.right() - tol
                or frame.bottom() < avail.bottom() - tol
            )
            if too_small:
                self.window.showMaximized()
        except Exception:
            pass

    def _exit_fullscreen(self):
        if self.window is None:
            return
        try:
            if not self.window.isFullScreen():
                return
            # Switch straight from fullscreen to maximized in one state change
            # so the window never flashes a normal-size intermediate frame.
            self._apply_screen_min_size(
                self._fullscreen_screen or self._screen_for_window()
            )
            self.window.showMaximized()
            self._sync_fullscreen_button()
            self._set_dark_titlebar()
        except Exception as e:
            _report("Exit full screen failed", e)

    def _clear_toggle_button_state(self):
        btn = getattr(self, "_toggle_fs_btn", None)
        if btn is None:
            return
        try:
            if btn.isDown():
                btn.setDown(False)
            if btn.hasFocus():
                btn.clearFocus()
            btn.update()
        except Exception:
            pass

    def _toggle_fullscreen(self):
        if self.window is None:
            return
        try:
            if self.window.isFullScreen():
                self._exit_fullscreen()
            else:
                self._fullscreen_screen = self._screen_for_window()
                self._apply_screen_min_size(self._fullscreen_screen)
                if not self.window.isMaximized():
                    geo = self.window.geometry()
                    if geo.isValid():
                        self._windowed_geometry = QRect(geo)
                self.window.showFullScreen()
                self._sync_fullscreen_button()
            # The click changes window state mid-release; reset the button once
            # the event loop resumes so no pressed/focus styling sticks.
            QTimer.singleShot(0, self._clear_toggle_button_state)
        except Exception as e:
            _report("Toggle full screen failed", e)
            self._clear_toggle_button_state()

    def _sync_fullscreen_button(self):
        btn = getattr(self, "_toggle_fs_btn", None)
        if btn is None or self.window is None:
            return
        try:
            btn.setText("Maximize" if self.window.isFullScreen() else "Fullscreen")
        except Exception:
            pass

    def _position_quit_button(self):
        self._position_corner_buttons()

    def _position_corner_buttons(self):
        win = getattr(self, "window", None)
        btn = getattr(self, "_quit_button", None)
        swap = getattr(self, "_screen_swap_btn", None)
        if win is None:
            return
        try:
            margin = _s(6)
            gap = _s(6)
            x = max(0, win.width() - margin)
            if btn is not None:
                x = max(0, x - btn.width())
                btn.move(x, margin)
                if not btn.isVisible():
                    btn.show()
                try:
                    btn.raise_()
                except Exception:
                    pass
            if swap is not None:
                sw_x = max(0, x - gap - swap.width()) if btn is not None else max(0, x - swap.width())
                swap.move(sw_x, margin)
                if not swap.isVisible():
                    swap.show()
                try:
                    swap.raise_()
                except Exception:
                    pass
        except Exception:
            pass
