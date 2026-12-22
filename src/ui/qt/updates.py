"""Queue apply + periodic refresh/sync logic for the Next Up Menu."""

from __future__ import annotations

from ui.qt.snapshot import (
    build_latest_rows,
    build_queue_rows,
    now_playing_text,
    progress_mapping,
    top_ticker_text,
)
from ui.qt.theme import _report


class MenuUpdatesMixin:
    """Thread-safe update application and timer-driven sync methods."""

    def _apply_queue_update(self, payload):
        try:
            (
                snapshot, displays, cats, show_adder,
                latest_tracks, latest_displays, latest_cats,
            ) = payload
            if not self._running.is_set():
                return
            self._last_snapshot = list(snapshot)
            rows = build_queue_rows(snapshot, displays, cats, show_adder)
            if self._queue_view is not None:
                self._queue_view.set_rows(rows, show_adder)
            latest_rows = build_latest_rows(
                snapshot, latest_tracks, latest_displays, latest_cats, show_adder
            )
            if self._latest_view is not None:
                self._latest_view.set_rows(latest_rows, show_adder)
            top_text = top_ticker_text(snapshot, displays)
            if self._top_ticker is not None:
                self._top_ticker.set_text(top_text)
        except Exception as e:
            _report("Queue update failed", e)

    # ---- periodic updates ----
    def _refresh_loop(self):
        try:
            if not self._running.is_set():
                return
            try:
                with self.player._playlist_lock:
                    q = list(self.player._queue)
            except Exception:
                q = []
            self._sync_vr_mix_slider()
            self._sync_sysvol_slider()
            self.schedule_update(q)
            self._sync_now_playing()
            self._sync_offset_label()
            self._refresh_progress()
        except Exception as e:
            _report("Refresh loop failed", e)

    def _progress_tick(self):
        if not self._running.is_set():
            return
        try:
            self._sync_now_playing()
            self._refresh_progress()
        except Exception:
            pass

    def _sync_now_playing(self):
        try:
            ticker = self._np_ticker
            if ticker is None:
                return
            try:
                info = self.player.current_playing_info()
            except Exception:
                info = None
            txt = now_playing_text(info)
            if self._np_last_text == txt:
                return
            self._np_last_text = txt
            ticker.set_text(txt)
        except Exception:
            pass

    def _sync_offset_label(self):
        try:
            lbl = self._offset_lbl
            if lbl is None:
                return
            v = float(self.player.current_offset())
            txt = f"{v:+.1f}s"
            if lbl.text() != txt:
                lbl.setText(txt)
        except Exception:
            pass

    def _sync_vr_mix_slider(self):
        scale = self._vr_mix_scale
        if scale is None or self._vr_mix_controller is None:
            return
        try:
            if scale.isSliderDown():
                return
            target = int(round(float(self._vr_mix_controller.get_vocal_mix()) * 100.0))
            current = int(scale.value())
            if abs(target - current) > 1:
                scale.blockSignals(True)
                scale.setValue(target)
                scale.blockSignals(False)
                if self._vr_mix_value_lbl is not None:
                    self._vr_mix_value_lbl.setText(f"{target}%")
        except Exception:
            pass

    def _sync_sysvol_slider(self):
        scale = self._sysvol_scale
        if scale is None:
            return
        try:
            if scale.isSliderDown():
                return
            vol = self.player.get_system_volume()
            if vol is None:
                return
            target = int(round(max(0.0, min(1.0, float(vol))) * 100.0))
            if target != int(scale.value()):
                scale.blockSignals(True)
                scale.setValue(target)
                scale.blockSignals(False)
                if self._sysvol_value_lbl is not None:
                    self._sysvol_value_lbl.setText(f"{target}%")
        except Exception:
            pass

    def _refresh_progress(self):
        try:
            snap = self._last_snapshot or []
            try:
                prog = self.player.preprocess_progress()
            except Exception:
                prog = None
            try:
                sp_prog = self.player.spotify_capture_progress()
            except Exception:
                sp_prog = None
            mapping = progress_mapping(snap, prog, sp_prog)
            if self._queue_view is not None:
                self._queue_view.set_progress(mapping)
        except Exception:
            pass
