"""PySide6 Next Up window for playlist player.

Player-facing API: ``Menu(player)`` with ``start()``, ``stop()`` and
``schedule_update(queue)``.
"""

from __future__ import annotations

import os
import threading
from typing import Optional

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QSlider, QVBoxLayout, QWidget,
)

from ui.qt.controller import MenuControllerMixin
from ui.qt.effects import apply_shadow
from ui.qt.responsive import ResponsiveLayoutMixin
from ui.qt.window_chrome import WindowChromeMixin
from ui.qt.panels.advanced import build_advanced_card
from ui.qt.panels.lyrics import build_lyrics_card
from ui.qt.panels.qr import build_qr_container
from ui.qt.panels.transport import build_transport_card
from ui.qt.snapshot import build_update_payload
from ui.qt.theme import (
    CYAN, LEGEND, PINK, _build_qss, _ensure_chevron_assets, _report, _s,
    _shade_hex, apply_ui_scale_for_screen,
)
from ui.qt.updates import MenuUpdatesMixin
from ui.qt.widgets.controls import (
    GradientStrip, _DropDownStyle, _ResizeHook, _RootWindow, _UpdateRelay,
)
from ui.qt.widgets.flow_layout import FlowLayout
from ui.qt.widgets.latest_additions import LatestAdditionsView
from ui.qt.widgets.queue_view import QueueView
from ui.qt.widgets.scrolling_line import ScrollingLine


