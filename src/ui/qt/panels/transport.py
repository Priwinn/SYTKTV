"""Transport + VR card builder for the Next Up window."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QVBoxLayout, QWidget

from ui.qt.effects import apply_shadow
from ui.qt.theme import _report, _s
from ui.qt.widgets.controls import ReliableComboBox, _ResizeHook
from ui.qt.widgets.flow_layout import FlowLayout


def build_transport_card(menu) -> QFrame:
    """Build Card 1 (transport + VR) and populate menu widget attributes."""
    card1 = QFrame()
    card1.setObjectName("card")
    menu._card1 = card1
    c1 = QVBoxLayout(card1)
    c1.setContentsMargins(_s(16), _s(12), _s(16), _s(12))
    c1.setSpacing(_s(10))

    r1 = FlowLayout(h_spacing=_s(12), v_spacing=_s(10))
    b_next = menu._make_button("Next", obj="pink")
    b_shuffle = menu._make_button("Shuffle")
    b_next.clicked.connect(menu._next_track)
    b_shuffle.clicked.connect(menu._shuffle_queue)
    menu._bind_tip(b_next, "Skip to the next song.")
    menu._bind_tip(b_shuffle, "Mix up the songs coming up next.")
    r1.addWidget(b_next)
    r1.addWidget(b_shuffle)

    sys_box, sys_slider, sys_val, sys_cap = menu._make_slider_block(
        "System Volume", "sysvol", 286
    )
    menu._bind_tip(sys_cap, "Windows system output volume.")
    menu._sysvol_scale = sys_slider
    menu._sysvol_value_lbl = sys_val
    menu._sysvol_box = sys_box
    try:
        sv_init = menu.player.get_system_volume()
    except Exception:
        sv_init = None
    if sv_init is None:
        sv_init = 0.5
    try:
        sv_init = max(0.0, min(1.0, float(sv_init)))
    except Exception:
        sv_init = 0.5
    sv_int = int(round(sv_init * 100.0))
    sys_slider.setValue(sv_int)
    sys_val.setText(f"{sv_int}%")

    def _on_sysvol_change(value):
        try:
            v = float(value)
            sys_val.setText(f"{int(round(v))}%")
            menu.player.set_system_volume(v / 100.0)
        except Exception as e:
            _report("System volume change failed", e)

    sys_slider.valueChanged.connect(_on_sysvol_change)
    r1.addWidget(sys_box)

    # Fullscreen / maximize toggle (replaces the old transport Quit button).
    b_fs = menu._make_button("Fullscreen")
    b_fs.clicked.connect(menu._toggle_fullscreen)
    menu._bind_tip(
        b_fs,
        "Switch between fullscreen and a maximized window "
        "(Esc exits fullscreen, F11 re-enters).",
    )
    menu._toggle_fs_btn = b_fs
    r1.addWidget(b_fs)

    b_swap = menu._make_button("Swap Screens")
    b_swap.clicked.connect(menu._toggle_screen_swap)
    menu._bind_tip(
        b_swap,
        "Swap the playing screen and the UI screen "
        "(playing on primary / UI on secondary, or reversed).",
    )
    menu._screen_swap_btn = b_swap
    r1.addWidget(b_swap)
    c1.addLayout(r1)

    r2 = FlowLayout(h_spacing=_s(12), v_spacing=_s(10))
    b_vron = menu._make_button("VR ON", obj="go")
    b_vroff = menu._make_button("VR OFF")
    b_vron.clicked.connect(menu._vr_on)
    b_vroff.clicked.connect(menu._vroff)
    menu._bind_tip(b_vron, "Turn vocal removal on using your saved voice mix.")
    menu._bind_tip(b_vroff, "Turn vocal removal off and restore normal sound.")
    r2.addWidget(b_vron)
    r2.addWidget(b_vroff)

    mix_box, mix_slider, mix_val, mix_cap = menu._make_slider_block(
        "Voice Mix", "mix", 286
    )
    menu._bind_tip(
        mix_cap,
        "How loud the singer is: 0% = instrumental only, 100% = full vocals.",
    )
    menu._vr_mix_scale = mix_slider
    menu._vr_mix_value_lbl = mix_val
    menu._vr_mix_box = mix_box
    try:
        menu._vr_mix_controller = menu.player.get_vr_mix_controller()
    except Exception:
        menu._vr_mix_controller = None
    mix_init = 0.2
    if menu._vr_mix_controller is not None:
        try:
            mix_init = float(menu._vr_mix_controller.get_vocal_mix())
        except Exception:
            mix_init = 0.2
    mix_int = int(round(max(0.0, min(1.0, mix_init)) * 100.0))
    mix_slider.setValue(mix_int)
    mix_val.setText(f"{mix_int}%")

    def _on_mix_change(value):
        try:
            v = float(value)
            if menu._vr_mix_controller is not None:
                menu._vr_mix_controller.set_vocal_mix(v / 100.0)
            mix_val.setText(f"{int(round(v))}%")
        except Exception as e:
            _report("Voice mix change failed", e)

    mix_slider.valueChanged.connect(_on_mix_change)
    r2.addWidget(mix_box)

    # VR output selector.
    out_box = QWidget()
    out_box.setFixedWidth(_s(126))
    out_lay = QVBoxLayout(out_box)
    out_lay.setContentsMargins(0, 0, 0, 0)
    out_lay.setSpacing(_s(3))
    out_cap = menu._caption("Output")
    menu._bind_tip(
        out_cap,
        "Audio output for vocal-removal playback. 'Default' uses your current output.",
    )
    out_lay.addWidget(out_cap)
    menu._vr_out_combo = ReliableComboBox()
    try:
        vr_devices = menu.player.list_vr_output_devices()
    except Exception:
        vr_devices = []
    out_names = ["Default"] + [n for _i, n in vr_devices]
    menu._vr_out_combo.addItems(out_names)
    initial_out = "Default"
    try:
        cur_idx = menu.player.resolve_vr_output_index()
        for idx, name in vr_devices:
            if idx == cur_idx and (
                getattr(menu.player, "_vr_output_override", None) is not None
                or getattr(menu.player, "_vr_output_device_pref", None)
            ):
                initial_out = name
                break
    except Exception:
        pass
    if initial_out in out_names:
        menu._vr_out_combo.setCurrentText(initial_out)
    menu._vr_out_combo.setFixedHeight(_s(34))
    menu._vr_out_combo.currentTextChanged.connect(menu._on_vr_out_selected)
    out_lay.addWidget(menu._vr_out_combo)
    r2.addWidget(out_box)
    c1.addLayout(r2)
    _ResizeHook(card1, menu._sync_slider_widths)
    apply_shadow(card1, blur=20, y_offset=6, alpha=115)
    return card1
