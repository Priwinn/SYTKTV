"""Lyrics / offset / font card builder for the Next Up window."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ui.qt.effects import apply_shadow
from ui.qt.theme import FG, _s
from ui.qt.widgets.controls import ReliableComboBox
from ui.qt.widgets.flow_layout import FlowLayout


def build_lyrics_card(menu) -> QFrame:
    """Build Card 2 (lyrics / offset / font) and populate menu attributes."""
    card2 = QFrame()
    card2.setObjectName("card")
    c2 = FlowLayout(card2, h_spacing=_s(7), v_spacing=_s(10))
    c2.setContentsMargins(_s(16), _s(10), _s(16), _s(12))

    def _combo_block(title, values, initial, width, tooltip=None):
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(_s(4))
        cap = menu._caption(title)
        if tooltip:
            menu._bind_tip(cap, tooltip)
        lay.addWidget(cap)
        cb = ReliableComboBox()
        cb.addItems(list(values))
        if initial in list(values):
            cb.setCurrentText(initial)
        cb.setFixedSize(_s(width), _s(34))
        lay.addWidget(cb)
        return box, cb

    try:
        lyr_init = str(menu.player.get_lyrics_source()).capitalize()
    except Exception:
        lyr_init = "Auto"
    if lyr_init not in ("Auto", "LRC", "CC", "ASR"):
        lyr_init = "Auto"
    box, menu._lyr_combo = _combo_block(
        "Lyrics", ["Auto", "LRC", "CC", "ASR"], lyr_init, 126,
        "Auto picks best. LRC = timed lyrics, CC = video captions, ASR = audio transcript.",
    )
    menu._lyr_combo.currentTextChanged.connect(menu._on_lyr_selected)
    c2.addWidget(box)

    try:
        lines_init = str(int(menu.player.get_display_lines()))
    except Exception:
        lines_init = "1"
    if lines_init not in ("1", "2", "3"):
        lines_init = "1"
    box, menu._lines_combo = _combo_block(
        "Lines", ["1", "2", "3"], lines_init, 100,
        "Lyric lines shown on screen at once.",
    )
    menu._lines_combo.currentTextChanged.connect(menu._on_lines_selected)
    c2.addWidget(box)

    try:
        rom_init = str(menu.player.get_romanization_mode()).capitalize()
    except Exception:
        rom_init = "Above"
    if rom_init not in ("Off", "Above", "Only"):
        rom_init = "Above"
    box, menu._rom_combo = _combo_block(
        "Romaji", ["Off", "Above", "Only"], rom_init, 104,
        "Off hides pronunciation; Above puts it over lyrics; Only shows just the pronunciation.",
    )
    menu._rom_combo.currentTextChanged.connect(menu._on_rom_selected)
    c2.addWidget(box)

    # Offset stepper.
    try:
        off_init = float(menu.player.current_offset())
    except Exception:
        off_init = 0.0
    off_box = QWidget()
    off_lay = QVBoxLayout(off_box)
    off_lay.setContentsMargins(0, 0, 0, 0)
    off_lay.setSpacing(_s(4))
    off_cap = menu._caption("Offset")
    menu._bind_tip(off_cap, "Sync lyrics in 0.5-second steps. Hold - or + to repeat.")
    off_lay.addWidget(off_cap)
    off_row = QHBoxLayout()
    off_row.setContentsMargins(0, 0, 0, 0)
    off_row.setSpacing(_s(4))
    off_minus = menu._make_hold_button("-", lambda: menu._offset_step(-0.5))
    off_plus = menu._make_hold_button("+", lambda: menu._offset_step(0.5))
    menu._bind_tip(off_minus, "Lyrics 0.5 seconds earlier (hold to repeat).")
    menu._bind_tip(off_plus, "Lyrics 0.5 seconds later (hold to repeat).")
    menu._offset_lbl = QLabel(f"{off_init:+.1f}s")
    menu._offset_lbl.setAlignment(Qt.AlignCenter)
    menu._offset_lbl.setFixedSize(_s(66), _s(34))
    menu._offset_lbl.setStyleSheet(
        f"color: {FG}; font-size: {_s(14)}px; font-weight: 700;"
    )
    off_row.addWidget(off_minus)
    off_row.addWidget(menu._offset_lbl)
    off_row.addWidget(off_plus)
    off_lay.addLayout(off_row)
    c2.addWidget(off_box)

    # Font scale stepper.
    try:
        font_init = float(menu.player.get_subtitle_scale())
    except Exception:
        font_init = 1.0
    font_box = QWidget()
    font_lay = QVBoxLayout(font_box)
    font_lay.setContentsMargins(0, 0, 0, 0)
    font_lay.setSpacing(_s(4))
    font_cap = menu._caption("Font")
    menu._bind_tip(font_cap, "Change lyric text size. Hold - or + to repeat.")
    font_lay.addWidget(font_cap)
    font_row = QHBoxLayout()
    font_row.setContentsMargins(0, 0, 0, 0)
    font_row.setSpacing(_s(4))
    fs_minus = menu._make_hold_button("-", lambda: menu._font_step(-0.1))
    fs_plus = menu._make_hold_button("+", lambda: menu._font_step(0.1))
    menu._bind_tip(fs_minus, "Lyric text 10% smaller (hold to repeat).")
    menu._bind_tip(fs_plus, "Lyric text 10% bigger (hold to repeat).")
    menu._font_lbl = QLabel(f"{int(round(font_init * 100))}%")
    menu._font_lbl.setAlignment(Qt.AlignCenter)
    menu._font_lbl.setFixedSize(_s(66), _s(34))
    menu._font_lbl.setStyleSheet(
        f"color: {FG}; font-size: {_s(14)}px; font-weight: 700;"
    )
    font_row.addWidget(fs_minus)
    font_row.addWidget(menu._font_lbl)
    font_row.addWidget(fs_plus)
    font_lay.addLayout(font_row)
    c2.addWidget(font_box)
    apply_shadow(card2, blur=20, y_offset=6, alpha=115)
    return card2
