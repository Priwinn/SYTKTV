"""Display-role swapping between the playing screen and the UI screen."""

from __future__ import annotations

from PySide6.QtGui import QGuiApplication

from ui.qt.theme import (
    _build_qss,
    _ensure_chevron_assets,
    _report,
    _ui_scale,
    apply_ui_scale_for_screen,
)


class ScreenRolesMixin:
    """Choose UI/playing screens, persist swap state, and rebuild UI scaling."""

    @staticmethod
    def _pick_target_screen(screens, primary, swapped=False):
        """UI screen: primary when display roles are swapped, otherwise prefer
        a non-primary screen (second monitor), else primary/first."""
        if swapped:
            if primary is not None:
                return primary
            return screens[0] if screens else None
        if len(screens) > 1:
            for s in screens:
                if primary is None or (s is not primary and s != primary):
                    return s
        if primary is not None:
            return primary
        return screens[0] if screens else None

    @staticmethod
    def _pick_playing_screen(screens, primary, swapped=False):
        """Playing (mpv) screen: primary normally, non-primary when swapped."""
        if swapped:
            if len(screens) > 1:
                for s in screens:
                    if primary is None or (s is not primary and s != primary):
                        return s
            if primary is not None:
                return primary
            return screens[0] if screens else None
        if primary is not None:
            return primary
        return screens[0] if screens else None

    def _screen_swapped(self):
        try:
            fn = getattr(self.player, "get_swap_screens", None)
            if callable(fn):
                return bool(fn())
        except Exception:
            pass
        return False

    def _sync_screen_swap_button(self):
        btn = getattr(self, "_screen_swap_btn", None)
        if btn is None:
            return
        try:
            swapped = self._screen_swapped()
            playing = "secondary" if swapped else "primary"
            ui = "primary" if swapped else "secondary"
            btn.setToolTip(
                "Swap the playing screen and the UI screen "
                f"(currently playing: {playing}, UI: {ui})."
            )
        except Exception:
            pass

    def _sync_player_playing_screen(self, screens=None, primary=None,
                                    swapped=None):
        try:
            if screens is None:
                screens = QGuiApplication.screens()
            if primary is None:
                primary = QGuiApplication.primaryScreen()
            if swapped is None:
                swapped = self._screen_swapped()
            playing = self._pick_playing_screen(screens, primary, swapped)
            idx = 0
            try:
                if playing is not None and playing in screens:
                    idx = list(screens).index(playing)
            except Exception:
                idx = 0
            setter = getattr(self.player, "set_playing_screen_index", None)
            if callable(setter):
                setter(idx)
        except Exception:
            pass

    def _toggle_screen_swap(self):
        try:
            swapped = not self._screen_swapped()
            setter = getattr(self.player, "set_swap_screens", None)
            if callable(setter):
                setter(swapped)
            self._apply_screen_swap(swapped)
            self._sync_screen_swap_button()
            roles = (
                "playing secondary / UI primary"
                if swapped else "playing primary / UI secondary"
            )
            print(f"Display roles: {roles}", flush=True)
        except Exception as e:
            _report("Swap screens failed", e)

    def _apply_screen_swap(self, swapped=None):
        screens = QGuiApplication.screens()
        primary = QGuiApplication.primaryScreen()
        if swapped is None:
            swapped = self._screen_swapped()
        self._sync_player_playing_screen(screens, primary, swapped)
        target = self._pick_target_screen(screens, primary, swapped=swapped)
        if target is None:
            return
        old_scale = _ui_scale()
        new_scale = apply_ui_scale_for_screen(target)
        if (
            abs(new_scale - old_scale) > 1e-3
            and self.window is not None
            and self._ui_ready
        ):
            self._rebuild_ui_for_target(target)
        else:
            self._move_window_to_screen(target)

    def _move_window_to_screen(self, target):
        if self.window is None or target is None:
            return
        was_fullscreen = False
        was_maximized = False
        try:
            was_fullscreen = bool(self.window.isFullScreen())
            was_maximized = bool(self.window.isMaximized())
        except Exception:
            pass
        self._fullscreen_screen = target
        self._windowed_geometry = self._windowed_geometry_for_screen(target)
        self._apply_screen_min_size(target)
        try:
            self.window.setScreen(target)
        except Exception:
            pass
        try:
            if was_fullscreen:
                self.window.showNormal()
                self.window.setGeometry(
                    self._maximized_client_geometry_for_screen(target)
                )
                self.window.showFullScreen()
            elif was_maximized:
                self.window.showNormal()
                self.window.setGeometry(
                    self._maximized_client_geometry_for_screen(target)
                )
                self.window.showMaximized()
            else:
                self.window.setGeometry(self._windowed_geometry)
                self.window.show()
        except Exception:
            try:
                self.window.setGeometry(self._windowed_geometry)
                self.window.show()
            except Exception:
                pass
        self._sync_responsive_layout()
        self._sync_fullscreen_button()
        self._position_quit_button()
        self._set_dark_titlebar()

    def _rebuild_ui_for_target(self, target):
        app = self.app
        self._ui_ready = False
        for attr in (
            "_refresh_timer", "_progress_timer", "_quit_hover_timer",
            "_maximize_check_timer",
        ):
            timer = getattr(self, attr, None)
            if timer is not None:
                try:
                    timer.stop()
                except Exception:
                    pass
            setattr(self, attr, None)
        old_window = self.window
        self.window = None
        if old_window is not None:
            try:
                old_window.hide()
            except Exception:
                pass
            try:
                old_window.deleteLater()
            except Exception:
                pass
        for attr, val in (
            ("_qr_visible", False),
            ("_qr_urls_key", None),
            ("_qr_images_refs", []),
            ("_advanced_expanded", False),
            ("_adv_body", None),
            ("_adv_header", None),
            ("_adv_card", None),
            ("_layout_landscape", None),
            ("_responsive_hook", None),
            ("_relay", None),
            ("_last_queue_sig", None),
            ("_quit_button", None),
            ("_toggle_fs_btn", None),
            ("_screen_swap_btn", None),
            ("_esc_shortcut", None),
            ("_f11_shortcut", None),
            ("_card1", None),
            ("_transport_card", None),
            ("_lyrics_card", None),
            ("_advanced_card", None),
            ("_qr_widget", None),
            ("_qr_layout", None),
            ("_legend_widget", None),
            ("_table_card", None),
            ("_latest_card", None),
            ("_queue_view", None),
            ("_latest_view", None),
            ("_windowed_geometry", None),
            ("_np_last_text", "(nothing)"),
        ):
            setattr(self, attr, val)
        self._fullscreen_screen = target
        try:
            down_path, _right_path = _ensure_chevron_assets()
            app.setStyleSheet(_build_qss(down_path))
        except Exception as e:
            _report("Stylesheet rebuild failed", e)
        self._build_ui()
        self._ui_ready = True
        self._start_timers()
        self._place_window()
        try:
            self._toggle_qr_display()
        except Exception as e:
            _report("QR display failed", e)
        self._sync_screen_swap_button()
        try:
            self._refresh_loop()
        except Exception:
            pass
