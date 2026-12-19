"""QR card container and display toggle logic for the Next Up window."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ui.qt.theme import _pil_to_pixmap, _report, _s
from ui.window_utils import _make_brand_icon, _make_qr_images


def build_qr_container(menu) -> QWidget:
    """Build the hidden centered QR card row container."""
    menu._qr_widget = QWidget()
    menu._qr_layout = QHBoxLayout(menu._qr_widget)
    menu._qr_layout.setContentsMargins(0, 0, 0, 0)
    # Separate the two QR cards by one displayed QR-image width.
    menu._qr_layout.setSpacing(max(1, int(round(_s(264) / 2.0))))
    menu._qr_widget.setVisible(False)
    return menu._qr_widget


def toggle_qr_display(menu):
    """Show/hide the QR cards, rebuilding them when playlist URLs change."""
    try:
        if menu._qr_widget is None:
            return
        if menu._qr_visible:
            menu._qr_widget.setVisible(False)
            menu._qr_visible = False
            return
        youtube_url = getattr(menu.player, "_youtube_url", "")
        spotify_url = getattr(menu.player, "_spotify_url", "")
        if not spotify_url and not youtube_url:
            return
        urls_key = (spotify_url, youtube_url)
        if menu._qr_urls_key != urls_key:
            lay = menu._qr_layout
            while lay.count():
                item = lay.takeAt(0)
                w = item.widget()
                if w is not None:
                    w.deleteLater()
            menu._qr_images_refs = []
            lay.addStretch(1)
            qr_items = [
                (n, u) for n, u in (
                    ("Spotify", spotify_url),
                    ("YouTube", youtube_url),
                ) if u
            ]
            # Render at 2x for crisp high-DPI display (132 logical px, scaled).
            qr_target_px = _s(264)
            qr_images = _make_qr_images(qr_items, target_px=qr_target_px)
            if qr_images:
                # Gap between the two QR cards equals one displayed QR width.
                actual_px = max(1, int(round(qr_images[0][1].size[0] / 2.0)))
                lay.setSpacing(actual_px)
            for name, pil_img in qr_images:
                card = QFrame()
                card.setObjectName("qrCard")
                cl = QVBoxLayout(card)
                cl.setContentsMargins(_s(11), _s(10), _s(11), _s(10))
                cl.setSpacing(_s(6))
                img_lbl = QLabel()
                pm = _pil_to_pixmap(pil_img, 2.0)
                img_lbl.setPixmap(pm)
                img_lbl.setAlignment(Qt.AlignCenter)
                menu._qr_images_refs.append(pm)
                cl.addWidget(img_lbl)
                brow = QHBoxLayout()
                brow.setContentsMargins(0, 0, 0, 0)
                brow.setSpacing(_s(6))
                brow.addStretch(1)
                icon_lbl = QLabel()
                ipm = _pil_to_pixmap(_make_brand_icon(name, _s(36)), 2.0)
                icon_lbl.setPixmap(ipm)
                menu._qr_images_refs.append(ipm)
                brow.addWidget(icon_lbl)
                is_yt = name.lower().startswith("you")
                brand = QLabel(name)
                brand.setStyleSheet(
                    f"color: {'#ff453a' if is_yt else '#1ed760'};"
                    f"font-size: {_s(14)}px; font-weight: 700;"
                )
                brow.addWidget(brand)
                brow.addStretch(1)
                cl.addLayout(brow)
                lay.addWidget(card, 0, Qt.AlignVCenter)
            lay.addStretch(1)
            menu._qr_urls_key = urls_key
        menu._qr_widget.setVisible(True)
        menu._qr_visible = True
    except Exception as e:
        _report("Toggle QR display failed", e)