class Menu(
    WindowChromeMixin, MenuControllerMixin, MenuUpdatesMixin,
    ResponsiveLayoutMixin,
):
    """PySide6 Next Up window."""

    def __init__(self, player):
        self.player = player
        self.app: Optional[QApplication] = None
        self._owns_app = False
        self.window: Optional[QWidget] = None
        self._windowed_geometry: Optional[QRect] = None
        self._fullscreen_screen = None
        self._maximize_check_timer = None
        self._esc_shortcut = None
        self._f11_shortcut = None
        self._toggle_fs_btn: Optional[QPushButton] = None
        self._quit_button: Optional[QPushButton] = None
        self._quit_hover_timer = None
        self._quit_resize_hook = None
        self._running = threading.Event()
        self._ui_ready = False
        self._stopping = False
        self._relay: Optional[_UpdateRelay] = None
        self._sig_lock = threading.Lock()
        self._last_queue_sig = None
        self._last_snapshot: list = []
        self._cache_delete_busy: set = set()
        self._qr_widget: Optional[QWidget] = None
        self._qr_layout: Optional[QHBoxLayout] = None
        self._qr_visible = False
        self._qr_urls_key = None
        self._qr_images_refs: list = []
        self._refresh_timer = None
        self._progress_timer = None
        self._adv_body: Optional[QWidget] = None
        self._adv_header: Optional[QPushButton] = None
        self._adv_card: Optional[QFrame] = None
        self._advanced_expanded = False
        self._np_last_text = "(nothing)"
        self._last_progress = None
        self._sysvol_scale: Optional[QSlider] = None
        self._sysvol_value_lbl: Optional[QLabel] = None
        self._sysvol_box: Optional[QWidget] = None
        self._vr_mix_box: Optional[QWidget] = None
        self._card1: Optional[QFrame] = None
        self._vr_mix_scale: Optional[QSlider] = None
        self._vr_mix_value_lbl: Optional[QLabel] = None
        self._vr_mix_controller = None
        self._offset_lbl: Optional[QLabel] = None
        self._font_lbl: Optional[QLabel] = None
        self._queue_view: Optional[QueueView] = None
        self._latest_view: Optional[LatestAdditionsView] = None
        self._top_ticker: Optional[ScrollingLine] = None
        self._np_ticker: Optional[ScrollingLine] = None
        self._body_host: Optional[QWidget] = None
        self._body_layout: Optional[QGridLayout] = None
        self._left_panel: Optional[QWidget] = None
        self._right_panel: Optional[QWidget] = None
        self._left_layout: Optional[QVBoxLayout] = None
        self._right_layout: Optional[QVBoxLayout] = None
        self._transport_card: Optional[QFrame] = None
        self._lyrics_card: Optional[QFrame] = None
        self._advanced_card: Optional[QFrame] = None
        self._legend_widget: Optional[QWidget] = None
        self._table_card: Optional[QFrame] = None
        self._latest_card: Optional[QFrame] = None
        self._layout_landscape: Optional[bool] = None
        self._applying_layout = False
        self._responsive_hook = None

    # ---- lifecycle ----
    def start(self):
        if self.window is not None:
            return
        self._running.set()
        self._stopping = False
        app = QApplication.instance()
        if app is None:
            app = QApplication(["sytktv"])
            self._owns_app = True
        self.app = app
        try:
            screens = QGuiApplication.screens()
            primary = QGuiApplication.primaryScreen()
            target = self._pick_target_screen(
                screens, primary, swapped=self._screen_swapped()
            )
            apply_ui_scale_for_screen(target)
            self._sync_player_playing_screen(screens, primary)
        except Exception as e:
            _report("UI scale setup failed", e)
        try:
            self._qt_style = _DropDownStyle()
            app.setStyle(self._qt_style)
        except Exception:
            try:
                app.setStyle("Fusion")
            except Exception:
                pass
        try:
            down_path, _right_path = _ensure_chevron_assets()
            app.setStyleSheet(_build_qss(down_path))
        except Exception as e:
            _report("Stylesheet setup failed", e)
        try:
            app.setQuitOnLastWindowClosed(True)
        except Exception:
            pass
        self._build_ui()
        self._ui_ready = True
        self._start_timers()
        self._place_window()
        try:
            self._toggle_qr_display()
        except Exception as e:
            _report("QR display failed", e)
        self._refresh_loop()

    def run_event_loop(self):
        if self.app is None:
            return 0
        prev_handler = None
        try:
            import signal

            def _sigint(_signum, _frame):
                try:
                    self.stop()
                except Exception:
                    pass

            prev_handler = signal.signal(signal.SIGINT, _sigint)
        except Exception:
            prev_handler = None
        try:
            return int(self.app.exec())
        finally:
            if prev_handler is not None:
                try:
                    import signal

                    signal.signal(signal.SIGINT, prev_handler)
                except Exception:
                    pass

    def stop(self):
        if self._stopping:
            return
        if not self._running.is_set() and self.window is None:
            return
        self._stopping = True
        self._running.clear()
        self._ui_ready = False
        try:
            save_cfg = getattr(self.player, "save_ui_config", None)
            if callable(save_cfg):
                save_cfg()
        except Exception:
            pass
        try:
            restore = getattr(self.player, "_restore_app_routing", None)
            if callable(restore):
                restore()
        except Exception:
            pass
        try:
            stop_cur = getattr(self.player, "stop_current", None)
            if callable(stop_cur):
                stop_cur(wait_after=False)
        except Exception:
            pass
        try:
            shutdown = getattr(self.player, "shutdown", None)
            if callable(shutdown):
                shutdown()
        except Exception:
            pass
        for timer in (self._refresh_timer, self._progress_timer, self._quit_hover_timer,
                      self._maximize_check_timer):
            try:
                if timer is not None:
                    timer.stop()
            except Exception:
                pass
        try:
            if self.window is not None:
                self.window.hide()
        except Exception:
            pass
        try:
            if self.app is not None:
                self.app.quit()
        finally:
            self.window = None
            self._quit_button = None
            self._ui_ready = False

    # ---- thread-safe queue updates ----
    def schedule_update(self, queue_snapshot: list):
        try:
            if not self._running.is_set() or not self._ui_ready or self._relay is None:
                return
            sig, payload = build_update_payload(self.player, queue_snapshot)
            with self._sig_lock:
                if sig == self._last_queue_sig:
                    return
                self._last_queue_sig = sig
            self._relay.updated.emit(payload)
        except Exception:
            pass

    # ---- UI construction ----
    def _build_ui(self):
        self._relay = _UpdateRelay()
        self._relay.updated.connect(self._apply_queue_update, Qt.QueuedConnection)
        root = _RootWindow(self._on_close, self._on_window_state_change)
        root.setObjectName("root")
        root.setWindowTitle("Next Up")
        root.setMinimumSize(_s(960), _s(600))
        self.window = root
        self._install_fullscreen_shortcuts(root)

        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        scroll = QScrollArea()
        scroll.setObjectName("mainScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        content = QWidget()
        content.setObjectName("content")
        scroll.setWidget(content)
        root_layout.addWidget(scroll)

        outer = QVBoxLayout(content)
        outer.setContentsMargins(_s(20), _s(14), _s(20), _s(14))
        outer.setSpacing(0)

        self._np_ticker = ScrollingLine("Playing:", CYAN, _s(29))
        self._top_ticker = ScrollingLine("Next:", PINK, _s(29))
        self._np_ticker.set_text("(nothing)")
        self._top_ticker.set_text("(none)")
        outer.addWidget(self._np_ticker)
        outer.addWidget(self._top_ticker)
        outer.addSpacing(_s(2))
        strip = GradientStrip()
        apply_shadow(strip, blur=8, y_offset=1, alpha=90, color=CYAN)
        outer.addWidget(strip)
        outer.addSpacing(_s(10))

        # ---- Build section cards once; orientation decides their placement ----
        # Card 1: transport + VR
        self._transport_card = build_transport_card(self)

        # Card 2: lyrics / offset / font
        self._lyrics_card = build_lyrics_card(self)

        # Card 3: Advanced
        self._advanced_card = build_advanced_card(self)

        # Default-visible centered QR cards above Legend
        self._qr_widget = build_qr_container(self)

        # Legend (wraps and stays centered when the landscape column narrows)
        self._legend_widget = QWidget()
        leg = FlowLayout(self._legend_widget, h_spacing=_s(5), v_spacing=_s(4))
        leg.setContentsMargins(0, 0, 0, 0)
        leg_title = QLabel("Legend")
        leg_title.setObjectName("legendTitle")
        leg.addWidget(leg_title)
        for text, bg, fg in LEGEND:
            chip = QLabel(text)
            chip.setStyleSheet(
                f"background: qlineargradient(x1:0, y1:0, x2:0, y2:1,"
                f" stop:0 {bg}, stop:1 {_shade_hex(bg, 145)}); color: {fg};"
                f" border: 1px solid rgba(255, 255, 255, 0.22);"
                f" border-radius: {_s(3)}px;"
                f" padding: {_s(1)}px {_s(7)}px; font-size: {_s(10)}px; font-weight: 700;"
            )
            chip.setFixedHeight(_s(17))
            leg.addWidget(chip)

        # Queue table
        self._table_card = QFrame()
        self._table_card.setObjectName("tableCard")
        tlay = QVBoxLayout(self._table_card)
        tlay.setContentsMargins(_s(14), _s(10), _s(14), _s(10))
        tlay.setSpacing(0)
        self._queue_view = QueueView(self)
        tlay.addWidget(self._queue_view)
        apply_shadow(self._table_card, blur=18, y_offset=6, alpha=110)

        # Latest Additions: three newest tracks added to the queue
        self._latest_card = QFrame()
        self._latest_card.setObjectName("tableCard")
        llay = QVBoxLayout(self._latest_card)
        llay.setContentsMargins(_s(14), _s(8), _s(14), _s(10))
        llay.setSpacing(_s(4))
        latest_title = QLabel("Latest Additions")
        latest_title.setObjectName("caption")
        llay.addWidget(latest_title)
        self._latest_view = LatestAdditionsView()
        llay.addWidget(self._latest_view)
        apply_shadow(self._latest_card, blur=16, y_offset=5, alpha=110)

        # ---- Responsive body: portrait = one column, landscape = two ----
        self._body_host = QWidget()
        self._body_layout = QGridLayout(self._body_host)
        self._body_layout.setContentsMargins(0, 0, 0, 0)
        self._body_layout.setSpacing(_s(12))
        self._left_panel = QWidget()
        self._left_layout = QVBoxLayout(self._left_panel)
        self._left_layout.setContentsMargins(0, 0, 0, 0)
        self._left_layout.setSpacing(_s(10))
        self._right_panel = QWidget()
        self._right_layout = QVBoxLayout(self._right_panel)
        self._right_layout.setContentsMargins(0, 0, 0, 0)
        self._right_layout.setSpacing(_s(10))
        outer.addWidget(self._body_host, 1)

        # ---- Hover-revealed quit button in the top-right corner ----
        self._create_quit_button(root)

        # Initial state. Choose the layout before first paint, then let resize
        # events keep it in sync when the window/screen changes orientation.
        self._apply_responsive_layout(force=True)
        self._responsive_hook = _ResizeHook(root, self._apply_responsive_layout)
        self._sync_slider_widths()
        self._sync_now_playing()
        self._sync_fullscreen_button()
        self._sync_screen_swap_button()

    def _sync_slider_widths(self):
        """Keep both slider blocks the same width; shrink together on narrow
        windows so the transport rows stay on one line."""
        if not self._card1 or not self._sysvol_box or not self._vr_mix_box:
            return
        try:
            avail = self._card1.contentsRect().width() - 2 * _s(16)
            spacing = _s(12)
            item_w = _s(126)
            slider_w = avail - 4 * item_w - 4 * spacing
            slider_w = max(_s(170), min(_s(286), slider_w))
            self._sysvol_box.setFixedWidth(slider_w)
            self._vr_mix_box.setFixedWidth(slider_w)
        except Exception:
            pass

    def _set_dark_titlebar(self):
        if os.name != "nt" or self.window is None:
            return
        try:
            import ctypes

            hwnd = int(self.window.winId())
            value = ctypes.c_int(1)
            for attr in (20, 19):
                if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)
                ) == 0:
                    break
        except Exception:
            pass

    def _start_timers(self):
        self._refresh_timer = QTimer(self.window)
        self._refresh_timer.setInterval(1000)
        self._refresh_timer.timeout.connect(self._refresh_loop)
        self._refresh_timer.start()
        self._progress_timer = QTimer(self.window)
        self._progress_timer.setInterval(150)
        self._progress_timer.timeout.connect(self._progress_tick)
        self._progress_timer.start()
        self._quit_hover_timer = QTimer(self.window)
        self._quit_hover_timer.setInterval(50)
        self._quit_hover_timer.timeout.connect(self._poll_quit_corner)
        self._quit_hover_timer.start()
