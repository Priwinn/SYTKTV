"""Window placement, fullscreen toggling and hover corner quit controls."""

from __future__ import annotations

import os

from PySide6.QtCore import QRect, QTimer, Qt
from PySide6.QtGui import QCursor, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import QPushButton

from ui.qt.effects import apply_shadow
from ui.qt.theme import _report, _s
from ui.qt.widgets.controls import _ResizeHook


class WindowChromeMixin:
    """Mixin providing fullscreen/maximize and top-right quit behavior."""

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

    def _create_quit_button(self, root):
        self._quit_button = QPushButton("✕", root)
        self._quit_button.setObjectName("cornerQuit")
        bsize = _s(28)
        self._quit_button.setFixedSize(bsize, bsize)
        self._quit_button.setCursor(Qt.PointingHandCursor)
        self._quit_button.setFocusPolicy(Qt.TabFocus)
        self._quit_button.setToolTip("Quit the app.")
        self._quit_button.clicked.connect(lambda: self._quit_app())
        apply_shadow(self._quit_button, blur=6, y_offset=2, alpha=130)
        self._quit_button.hide()
        self._position_quit_button()
        self._quit_resize_hook = _ResizeHook(root, self._position_quit_button)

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

    @staticmethod
    def _pick_target_screen(screens, primary):
        """Prefer a non-primary screen (second monitor), else primary/first."""
        if len(screens) > 1:
            for s in screens:
                if primary is None or (s is not primary and s != primary):
                    return s
        if primary is not None:
            return primary
        return screens[0] if screens else None

    def _place_window(self):
        if self.window is None:
            return
        try:
            screens = QGuiApplication.screens()
            primary = QGuiApplication.primaryScreen()
            target = self._pick_target_screen(screens, primary)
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
        win = getattr(self, "window", None)
        btn = getattr(self, "_quit_button", None)
        if win is None or btn is None:
            return
        try:
            margin = _s(6)
            btn.move(
                max(0, win.width() - btn.width() - margin),
                margin,
            )
        except Exception:
            pass

    @staticmethod
    def _quit_hot_rect(width: int, height: int, hot: int) -> QRect:
        hot_w = min(hot, max(0, width))
        hot_h = min(hot, max(0, height))
        return QRect(max(0, width - hot_w), 0, hot_w, hot_h)

    def _update_quit_corner(self, local_pos):
        win = self.window
        btn = self._quit_button
        if win is None or btn is None:
            return
        try:
            hot = _s(52)
            in_corner = (
                win.rect().contains(local_pos)
                and self._quit_hot_rect(win.width(), win.height(), hot).contains(local_pos)
            )
            if in_corner:
                if not btn.isVisible():
                    self._position_quit_button()
                    btn.show()
                btn.raise_()
            elif btn.isVisible():
                btn.hide()
        except Exception:
            pass

    def _poll_quit_corner(self):
        win = self.window
        if win is None or self._quit_button is None:
            return
        try:
            if not win.isVisible():
                if self._quit_button.isVisible():
                    self._quit_button.hide()
                return
            local = win.mapFromGlobal(QCursor.pos())
            self._update_quit_corner(local)
        except Exception:
            pass
