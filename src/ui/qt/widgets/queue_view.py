"""Custom-painted queue table with drag reorder, double-click and cache delete."""

from __future__ import annotations

import time
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractScrollArea, QFrame

from ui.qt.snapshot import _queue_col_layout
from ui.qt.theme import _CAT_PALETTE, DIM, FG, TREE_BG, _report, _s


class QueueView(QAbstractScrollArea):
    """Custom-painted queue table with drag reorder, double-click next,
    per-row cache delete and progress overlays."""

    ROW_GAP = 1.0

    def __init__(self, menu):
        super().__init__()
        self.menu = menu
        self.player = menu.player
        self.ROW_H = _s(34)
        self.HEADER_H = _s(32)
        self.rows: list[dict] = []
        self.show_adder = False
        self.selected: Optional[int] = None
        self._hover_row: Optional[int] = None
        self._hover_del: Optional[int] = None
        self._dragging = False
        self._drag_from: Optional[int] = None
        self._drag_to: Optional[int] = None
        self._suppress_double_until = 0.0
        self._progress: dict[int, tuple[str, Optional[float], str]] = {}
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumHeight(_s(150))
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.verticalScrollBar().valueChanged.connect(lambda _v: self.viewport().update())
        self._row_font = QFont("Segoe UI")
        self._row_font.setPixelSize(_s(14))
        self._row_font_bold = QFont(self._row_font)
        self._row_font_bold.setWeight(QFont.Bold)
        self._small_font = QFont("Segoe UI")
        self._small_font.setPixelSize(_s(11))
        self._small_font.setWeight(QFont.Bold)
        self._head_font = QFont(self._row_font)
        self._head_font.setPixelSize(_s(14))
        self._head_font.setWeight(QFont.Bold)

    # ---- data / progress ----
    def set_rows(self, rows: list[dict], show_adder: bool):
        # While a drag is active the view owns the live row order and the
        # player queue is updated on each crossing; reconcile on release.
        if self._dragging and self._drag_from is not None:
            return
        self.rows = list(rows)
        self.show_adder = bool(show_adder)
        if self.selected is not None and self.selected >= len(self.rows):
            self.selected = None
        if self._hover_row is not None and self._hover_row >= len(self.rows):
            self._hover_row = None
            self._hover_del = None
        if self._drag_from is not None and self._drag_from >= len(self.rows):
            self._dragging = False
            self._drag_from = None
            self._drag_to = None
        self._update_scrollbars()
        self.viewport().update()

    def set_progress(self, mapping: dict):
        if mapping == self._progress:
            return
        self._progress = dict(mapping)
        self.viewport().update()

    def _update_scrollbars(self):
        bar = self.verticalScrollBar()
        vp_h = max(1, self.viewport().height())
        body_h = max(1, vp_h - self.HEADER_H)
        content_h = len(self.rows) * self.ROW_H + 8
        bar.setPageStep(body_h)
        bar.setSingleStep(self.ROW_H)
        bar.setRange(0, max(0, content_h - body_h))
        self.viewport().update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_scrollbars()

    # ---- geometry ----
    def _col_layout(self, row_w: float):
        return _queue_col_layout(row_w, self.show_adder)

    def _row_at(self, y: float) -> Optional[int]:
        if y < self.HEADER_H:
            return None
        rel = y - self.HEADER_H + self.verticalScrollBar().value()
        idx = int(rel // self.ROW_H)
        if 0 <= idx < len(self.rows):
            return idx
        return None

    def _delete_hit(self, x: float) -> bool:
        w = self.viewport().width()
        cx = w - float(_s(10) + _s(14))
        return abs(x - cx) <= float(_s(15))

    def _row_identity(self, idx: int) -> dict:
        """``key=`` for queue commands, so a refresh between drawing the row
        and the click cannot move a different song."""
        key_of = getattr(type(self.player), "_track_key", None)
        if not callable(key_of) or not (0 <= idx < len(self.rows)):
            return {}
        track = self.rows[idx].get("track")
        return {} if track is None else {"key": self.player._track_key(track)}

    def _move_queue_item(self, from_idx: int, to_idx: Optional[int]) -> bool:
        """Move one item in the backing player queue immediately."""
        try:
            move_cmd = getattr(type(self.player), "move_track", None)
            if callable(move_cmd):
                result = self.player.move_track(
                    from_idx, to_idx, **self._row_identity(from_idx)
                )
                return result is not False
            with self.player._playlist_lock:
                if 0 <= from_idx < len(self.player._queue):
                    item = self.player._queue.pop(from_idx)
                    if to_idx is None:
                        self.player._queue.append(item)
                    else:
                        insert_at = min(max(0, int(to_idx)), len(self.player._queue))
                        self.player._queue.insert(insert_at, item)
                    return True
        except Exception as e:
            _report("Queue drag move failed", e)
        return False

    def _live_move_drag(self, to_idx: Optional[int]):
        """Move the dragged row live as the pointer enters a new row."""
        from_idx = self._drag_from
        if from_idx is None or not self.rows:
            return
        if not (0 <= from_idx < len(self.rows)):
            return
        if to_idx is None:
            to_idx = len(self.rows) - 1
        try:
            target = min(max(0, int(to_idx)), len(self.rows) - 1)
        except Exception:
            return
        if target == from_idx:
            self._drag_to = from_idx
            self.selected = from_idx
            self.viewport().update()
            return
        if not self._move_queue_item(from_idx, target):
            return
        row = self.rows.pop(from_idx)
        self.rows.insert(target, row)
        for pos, item in enumerate(self.rows):
            item["idx"] = pos + 1
        if self._progress:
            remapped = {}
            for idx, val in self._progress.items():
                if idx == from_idx:
                    new_idx = target
                elif from_idx < target and from_idx < idx <= target:
                    new_idx = idx - 1
                elif target < from_idx and target <= idx < from_idx:
                    new_idx = idx + 1
                else:
                    new_idx = idx
                remapped[new_idx] = val
            self._progress = remapped
        self._drag_from = target
        self._drag_to = target
        self.selected = target
        self._hover_row = None
        self._hover_del = None
        update_fn = getattr(self.player, "update_menu_file", None)
        if callable(update_fn):
            try:
                update_fn()
            except Exception:
                pass
        self.viewport().update()

    # ---- painting ----
    def paintEvent(self, _event):
        p = QPainter(self.viewport())
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        w = self.viewport().width()
        h = self.viewport().height()
        bg_grad = QLinearGradient(0.0, 0.0, 0.0, float(h))
        bg_grad.setColorAt(0.0, QColor("#1e3248"))
        bg_grad.setColorAt(1.0, QColor("#132235"))
        p.fillRect(0, 0, w, h, QBrush(bg_grad))
        scroll = self.verticalScrollBar().value()
        body_h = max(0, h - self.HEADER_H)
        p.save()
        p.setClipRect(QRectF(0, self.HEADER_H, w, body_h))
        p.translate(0.0, float(self.HEADER_H - scroll))
        if not self.rows:
            p.setFont(self._row_font)
            p.setPen(QColor(DIM))
            p.drawText(QRectF(0, self.HEADER_H, w, max(float(_s(60)), body_h)),
                       Qt.AlignCenter, "Queue is empty")
        else:
            row_w = w - float(_s(12))
            cols = self._col_layout(row_w)
            fmt = p.fontMetrics()
            for i, row in enumerate(self.rows):
                y = i * self.ROW_H
                if y + self.ROW_H < scroll - _s(2):
                    continue
                if y > scroll + body_h + _s(2):
                    break
                rect = QRectF(float(_s(6)), y, row_w, self.ROW_H - self.ROW_GAP)
                even_bg, odd_bg, fg = _CAT_PALETTE.get(
                    row.get("cat", ""), (TREE_BG, TREE_BG, FG)
                )
                bg = odd_bg if (i % 2) else even_bg
                hl_idx = self._drag_to if self._dragging else self.selected
                selected = (hl_idx == i)
                if selected:
                    top_col = QColor("#f472b6")
                    bottom_col = QColor("#be185d")
                    fg = "#ffffff"
                    edge_col = QColor(255, 255, 255, 70)
                else:
                    base = QColor(bg)
                    top_col = base.lighter(118)
                    bottom_col = base.darker(108)
                    edge_col = QColor(255, 255, 255, 24)
                row_grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
                row_grad.setColorAt(0.0, top_col)
                row_grad.setColorAt(1.0, bottom_col)
                p.setPen(QPen(edge_col, 1.0))
                p.setBrush(QBrush(row_grad))
                p.drawRoundedRect(rect, float(_s(4)), float(_s(4)))

                # Progress overlay pinned to the top edge of the row.
                prog = self._progress.get(i)
                if prog is not None:
                    stage, frac, accent = prog
                    clip = QPainterPath()
                    clip.addRoundedRect(rect, float(_s(4)), float(_s(4)))
                    p.save()
                    p.setClipPath(clip, Qt.IntersectClip)
                    bar_h = float(_s(12))
                    p.fillRect(QRectF(rect.left(), rect.top(), rect.width(), bar_h),
                               QColor("#2a1e4a"))
                    if frac is None:
                        bw = rect.width()
                        txt = str(stage)
                    else:
                        fr = max(0.0, min(1.0, float(frac)))
                        bw = max(0.0, rect.width() * fr)
                        txt = f"{stage} {int(round(fr * 100))}%"
                    if bw > 0:
                        bar_grad = QLinearGradient(
                            rect.left(), rect.top(), rect.left() + bw, rect.top()
                        )
                        bar_grad.setColorAt(0.0, QColor(accent))
                        bar_grad.setColorAt(1.0, QColor(accent).lighter(140))
                        p.fillRect(
                            QRectF(rect.left(), rect.top(), bw, bar_h),
                            QBrush(bar_grad),
                        )
                    p.setFont(self._small_font)
                    p.setPen(QColor("#dbe7f7"))
                    p.drawText(QRectF(rect.left() + _s(4), rect.top(),
                                      rect.width() - 2.0 * _s(4), bar_h),
                               Qt.AlignRight | Qt.AlignVCenter, txt)
                    p.restore()

                # Columns.
                x0 = rect.left()
                for col_name, cx, cw in cols:
                    if col_name == "idx":
                        text = str(row.get("idx", i + 1))
                        p.setFont(self._row_font)
                        p.setPen(QColor(fg))
                        p.drawText(QRectF(x0 + cx, rect.top(), cw - float(_s(6)), rect.height()),
                                   Qt.AlignRight | Qt.AlignVCenter, text)
                    else:
                        p.setFont(self._row_font_bold if col_name == "title" else self._row_font)
                        p.setPen(QColor(fg))
                        if col_name == "title":
                            text = str(row.get("title", "") or "")
                        elif col_name == "artist":
                            text = str(row.get("artist", "") or "")
                        else:
                            text = str(row.get("adder", "") or "")
                        text = fmt.elidedText(
                            text, Qt.ElideRight,
                            max(_s(8), int(cw - float(_s(10)))),
                        )
                        p.drawText(QRectF(x0 + cx + _s(4), rect.top(),
                                          cw - 2.0 * _s(4), rect.height()),
                                   Qt.AlignLeft | Qt.AlignVCenter, text)

                # Delete cache control for cached/processed rows.
                if row.get("cached"):
                    cx = w - float(_s(10) + _s(14))
                    cy = rect.center().y()
                    hovered = (self._hover_row == i)
                    active = (self._hover_del == i)
                    if hovered:
                        p.setPen(QPen(QColor("#ffffff" if active else "#fca5a5"),
                                     float(_s(1))))
                        p.setBrush(QColor("#dc2626" if active else "#7f1d1d"))
                        p.drawEllipse(QPointF(cx, cy), float(_s(9)), float(_s(9)))
                    p.setPen(QPen(QColor("#ffffff" if hovered else fg), float(_s(2))))
                    r = float(_s(4.5 if hovered else 4.0))
                    p.drawLine(QPointF(cx - r, cy - r), QPointF(cx + r, cy + r))
                    p.drawLine(QPointF(cx - r, cy + r), QPointF(cx + r, cy - r))
        p.restore()

        # Fixed header with a soft gradient band and hairline separator.
        head_grad = QLinearGradient(0.0, 0.0, 0.0, float(self.HEADER_H))
        head_grad.setColorAt(0.0, QColor("#20354c"))
        head_grad.setColorAt(1.0, QColor("#182a3d"))
        p.fillRect(QRectF(0, 0, w, self.HEADER_H), QBrush(head_grad))
        p.setPen(QPen(QColor("#3b5875"), 1.0))
        p.drawLine(QPointF(float(_s(8)), self.HEADER_H - float(_s(0.5))),
                   QPointF(w - float(_s(8)), self.HEADER_H - float(_s(0.5))))
        p.setFont(self._head_font)
        p.setPen(QColor("#67e8f9"))
        row_w = w - float(_s(12))
        cols = self._col_layout(row_w)
        x0 = float(_s(6))
        for col_name, cx, cw in cols:
            if col_name == "idx":
                text = "#"
                align = Qt.AlignRight | Qt.AlignVCenter
                pad = float(_s(6))
            else:
                text = {"title": "Title", "artist": "Artist", "adder": "Adder"}.get(col_name, col_name)
                align = Qt.AlignLeft | Qt.AlignVCenter
                pad = float(_s(4))
            if col_name != "idx":
                p.drawText(QRectF(x0 + cx + pad, 0, cw - pad - float(_s(4)),
                                  self.HEADER_H), align, text)
            else:
                p.drawText(QRectF(x0 + cx, 0, cw - pad, self.HEADER_H), align, text)

    # ---- mouse interaction ----
    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            super().mousePressEvent(event)
            return
        pos = event.position()
        idx = self._row_at(pos.y())
        if idx is None:
            event.accept()
            return
        row = self.rows[idx]
        if row.get("cached") and self._delete_hit(pos.x()):
            self._dragging = False
            self._drag_from = None
            self._drag_to = None
            self._suppress_double_until = time.time() + 0.5
            self._hover_row = None
            self._hover_del = None
            self.viewport().setCursor(Qt.ArrowCursor)
            self.menu._delete_track_cache(row.get("track"))
            self.viewport().update()
            event.accept()
            return
        self._dragging = True
        self._drag_from = idx
        self._drag_to = idx
        self.selected = idx
        self.viewport().update()
        event.accept()

    def mouseMoveEvent(self, event):
        pos = event.position()
        if self._dragging and (event.buttons() & Qt.LeftButton) and self._drag_from is not None:
            idx = self._row_at(pos.y())
            if idx is None and self.rows and pos.y() >= self.HEADER_H:
                # Pointer below the last row: live-move to the end.
                rel = pos.y() - self.HEADER_H + self.verticalScrollBar().value()
                if rel >= len(self.rows) * self.ROW_H:
                    idx = len(self.rows) - 1
            if idx is not None and idx != self._drag_from:
                self._live_move_drag(idx)
            elif idx is not None:
                self._drag_to = idx
                self.selected = idx
                self.viewport().update()
            event.accept()
            return
        idx = self._row_at(pos.y())
        hov_row = None
        hov_del = None
        if idx is not None:
            if self.rows[idx].get("cached"):
                hov_row = idx
                if self._delete_hit(pos.x()):
                    hov_del = idx
        if hov_row != self._hover_row or hov_del != self._hover_del:
            self._hover_row = hov_row
            self._hover_del = hov_del
            self.viewport().update()
            self.viewport().setCursor(Qt.PointingHandCursor if hov_del is not None else Qt.ArrowCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._dragging:
            from_idx = self._drag_from
            target_y = event.position().y()
            to_idx = self._row_at(target_y)
            if from_idx is not None:
                # Handle releases that moved rows without a preceding move event;
                # already-live-moved rows are at from_idx and become a no-op.
                if to_idx is None and self.rows:
                    self._live_move_drag(len(self.rows) - 1)
                elif to_idx is not None:
                    self._live_move_drag(to_idx)
            self._dragging = False
            self._drag_from = None
            self._drag_to = None
            self.selected = None
            self._hover_row = None
            self._hover_del = None
            if from_idx is not None:
                try:
                    update_fn = getattr(self.player, "update_menu_file", None)
                    if callable(update_fn):
                        update_fn()
                except Exception as e:
                    _report("Tree drag release handler failed", e)
            self.viewport().update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() != Qt.LeftButton:
            super().mouseDoubleClickEvent(event)
            return
        if time.time() < self._suppress_double_until:
            event.accept()
            return
        pos = event.position()
        idx = self._row_at(pos.y())
        if idx is None or (self.rows[idx].get("cached") and self._delete_hit(pos.x())):
            event.accept()
            return
        self._dragging = False
        self._drag_from = None
        self._drag_to = None
        try:
            next_cmd = getattr(type(self.player), "move_track_to_next", None)
            if callable(next_cmd):
                self.player.move_track_to_next(idx, **self._row_identity(idx))
            else:
                with self.player._playlist_lock:
                    if 0 <= idx < len(self.player._queue):
                        track = self.player._queue.pop(idx)
                        self.player._queue.insert(0, track)
                        print(f"Moved '{track.title}' to next position")
            self.player.update_menu_file()
        except Exception as e:
            _report("Tree double-click handler failed", e)
        event.accept()

    def leaveEvent(self, event):
        if self._hover_row is not None or self._hover_del is not None:
            self._hover_row = None
            self._hover_del = None
            self.viewport().setCursor(Qt.ArrowCursor)
            self.viewport().update()
        super().leaveEvent(event)
