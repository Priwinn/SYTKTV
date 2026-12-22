"""Action handlers and widget-factory bindings for the Next Up Menu."""

from __future__ import annotations

import os
import threading
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QGridLayout, QLabel, QLineEdit, QPushButton

from backend.services.cohere_config import (
    COHERE_MODEL_OPTIONS,
    cohere_model_label,
    normalize_cohere_model,
)
from backend.services.separator_config import (
    normalize_separator_preset,
    separator_preset_label,
)
from ui.qt.panels.qr import toggle_qr_display
from ui.qt.theme import _report, _s
from ui.qt.widgets.controls import (
    bind_text_apply,
    bind_tip,
    make_button,
    make_caption,
    make_field,
    make_hold_button,
    make_slider_block,
)


class MenuControllerMixin:
    """Control handlers mixed into ``Menu`` (preserves public Menu methods)."""

    # ---- widget factory helpers ----
    def _caption(self, text: str) -> QLabel:
        return make_caption(text)

    def _make_button(self, text: str, obj: str = "", width: int = 126,
                     height: int = 44, radius: Optional[int] = None,
                     size: Optional[int] = None) -> QPushButton:
        return make_button(text, obj, width, height, radius, size)

    def _bind_tip(self, widget, tip: str):
        return bind_tip(widget, tip)

    def _make_slider_block(self, title: str, color_obj: str, width: int = 286):
        return make_slider_block(self, title, color_obj, width)

    def _make_field(self, grid: QGridLayout, row: int, col: int, caption: str,
                    kind: str, value: str = "", values: Optional[list[str]] = None,
                    password: bool = False):
        return make_field(self, grid, row, col, caption, kind, value, values, password)

    def _make_hold_button(self, text: str, callback, size: int = 34) -> QPushButton:
        return make_hold_button(self, text, callback, size)

    def _bind_text_apply(self, entry: QLineEdit, getter, setter, ok_msg: str, label: str):
        bind_text_apply(entry, getter, setter, ok_msg, label)

    # ---- controls ----
    def _shuffle_queue(self):
        try:
            self.player.shuffle_queue_within_tiers()
            print("Queue shuffled within tiers (NextUp window)")
            self.player.update_menu_file()
        except Exception as e:
            _report("Shuffle queue failed", e)

    def _next_track(self):
        try:
            self.player._play_next_from_queue()
            self.player.update_menu_file()
        except Exception as e:
            _report("Play next track failed", e)

    def _reset_counts(self):
        try:
            cleared = self.player.reset_play_counts()
            print(f"Play counts reset from NextUp window ({cleared} entries cleared)")
        except Exception as e:
            _report("Play count reset failed", e)

    def _toggle_adder(self):
        try:
            self.player.toggle_show_adder_menu()
            self.player.update_menu_file()
        except Exception as e:
            _report("Toggle adder failed", e)

    def _vr_on(self):
        try:
            self.player.activate_vr()
        except Exception as e:
            _report("VR ON failed", e)

    def _vroff(self):
        try:
            self.player.deactivate_vr()
        except Exception as e:
            _report("VR OFF failed", e)

    def _toggle_advanced(self):
        try:
            self._advanced_expanded = not self._advanced_expanded
            self._adv_body.setVisible(self._advanced_expanded)
            self._adv_header.setText("▾  Advanced" if self._advanced_expanded else "▸  Advanced")
            adv_card = getattr(self, "_adv_card", None)
            if adv_card is not None:
                try:
                    adv_card.setProperty("collapsed", not self._advanced_expanded)
                    adv_card.style().unpolish(adv_card)
                    adv_card.style().polish(adv_card)
                    adv_card.update()
                except Exception:
                    pass
            if self._advanced_expanded and self.window is not None:
                # Grow an unmaximized window if Advanced would squeeze the queue.
                try:
                    if not self.window.isMaximized():
                        hint = self.window.sizeHint()
                        primary = QGuiApplication.primaryScreen()
                        max_h = (
                            primary.availableGeometry().height() - _s(40)
                            if primary else _s(1000)
                        )
                        target_h = min(max_h, max(self.window.height(), hint.height()))
                        if target_h > self.window.height():
                            self.window.resize(self.window.width(), target_h)
                except Exception:
                    pass
        except Exception as e:
            _report("Toggle Advanced failed", e)

    def _on_pre_quality(self, text: str):
        try:
            h = int(str(text).lower().replace("p", ""))
            self.player.set_preprocess_height(h)
            print(f"Advanced quality: {h}p")
        except Exception as e:
            _report("Advanced quality failed", e)

    def _apply_cache_mb(self):
        try:
            mb = int(float(self._cache_entry.text()))
            self.player.set_preprocess_cache_mb(mb)
            val = str(int(self.player.get_preprocess_cache_mb()))
            if self._cache_entry.text() != val:
                self._cache_entry.setText(val)
            print(f"Advanced cache limit: {val}MB")
        except Exception as e:
            _report("Advanced cache limit failed", e)

    def _on_sep_mode(self, text: str):
        try:
            parallel = str(text).strip().lower() == "parallel"
            self.player.set_preprocess_sep_parallel(parallel)
            print(f"Advanced separator mode: {text}")
        except Exception as e:
            _report("Advanced separator mode failed", e)

    def _apply_sep_batch(self):
        try:
            batch = int(float(self._batch_entry.text()))
            self.player.set_preprocess_sep_batch(batch)
            val = str(int(self.player.get_preprocess_sep_batch()))
            if self._batch_entry.text() != val:
                self._batch_entry.setText(val)
            print(f"Advanced separator batch: {val}")
        except Exception as e:
            _report("Advanced separator batch failed", e)

    def _on_sp_cap(self, text: str):
        try:
            enabled = str(text).strip().lower() == "on"
            self.player.set_spotify_capture_enabled(enabled)
            print(f"Spotify cable capture: {text}")
        except Exception as e:
            _report("Spotify capture toggle failed", e)

    def _on_preprocess(self, text: str):
        try:
            enabled = str(text).strip().lower() == "on"
            self.player.set_preprocess_enabled(enabled)
            combo = getattr(self, "_sp_cap_combo", None)
            if combo is not None:
                try:
                    combo.setEnabled(enabled)
                    combo.blockSignals(True)
                    try:
                        sp_on = bool(self.player.get_spotify_capture_enabled())
                    except Exception:
                        sp_on = False
                    combo.setCurrentText("On" if sp_on else "Off")
                finally:
                    combo.blockSignals(False)
            print(f"Preprocessing: {text}")
        except Exception as e:
            _report("Preprocess toggle failed", e)

    def _on_remote_role(self, text: str):
        try:
            role = str(text).strip().lower()
            actual = self.player.set_remote_cache_role(role)
            labels = {"off": "Off", "server": "Server", "client": "Client"}
            url_entry = getattr(self, "_remote_url_entry", None)
            if url_entry is not None:
                url_entry.setEnabled(actual == "client")
            token_entry = getattr(self, "_remote_token_entry", None)
            if token_entry is not None:
                token_entry.setEnabled(actual in ("server", "client"))
            pre_combo = getattr(self, "_pre_enabled_combo", None)
            if pre_combo is not None:
                pre_combo.blockSignals(True)
                try:
                    pre_on = bool(self.player.get_preprocess_enabled())
                    pre_combo.setCurrentText("On" if pre_on else "Off")
                finally:
                    pre_combo.blockSignals(False)
            sp_combo = getattr(self, "_sp_cap_combo", None)
            if sp_combo is not None:
                sp_enabled = bool(self.player.get_preprocess_enabled())
                sp_combo.setEnabled(sp_enabled)
                sp_combo.blockSignals(True)
                try:
                    sp_on = bool(self.player.get_spotify_capture_enabled())
                    sp_combo.setCurrentText("On" if sp_on else "Off")
                finally:
                    sp_combo.blockSignals(False)
            print(f"Remote cache role: {labels.get(actual, 'Off')}")
        except Exception as e:
            _report("Remote cache role change failed", e)

    def _on_llm_fix(self, text: str):
        try:
            enabled = str(text).strip().lower() == "on"
            self.player.set_preprocess_llm_asr_correct(enabled)
            print(f"Advanced LLM ASR correction: {text}")
        except Exception as e:
            _report("Advanced LLM ASR correction failed", e)

    def _on_cohere_model(self, label: str):
        try:
            mid = dict(COHERE_MODEL_OPTIONS).get(
                str(label).strip(), normalize_cohere_model(label)
            )
            res = self.player.set_cohere_model(mid)
            if res is not None:
                mid = normalize_cohere_model(res)
            print(f"Advanced ASR model: {cohere_model_label(mid)}")
        except Exception as e:
            _report("Advanced ASR model failed", e)

    def _on_separator_preset(self, label: str):
        try:
            key = normalize_separator_preset(label)
            res = self.player.set_separator_preset(key)
            if res is not None:
                key = normalize_separator_preset(res)
            print(f"Advanced separator preset: {separator_preset_label(key)}")
        except Exception as e:
            _report("Advanced separator preset failed", e)

    def _on_vr_out_selected(self, name: str):
        try:
            if name == "Default":
                self.player.set_vr_output_selection("Default")
                print("VR output: system default (captured at VR ON)")
            else:
                res = self.player.set_vr_output_selection(name)
                print(f"VR output: {res}")
        except Exception as e:
            _report("VR output select failed", e)

    def _on_lyr_selected(self, text: str):
        try:
            self.player.set_lyrics_source(str(text).lower())
            print(f"Lyrics source: {text}")
        except Exception as e:
            _report("Lyrics source failed", e)

    def _on_lines_selected(self, text: str):
        try:
            self.player.set_display_lines(int(text))
            print(f"Display lines: {text}")
        except Exception as e:
            _report("Display lines failed", e)

    def _on_rom_selected(self, text: str):
        try:
            self.player.set_romanization_mode(str(text).lower())
            print(f"Romanization: {text}")
        except Exception as e:
            _report("Romanization mode failed", e)

    def _offset_step(self, delta: float):
        try:
            v = self.player.adjust_offset(delta)
            if self._offset_lbl is not None:
                self._offset_lbl.setText(f"{v:+.1f}s")
        except Exception as e:
            _report("Offset failed", e)

    def _font_step(self, delta: float):
        try:
            v = self.player.adjust_subtitle_scale(delta)
            if self._font_lbl is not None:
                self._font_lbl.setText(f"{int(round(v * 100))}%")
        except Exception as e:
            _report("Font size failed", e)

    def _reset_cache(self):
        def _do():
            try:
                removed, failed = self.player.reset_preprocess_cache()
                print(f"Advanced cache reset: {removed} entries removed, {failed} failed", flush=True)
            except Exception as e:
                _report("Reset cache failed", e)

        threading.Thread(target=_do, daemon=True).start()

    def _toggle_qr_display(self):
        toggle_qr_display(self)

    def _delete_track_cache(self, track):
        try:
            if track is None:
                return
            key = (
                getattr(track, "platform", ""),
                getattr(track, "url", "") or getattr(track, "title", ""),
            )
            if key in self._cache_delete_busy:
                return
            self._cache_delete_busy.add(key)
            title = getattr(track, "title", "") or ""

            def _do():
                try:
                    r, f = self.player.delete_track_cache(track)
                    print(f"Deleted cache for '{title}': {r} removed, {f} failed", flush=True)
                except Exception as e:
                    _report("Delete track cache failed", e)
                finally:
                    self._cache_delete_busy.discard(key)
                    try:
                        self.player.update_menu_file()
                    except Exception:
                        pass

            threading.Thread(target=_do, daemon=True).start()
        except Exception as e:
            _report("Delete track cache failed", e)

    def _quit_app(self):
        try:
            try:
                self.player.save_ui_config()
            except Exception:
                pass
            self.player.stop_current(wait_after=False)
            try:
                self.player.shutdown()
            except Exception:
                pass
            self.player.stop_auto_refresh()
            self.player.stop_menu_window()
            os._exit(0)
        except Exception as e:
            _report("Quit app failed", e)
            try:
                self.stop()
            except Exception:
                pass

    def _on_close(self):
        if not self._stopping:
            self.stop()
