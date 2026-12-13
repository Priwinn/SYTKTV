"""Tkinter Next Up window for playlist player."""

import ctypes
import sys
import threading
import types
from typing import Optional

import pyautogui

try:
	from backend.services.preprocess import youtube_video_id
except Exception:  # pragma: no cover - preprocess import is stdlib-only
	youtube_video_id = lambda url: None  # noqa: E731


def _make_qr_image(url: str, target_px: int = 360):
    """Render a QR code as a PIL image at ~target_px, integer-scaled.

    No resizing: box_size is chosen so modules*box_size ≈ target_px,
    keeping modules square and edges crisp. (Never use the returned
    image's .width — for qrcode's PilImage it is the module count, not
    pixels; use .size.)
    """
    import qrcode

    border = 2
    qr = qrcode.QRCode(version=1, border=border)
    qr.add_data(url)
    qr.make(fit=True)
    modules = qr.modules_count + 2 * border
    qr.box_size = max(1, round(target_px / modules))
    return qr.make_image(fill_color="black", back_color="white").convert("RGB")


def _secondary_monitor_rect():
    """(left, top, right, bottom) of the first non-primary monitor, or
    None when running single-monitor / non-Windows / enumeration fails."""
    if not sys.platform.startswith("win"):
        return None
    try:
        class _RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long),
            ]

        class _MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", ctypes.c_ulong), ("rcMonitor", _RECT),
                ("rcWork", _RECT), ("dwFlags", ctypes.c_ulong),
            ]

        rects = []
        CB = ctypes.WINFUNCTYPE(
            ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.POINTER(_RECT), ctypes.c_void_p,
        )

        def _cb(hmon, _hdc, _lprc, _data):
            info = _MONITORINFO()
            info.cbSize = ctypes.sizeof(_MONITORINFO)
            if ctypes.windll.user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                r = info.rcMonitor
                rects.append(((r.left, r.top, r.right, r.bottom), bool(info.dwFlags & 1)))
            return 1

        ctypes.windll.user32.EnumDisplayMonitors(None, None, CB(_cb), None)
        for rect, is_primary in rects:
            if not is_primary:
                return rect
    except Exception:
        return None
    return None


def _maximize_on_monitor(root, rect):
    """Place root on rect's monitor and maximize it there (windowed).

    Tk's state("zoomed") alone maximizes on the PRIMARY monitor even
    when geometry pointed at a secondary, so after positioning we move
    the HWND with SetWindowPos and ShowWindow(SW_MAXIMIZE), which
    maximizes on the monitor the window is currently on."""
    left, top, right, bottom = rect
    root.geometry(f"{right - left}x{bottom - top}{left:+d}{top:+d}")
    root.update_idletasks()
    root.deiconify()
    root.update_idletasks()
    try:
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
        ctypes.windll.user32.SetWindowPos(
            hwnd, 0, left, top, right - left, bottom - top, 0x0004  # SWP_NOZORDER
        )
        ctypes.windll.user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
    except Exception:
        try:
            root.state("zoomed")
        except Exception:
            pass
    root.update_idletasks()


class Menu:
	"""A small Tkinter window that displays the upcoming queue and refreshes automatically."""

	def __init__(self, player: "RandomPlayer"):
		self.player = player
		self._thread: Optional[threading.Thread] = None
		self.root = None
		self._running = threading.Event()
		self._top_lbl = None
		self._listbox = None

	def start(self):
		if self._thread and self._thread.is_alive():
			return
		self._running.set()
		self._thread = threading.Thread(target=self._run, daemon=True)
		self._thread.start()

	def stop(self):
		self._running.clear()
		# Window closed (X button): restore app audio routing so the system
		# default isn't stranded on CABLE Input (Quit button path restores
		# via player.stop_menu_window; this covers the WM_DELETE_WINDOW path).
		try:
			restore = getattr(self.player, "_restore_app_routing", None)
			if callable(restore):
				restore()
		except Exception:
			pass
		if self.root:
			self.root.quit()


	def schedule_update(self, queue_snapshot: list):
		"""Schedule an immediate UI update from any thread.

		Displays the first track in a fixed label and fills the queue view
		with the remaining entries.
		"""
		try:
			if not self.root:
				return
			# Skip rebuilds when the queue is unchanged (polled every 1s).
			# Preprocess-ready flags are part of the signature so row
			# colors update when a download finishes.
			try:
				_ready = self.player.preprocess_ready_ids()
			except Exception:
				_ready = set()
			def _row_cat(t):
				if getattr(t, "platform", None) == "spotify":
					return "sp"
				_vid = youtube_video_id(getattr(t, "url", "") or "")
				return "pre" if _vid and _vid in _ready else "raw"
			sig = (
				tuple((t.url or t.title) for t in queue_snapshot),
				tuple(_row_cat(t) for t in queue_snapshot),
				bool(getattr(self.player, "_show_adder_nextup", False)),
			)
			self._last_snapshot = list(queue_snapshot)
			if sig == getattr(self, "_last_queue_sig", None):
				return
			def _update():
				top_lbl = getattr(self, "_top_lbl", None)
				tree = getattr(self, "_tree", None)
				listbox = getattr(self, "_listbox", None)
				# require top area and at least one of tree/listbox
				if top_lbl is None or (tree is None and listbox is None):
					return
				self._last_queue_sig = sig
				# Update top "Next up"
				if not queue_snapshot:
					top_lbl.config(text="Next up: (none)")
					if tree is not None:
						for ch in tree.get_children():
							tree.delete(ch)
					elif listbox is not None:
						listbox.delete(0, "end")
					return

				first = queue_snapshot[0]
				title_short = (first.title[:30]) if first.title else ""
				artist_short = (first.artist[:20]) if first.artist else ""

				# Support both Label and Text widgets for the top area.
				# Build top text; if adder display is enabled, add second line with adder
				top_text = f"Next: {title_short} — {artist_short}"
				if getattr(self.player, "_show_adder_nextup", False):
					ab = getattr(first, "added_by_name", None) or getattr(first, "added_by_id", None)
					if ab:
						try:
							ab_short = ab[:30] if isinstance(ab, str) else str(ab)
						except Exception:
							ab_short = str(ab)
						top_text = top_text + "\nAdded by: " + ab_short

				# If it's a Text widget, replace contents and keep it readonly
				if hasattr(top_lbl, "delete") and hasattr(top_lbl, "insert"):
						top_lbl.config(state="normal")
						top_lbl.delete("1.0", "end")
						top_lbl.insert("1.0", top_text)
						top_lbl.config(state="disabled")
				else:
					top_lbl.config(text=top_text)
					top_lbl.config(text=f"Next: {title_short} — {artist_short}")

				# Update header to reflect current adder toggle
				hdr = getattr(self, "_header_lbl", None)
				if hdr is not None:
					show_adder = getattr(self.player, "_show_adder_nextup", False)
					header_text = f"{'#':>3}. {'Title':30} {'Artist':20} {'Adder' if show_adder else ''}"
					hdr.config(text=header_text)

				# Update tree/listbox contents
				if tree is not None:
					# show/hide adder column based on toggle
					if getattr(self.player, "_show_adder_nextup", False):
						tree["displaycolumns"] = ("idx", "title", "artist", "adder")
					else:
						tree["displaycolumns"] = ("idx", "title", "artist")
					for ch in tree.get_children():
						tree.delete(ch)

					# Adjust column widths when adder column is toggled so the
					# visible columns reflow to sensible sizes.
					show_adder = getattr(self.player, "_show_adder_nextup", False)
					self._reflow_columns(getattr(self, "_tree", None), show_adder)

					# Insert rows into tree; rest already contains formatted lines but we also insert structured values if available
					for i, t in enumerate(queue_snapshot, start=1):
						title_short = (t.title[:30]) if t.title else ""
						artist_short = (t.artist[:20]) if t.artist else ""
						ab = getattr(t, "added_by_name", None) or getattr(t, "added_by_id", None)
						ab_short = ""
						if getattr(self.player, "_show_adder_nextup", False) and ab:
							ab_short = (ab[:18]) if isinstance(ab, str) else str(ab)

						try:
							tree.insert("", "end", iid=str(i), values=(i, title_short, artist_short, ab_short), tags=(f"cat_{_row_cat(t)}",))
						except Exception:
							tree.insert("", "end", values=(i, title_short, artist_short, ab_short), tags=(f"cat_{_row_cat(t)}",))
				else:
					# Listbox fallback: fixed-width lines (only built here)
					listbox.delete(0, "end")
					for idx, t in enumerate(queue_snapshot, start=1):
						t_title = t.title[:30] if t.title else ""
						t_artist = t.artist[:20] if t.artist else ""
						prefix = f"{idx:>3}. "
						if getattr(self.player, "_show_adder_nextup", False):
							ab = getattr(t, "added_by_name", None) or getattr(t, "added_by_id", None)
							ab_short = (ab[:18]) if isinstance(ab, str) else ""
							line = f"{prefix}{t_title:<30} {t_artist:<20} {ab_short:<18}"
						else:
							line = f"{prefix}{t_title:<30} {t_artist:<20}"
						listbox.insert("end", line)
			self.root.after(0, _update)
		except Exception:
			pass

	def _sync_vr_mix_slider(self):
		"""Reflect programmatic mix changes (VR ON restores saved mix,
		VR OFF sets passthrough 1.0) on the embedded Voice Mix slider.
		Called on the Tk thread from the 1s refresh loop."""
		scale = getattr(self, "_vr_mix_scale", None)
		if scale is None or getattr(self, "_vr_mix_dragging", False):
			return
		try:
			target = int(round(self.player.get_demucs_mix_controller().get_vocal_mix() * 100.0))
			current = int(round(float(scale.get())))
			if abs(target - current) > 1:
				scale.set(target)
		except Exception:
			pass

	def _reflow_columns(self, tree, show_adder: bool):
		"""Set Treeview column widths as percentages of available width.

		`show_adder` controls whether the `adder` column is shown and sized.
		"""
		if tree is None:
			return

		total_w = tree.winfo_width() - 20
		if total_w < 50:
			total_w = self.root.winfo_width() if self.root is not None else 1080

		# Reserve a bit for vertical scrollbar and padding
		vsb_reserve = 20
		padding = 24
		avail = max(200, total_w - vsb_reserve - padding)

		if show_adder:
			idx_pct = 0.04
			title_pct = 0.54
			artist_pct = 0.24
			adder_pct = 0.18
		else:
			idx_pct = 0.04
			title_pct = 0.74
			artist_pct = 0.22
			adder_pct = 0.0

		idx_w = max(30, int(avail * idx_pct))
		title_w = max(120, int(avail * title_pct))
		artist_w = max(80, int(avail * artist_pct))

		tree.column("idx", width=idx_w, anchor="e")
		tree.column("title", width=title_w, anchor="w")
		tree.column("artist", width=artist_w, anchor="w")
		if show_adder:
			adder_w = max(60, int(avail * adder_pct))
			tree.column("adder", width=adder_w, anchor="w")
		else:
			tree.column("adder", width=0)

	def _run(self):
		try:
			import tkinter as tk
			import tkinter.font as tkfont
			from tkinter import ttk
		except Exception as e:
			print(f"[Menu] Failed to import tkinter UI dependencies: {e}")
			return

		def _report(context: str, err: Exception):
			print(f"[Menu] {context}: {err}")

		try:
			self.root = tk.Tk()
			self.root.title("Next Up")
			_rect = _secondary_monitor_rect()
			if _rect is not None:
				# Secondary screen available: place there and maximize
				# (windowed, not fullscreen). Signed offsets must use
				# {value:+d} formatting ("1350x2400-1350-246"); writing
				# "+-1350" is unparseable by Tk and it falls back to the
				# primary monitor.
				self.root.withdraw()
				_maximize_on_monitor(self.root, _rect)
			else:
				self.root.geometry("1240x680")

			# Top area: always-visible "Next" label
			top_font = tkfont.Font(size=36, weight="bold")
			bg = self.root.cget("bg")

			top_txt = tk.Text(self.root, name="nextup_top", height=2, wrap="word", font=top_font, bd=0, relief="flat")
			top_txt.config(bg=bg)
			top_txt.config(state="disabled")
			top_txt.pack(fill="x", padx=8, pady=(8, 4))
			self._top_lbl = top_txt

			# Controls
			btn_font = tkfont.Font(size=14, weight="bold")
			btn_frame = tk.Frame(self.root)
			btn_frame.pack(fill="x", padx=8, pady=(4, 4))
			btn_frame2 = tk.Frame(self.root)
			btn_frame2.pack(fill="x", padx=8, pady=(0, 8))
			btn_frame3 = tk.Frame(self.root)
			btn_frame3.pack(fill="x", padx=8, pady=(0, 8))
			btn_frame4 = tk.Frame(self.root)
			btn_frame4.pack(fill="x", padx=8, pady=(0, 8))

			frame = tk.Frame(self.root)
			frame.pack(fill="both", expand=True, padx=8, pady=(0, 8))

			list_font = tkfont.Font(family="Consolas", size=20)

			def _shuffle_queue():
				try:
					self.player.shuffle_queue_within_tiers()
					print("Queue shuffled within tiers (NextUp window)")
					self.player.update_menu_file()
				except Exception as e:
					_report("Shuffle queue failed", e)

			def _next_track():
				try:
					self.player._play_next_from_queue()
					self.player.update_menu_file()
				except Exception as e:
					_report("Play next track failed", e)

			def _pause_playback():
				try:
					res = self.player.pause_playback()
					print(f"Playback pause/unpause attempted: {res}")
				except Exception as e:
					_report("Pause playback failed", e)

			def _reset_counts():
				try:
					cleared = self.player.reset_play_counts()
					print(f"Play counts reset from NextUp window ({cleared} entries cleared)")
				except Exception as e:
					_report("Play count reset failed", e)

			def _refresh_tab():
				try:
					bx = b_refresh.winfo_rootx()
					by = b_refresh.winfo_rooty()
					bw = b_refresh.winfo_width()
					bh = b_refresh.winfo_height()
					btn_center = (bx + bw // 2, by + bh // 2)
					res = self.player.refresh_current_tab()
					print(f"Refresh attempted: {res}")
					pyautogui.FAILSAFE = False
					pyautogui.moveTo(btn_center[0], btn_center[1])
				except Exception as e:
					_report("Refresh tab failed", e)

			def _toggle_adder():
				try:
					self.player.toggle_show_adder_menu()
					self.player.update_menu_file()
				except Exception as e:
					_report("Toggle adder failed", e)

			def _toggle_qr_display():
				try:
					if getattr(self, "_qr_frame", None) and getattr(self, "_qr_visible", False):
						self._qr_frame.pack_forget()
						self._qr_visible = False
						return

					youtube_url = getattr(self.player, "_youtube_url", "")
					spotify_url = getattr(self.player, "_spotify_url", "")
					if not spotify_url and not youtube_url:
						return

					# Build QR images in memory, cached by URL: rebuilt only
					# when a playlist URL changes, never read from stale PNGs.
					urls_key = (spotify_url, youtube_url)
					if getattr(self, "_qr_urls_key", None) != urls_key:
						from PIL import ImageTk

						if not getattr(self, "_qr_frame", None):
							self._qr_frame = tk.Frame(self.root)
						else:
							for ch in self._qr_frame.winfo_children():
								ch.destroy()

						self._qr_images_refs = []
						for name, url in (("spotify_playlist", spotify_url), ("youtube_playlist", youtube_url)):
							if not url:
								continue
							photo = ImageTk.PhotoImage(_make_qr_image(url))
							sub = tk.Frame(self._qr_frame)
							sub.pack(side="left", padx=6, pady=4)
							tk.Label(sub, image=photo, bd=0).pack(side="top")
							tk.Label(sub, text=name, anchor="center").pack(side="top", pady=(4, 0))
							self._qr_images_refs.append(photo)
						self._qr_urls_key = urls_key

					self._qr_frame.pack(fill="x", padx=8, pady=(4, 4), before=frame)
					self._qr_visible = True
				except Exception as e:
					_report("Toggle QR display failed", e)

			def _quit_app():
				try:
					self.player.stop_current(wait_after=False)
					try:
						self.player.shutdown()  # mpv player + preprocess/POT server
					except Exception:
						pass
					self.player.stop_auto_refresh()
					self.player.stop_menu_window()
					import os as _os
					_os._exit(0)
				except Exception as e:
					_report("Quit app failed", e)
					self.root.quit()

			def _vr_on():
				try:
					self.player.activate_demucs_vr()
				except Exception as e:
					_report("VR ON failed", e)

			def _vroff():
				try:
					self.player.deactivate_demucs_vr()
				except Exception as e:
					_report("VR OFF failed", e)

			b_shuffle = tk.Button(btn_frame, text="Shuffle", command=_shuffle_queue, font=btn_font, padx=16, pady=8)
			b_next = tk.Button(btn_frame, text="Next", command=_next_track, font=btn_font, padx=16, pady=8)
			b_pause = tk.Button(btn_frame, text="Pause", command=_pause_playback, font=btn_font, padx=12, pady=6)
			b_refresh = tk.Button(btn_frame, text="Reset Tab", command=_refresh_tab, font=btn_font, padx=12, pady=6)
			b_reset = tk.Button(btn_frame2, text="Reset Counts", command=_reset_counts, font=btn_font, padx=16, pady=8)
			b_vron = tk.Button(btn_frame2, text="VR ON", command=_vr_on, font=btn_font, padx=16, pady=8)
			b_vroff = tk.Button(btn_frame2, text="VR OFF", command=_vroff, font=btn_font, padx=16, pady=8)
			b_adder = tk.Button(btn_frame, text="Adder", command=_toggle_adder, font=btn_font, padx=12, pady=6)
			b_qr = tk.Button(btn_frame, text="QR", command=_toggle_qr_display, font=btn_font, padx=10, pady=4)
			b_quit = tk.Button(btn_frame, text="Quit", command=_quit_app, font=btn_font, padx=12, pady=6)

			# VR playback (monitor) output selector
			try:
				_vr_devices = self.player.list_vr_output_devices()
			except Exception:
				_vr_devices = []
			_vr_out_initial = "System default"
			try:
				_cur_idx = self.player.resolve_vr_output_index()
				for _idx, _name in _vr_devices:
					if _idx == _cur_idx and (getattr(self.player, "_vr_output_override", None) is not None or getattr(self.player, "_vr_output_device_pref", None)):
						_vr_out_initial = _name
						break
			except Exception:
				pass
			vr_out_var = tk.StringVar(value=_vr_out_initial)

			def _on_vr_out_selected(event=None):
				try:
					name = vr_out_var.get()
					if name == "System default":
						self.player.set_vr_output_override(None)
						print("VR output: system default (captured at VR ON)")
					else:
						res = self.player.set_vr_output_by_name(name)
						print(f"VR output: {res}")
				except Exception as e:
					_report("VR output select failed", e)

			vr_out_combo = ttk.Combobox(btn_frame3, textvariable=vr_out_var, values=["System default"] + [_n for _i, _n in _vr_devices], state="readonly", width=26)
			vr_out_combo.bind("<<ComboboxSelected>>", _on_vr_out_selected)

			b_shuffle.pack(side="left", padx=8, pady=4)
			b_next.pack(side="left", padx=8, pady=4)
			b_pause.pack(side="left", padx=8, pady=4)
			b_refresh.pack(side="left", padx=8, pady=4)
			b_reset.pack(in_=btn_frame2, side="left", padx=8, pady=4)
			b_vron.pack(in_=btn_frame2, side="left", padx=8, pady=4)
			b_vroff.pack(in_=btn_frame2, side="left", padx=8, pady=4)

			# Embedded Voice Mix slider (same shared StemMixController the
			# standalone MixSliderUI popup drives; 0 = instrumental only,
			# 100 = instrumental + full vocals).
			self._vr_mix_dragging = False
			vr_mix_lbl = tk.Label(btn_frame2, text="Voice Mix", font=btn_font)
			vr_mix_lbl.pack(in_=btn_frame2, side="left", padx=(12, 2), pady=4)
			self._vr_mix_value_lbl = tk.Label(btn_frame2, text="", font=btn_font, width=4, anchor="w")
			try:
				_mix_controller = self.player.get_demucs_mix_controller()

				def _on_vr_mix_change(value):
					try:
						v = float(value)
						_mix_controller.set_vocal_mix(v / 100.0)
						self._vr_mix_value_lbl.config(text=f"{int(round(v))}%")
					except Exception as e:
						_report("Voice mix change failed", e)

				self._vr_mix_scale = tk.Scale(
					btn_frame2, from_=0, to=100, orient=tk.HORIZONTAL,
					length=200, showvalue=False, command=_on_vr_mix_change,
				)
				self._vr_mix_scale.set(int(round(_mix_controller.get_vocal_mix() * 100.0)))
				self._vr_mix_scale.bind("<ButtonPress-1>", lambda e: setattr(self, "_vr_mix_dragging", True))
				self._vr_mix_scale.bind("<ButtonRelease-1>", lambda e: setattr(self, "_vr_mix_dragging", False))
				self._vr_mix_scale.pack(in_=btn_frame2, side="left", padx=2, pady=4)
				self._vr_mix_value_lbl.pack(in_=btn_frame2, side="left", padx=2, pady=4)
				self._vr_mix_value_lbl.config(text=f"{int(round(_mix_controller.get_vocal_mix() * 100.0))}%")
			except Exception as e:
				_report("Embedded voice mix slider failed", e)
				self._vr_mix_scale = None

			vr_out_combo.pack(in_=btn_frame3, side="left", padx=8, pady=4)

			# Preprocess quality selector + cache-size limit + row legend.
			small_font = tkfont.Font(size=11, weight="bold")
			try:
				_pre_height = int(self.player.get_preprocess_height())
			except Exception:
				_pre_height = 720
			_pre_q_var = tk.StringVar(value=f"{_pre_height}p")

			def _on_pre_quality(event=None):
				try:
					h = int(str(_pre_q_var.get()).lower().replace("p", ""))
					self.player.set_preprocess_height(h)
					print(f"Preprocess quality: {h}p")
				except Exception as e:
					_report("Preprocess quality failed", e)

			tk.Label(btn_frame3, text="Quality", font=small_font).pack(in_=btn_frame3, side="left", padx=(10, 2), pady=4)
			_pre_q_combo = ttk.Combobox(btn_frame3, textvariable=_pre_q_var, values=["360p", "480p", "720p", "1080p"], state="readonly", width=7, font=small_font)
			_pre_q_combo.bind("<<ComboboxSelected>>", _on_pre_quality)
			_pre_q_combo.pack(in_=btn_frame3, side="left", padx=2, pady=4)

			try:
				_cache_mb_init = int(self.player.get_preprocess_cache_mb())
			except Exception:
				_cache_mb_init = 2048
			_cache_var = tk.StringVar(value=str(_cache_mb_init))

			def _apply_cache_mb(event=None):
				try:
					mb = int(float(_cache_var.get()))
					self.player.set_preprocess_cache_mb(mb)
					_cache_var.set(str(int(self.player.get_preprocess_cache_mb())))
					print(f"Preprocess cache limit: {_cache_var.get()}MB")
				except Exception as e:
					_report("Preprocess cache limit failed", e)

			tk.Label(btn_frame3, text="Cache MB", font=small_font).pack(in_=btn_frame3, side="left", padx=(10, 2), pady=4)
			_cache_entry = tk.Entry(btn_frame3, textvariable=_cache_var, width=7, font=small_font)
			_cache_entry.bind("<FocusOut>", _apply_cache_mb)
			_cache_entry.bind("<Return>", _apply_cache_mb)
			_cache_entry.pack(in_=btn_frame3, side="left", padx=2, pady=4)

			for _leg_text, _leg_bg in (("Spotify", "#c9e7c9"), ("Preprocessed", "#c3d9f5"), ("Not processed", "#f5c6c6")):
				tk.Label(btn_frame4, text=_leg_text, bg=_leg_bg, font=small_font).pack(in_=btn_frame4, side="left", padx=3, pady=4)

			# Lyrics source + subtitle offset (mirror of extension controls;
			# applies to preprocessed mpv playback).
			try:
				_lyr_init = str(self.player.get_lyrics_source()).capitalize()
			except Exception:
				_lyr_init = "Auto"
			if _lyr_init not in ("Auto", "LRC", "CC", "ASR"):
				_lyr_init = "Auto"
			_lyr_var = tk.StringVar(value=_lyr_init)

			def _on_lyr_selected(event=None):
				try:
					self.player.set_lyrics_source(str(_lyr_var.get()).lower())
					print(f"Lyrics source: {_lyr_var.get()}")
				except Exception as e:
					_report("Lyrics source failed", e)

			tk.Label(btn_frame3, text="Lyrics", font=small_font).pack(in_=btn_frame3, side="left", padx=(10, 2), pady=4)
			_lyr_combo = ttk.Combobox(btn_frame3, textvariable=_lyr_var, values=["Auto", "LRC", "CC", "ASR"], state="readonly", width=6, font=small_font)
			_lyr_combo.bind("<<ComboboxSelected>>", _on_lyr_selected)
			_lyr_combo.pack(in_=btn_frame3, side="left", padx=2, pady=4)

			# Displayed-lines selector (extension mode: 1/2/3 lines).
			try:
				_lines_init = str(int(self.player.get_display_lines()))
			except Exception:
				_lines_init = "1"
			if _lines_init not in ("1", "2", "3"):
				_lines_init = "1"
			_lines_var = tk.StringVar(value=_lines_init)

			def _on_lines_selected(event=None):
				try:
					self.player.set_display_lines(int(_lines_var.get()))
					print(f"Display lines: {_lines_var.get()}")
				except Exception as e:
					_report("Display lines failed", e)

			tk.Label(btn_frame3, text="Lines", font=small_font).pack(in_=btn_frame3, side="left", padx=(10, 2), pady=4)
			_lines_combo = ttk.Combobox(btn_frame3, textvariable=_lines_var, values=["1", "2", "3"], state="readonly", width=4, font=small_font)
			_lines_combo.bind("<<ComboboxSelected>>", _on_lines_selected)
			_lines_combo.pack(in_=btn_frame3, side="left", padx=2, pady=4)

			# Romanization: Off / Above (ruby over original) / Only (readings replace original script).
			try:
				_rom_init = str(self.player.get_romanization_mode()).capitalize()
			except Exception:
				_rom_init = "Above"
			if _rom_init not in ("Off", "Above", "Only"):
				_rom_init = "Above"
			_rom_var = tk.StringVar(value=_rom_init)

			def _on_rom_selected(event=None):
				try:
					self.player.set_romanization_mode(str(_rom_var.get()).lower())
					print(f"Romanization: {_rom_var.get()}")
				except Exception as e:
					_report("Romanization mode failed", e)

			tk.Label(btn_frame3, text="Romaji", font=small_font).pack(in_=btn_frame3, side="left", padx=(10, 2), pady=4)
			_rom_combo = ttk.Combobox(btn_frame3, textvariable=_rom_var, values=["Off", "Above", "Only"], state="readonly", width=7, font=small_font)
			_rom_combo.bind("<<ComboboxSelected>>", _on_rom_selected)
			_rom_combo.pack(in_=btn_frame3, side="left", padx=2, pady=4)

			self._offset_lbl = tk.Label(btn_frame2, text="+0.0s", font=small_font, width=7, anchor="w")
			tk.Label(btn_frame2, text="Offset", font=small_font).pack(in_=btn_frame2, side="left", padx=(10, 2), pady=4)
			_off_minus = tk.Button(btn_frame2, text="-", font=small_font, width=2)
			_off_plus = tk.Button(btn_frame2, text="+", font=small_font, width=2)
			_off_hold = {"id": None}

			def _offset_step(delta):
				try:
					v = self.player.adjust_offset(delta)
					self._offset_lbl.config(text=f"{v:+.1f}s")
				except Exception as e:
					_report("Offset failed", e)

			def _offset_repeat(delta):
				_offset_step(delta)
				_off_hold["id"] = _off_minus.after(150, _offset_repeat, delta)

			def _offset_press(delta):
				_offset_step(delta)
				_off_hold["id"] = _off_minus.after(400, _offset_repeat, delta)

			def _offset_release(event=None):
				if _off_hold["id"]:
					try:
						_off_minus.after_cancel(_off_hold["id"])
					except Exception:
						pass
					_off_hold["id"] = None

			_off_minus.bind("<ButtonPress-1>", lambda e: _offset_press(-0.5))
			_off_plus.bind("<ButtonPress-1>", lambda e: _offset_press(0.5))
			for _b in (_off_minus, _off_plus):
				_b.bind("<ButtonRelease-1>", _offset_release)
			_off_minus.pack(in_=btn_frame2, side="left", padx=2, pady=4)
			_off_plus.pack(in_=btn_frame2, side="left", padx=2, pady=4)
			self._offset_lbl.pack(in_=btn_frame2, side="left", padx=2, pady=4)

			# Subtitle font-size scale (extension size setting mirror).
			try:
				_font_init = float(self.player.get_subtitle_scale())
			except Exception:
				_font_init = 1.0
			self._font_lbl = tk.Label(btn_frame2, text=f"{int(round(_font_init * 100))}%", font=small_font, width=5, anchor="w")
			tk.Label(btn_frame2, text="Font", font=small_font).pack(in_=btn_frame2, side="left", padx=(10, 2), pady=4)
			_fs_minus = tk.Button(btn_frame2, text="-", font=small_font, width=2)
			_fs_plus = tk.Button(btn_frame2, text="+", font=small_font, width=2)
			_fs_hold = {"id": None}

			def _font_step(delta):
				try:
					v = self.player.adjust_subtitle_scale(delta)
					self._font_lbl.config(text=f"{int(round(v * 100))}%")
				except Exception as e:
					_report("Font size failed", e)

			def _font_repeat(delta):
				_font_step(delta)
				_fs_hold["id"] = _fs_minus.after(150, _font_repeat, delta)

			def _font_press(delta):
				_font_step(delta)
				_fs_hold["id"] = _fs_minus.after(400, _font_repeat, delta)

			def _font_release(event=None):
				if _fs_hold["id"]:
					try:
						_fs_minus.after_cancel(_fs_hold["id"])
					except Exception:
						pass
					_fs_hold["id"] = None

			_fs_minus.bind("<ButtonPress-1>", lambda e: _font_press(-0.1))
			_fs_plus.bind("<ButtonPress-1>", lambda e: _font_press(0.1))
			for _b in (_fs_minus, _fs_plus):
				_b.bind("<ButtonRelease-1>", _font_release)
			_fs_minus.pack(in_=btn_frame2, side="left", padx=2, pady=4)
			_fs_plus.pack(in_=btn_frame2, side="left", padx=2, pady=4)
			self._font_lbl.pack(in_=btn_frame2, side="left", padx=2, pady=4)

			b_adder.pack(side="right", padx=8, pady=4)
			b_qr.pack(side="right", padx=8, pady=4)
			b_quit.pack(side="right", padx=8, pady=4)

			# Scrolling table for the rest (Treeview for columns)
			style = ttk.Style()
			row_h = list_font.metrics("linespace")
			style.configure("Treeview", font=list_font, rowheight=row_h)

			tree = ttk.Treeview(frame, columns=("idx", "title", "artist", "adder"), show="headings", height=14)
			tree.heading("idx", text="#")
			tree.heading("title", text="Title")
			tree.heading("artist", text="Artist")
			tree.heading("adder", text="Adder")
			# Row colors: Spotify green, preprocessed YouTube blue,
			# unprocessed YouTube red.
			tree.tag_configure("cat_sp", background="#c9e7c9")
			tree.tag_configure("cat_pre", background="#c3d9f5")
			tree.tag_configure("cat_raw", background="#f5c6c6")
			self._reflow_columns(tree, getattr(self.player, "_show_adder_nextup", False))

			vsb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
			tree.configure(yscrollcommand=vsb.set)
			tree.pack(side="left", fill="both", expand=True)
			vsb.pack(side="right", fill="y")
			self._tree = tree
			frame.bind("<Configure>", lambda e: self._reflow_columns(tree, getattr(self.player, "_show_adder_nextup", False)))

			def _on_tree_button_press(event):
				try:
					item = tree.identify_row(event.y)
					if not item:
						return
					self._dragging = True
					self._drag_iid = item
					tree.selection_set(item)
				except Exception as e:
					_report("Tree button press handler failed", e)

			def _on_tree_motion(event):
				try:
					if not getattr(self, "_dragging", False):
						return
					over = tree.identify_row(event.y)
					if over:
						tree.selection_set(over)
				except Exception as e:
					_report("Tree drag motion handler failed", e)

			def _on_tree_button_release(event):
				try:
					if not getattr(self, "_dragging", False):
						return
					from_iid = getattr(self, "_drag_iid", None)
					self._dragging = False
					self._drag_iid = None
					if from_iid is None:
						return
					target = tree.identify_row(event.y)
					with self.player._playlist_lock:
						from_idx = int(from_iid) - 1
						to_idx = int(target) - 1 if target else None
						if from_idx < 0 or from_idx >= len(self.player._queue):
							return
						item = self.player._queue.pop(from_idx)
						if to_idx is None:
							self.player._queue.append(item)
						else:
							if from_idx < to_idx:
								to_idx = max(0, to_idx)
							insert_at = min(max(0, to_idx), len(self.player._queue))
							self.player._queue.insert(insert_at, item)
					self.player.update_menu_file()
				except Exception as e:
					_report("Tree drag release handler failed", e)

			def _on_tree_double_click(event):
				# Move the clicked track to the front: it becomes the next
				# track to play (does not interrupt the current one).
				try:
					item = tree.identify_row(event.y)
					if not item:
						return
					# Cancel any in-progress drag so the following
					# button-release handler does not also move a track.
					self._dragging = False
					self._drag_iid = None
					idx = int(item) - 1
					with self.player._playlist_lock:
						if idx < 0 or idx >= len(self.player._queue):
							return
						track = self.player._queue.pop(idx)
						self.player._queue.insert(0, track)
					print(f"Moved '{track.title}' to next position")
					self.player.update_menu_file()
				except Exception as e:
					_report("Tree double-click handler failed", e)

			tree.bind("<ButtonPress-1>", _on_tree_button_press)
			tree.bind("<B1-Motion>", _on_tree_motion)
			tree.bind("<ButtonRelease-1>", _on_tree_button_release)
			tree.bind("<Double-1>", _on_tree_double_click)

			# Blue progress strip pinned to the top edge of the row whose
			# track is currently preprocessing (download/Demucs/Cohere).
			_prog_canvas = tk.Canvas(frame, height=12, highlightthickness=0, bd=0, bg=frame.cget("bg"))
			self._prog_canvas = _prog_canvas
			self._prog_y = 0

			def _fwd_prog(event, handler):
				handler(types.SimpleNamespace(y=event.y + getattr(self, "_prog_y", 0)))

			_prog_canvas.bind("<ButtonPress-1>", lambda e: _fwd_prog(e, _on_tree_button_press))
			_prog_canvas.bind("<B1-Motion>", lambda e: _fwd_prog(e, _on_tree_motion))
			_prog_canvas.bind("<ButtonRelease-1>", lambda e: _fwd_prog(e, _on_tree_button_release))
			_prog_canvas.place_forget()

			def _draw_progress_overlay():
				try:
					prog = self.player.preprocess_progress()
					if not prog:
						_prog_canvas.place_forget()
						return
					vid, stage, frac = prog
					snap = getattr(self, "_last_snapshot", []) or []
					iid = None
					for _i, _t in enumerate(snap, start=1):
						if youtube_video_id(getattr(_t, "url", "") or "") == vid:
							iid = str(_i)
							break
					if iid is None:
						_prog_canvas.place_forget()
						return
					bb = tree.bbox(iid)
					if not bb:
						_prog_canvas.place_forget()
						return
					_x, _y, _w, _h = bb
					self._prog_y = _y
					_width = max(1, tree.winfo_width())
					_prog_canvas.place(x=0, y=_y, width=_width, height=12)
					_prog_canvas.delete("all")
					_prog_canvas.create_rectangle(0, 0, _width, 12, fill="#f0b4b4", outline="")
					_bw = max(0, min(_width, int(_width * frac)))
					if _bw > 0:
						_prog_canvas.create_rectangle(0, 0, _bw, 12, fill="#2f7fe0", outline="")
					_prog_canvas.create_text(
						_width - 4, 6, anchor="e",
						font=("TkDefaultFont", 8, "bold"), fill="#10243e",
						text=f"{stage} {int(frac * 100)}%",
					)
				except Exception:
					pass

			def _sync_offset_label():
				try:
					lbl = getattr(self, "_offset_lbl", None)
					if lbl is None:
						return
					v = float(self.player.current_offset())
					txt = f"{v:+.1f}s"
					if lbl.cget("text") != txt:
						lbl.config(text=txt)
				except Exception:
					pass

			def refresh_loop():
				try:
					if not self._running.is_set():
						self.root.quit()
						return
					with self.player._playlist_lock:
						q = list(self.player._queue)
					self._sync_vr_mix_slider()
					self.schedule_update(q)
					_sync_offset_label()
					_draw_progress_overlay()
					self.root.after(60, _draw_progress_overlay)
					self.root.after(1000, refresh_loop)
				except Exception as e:
					_report("Refresh loop failed", e)

			with self.player._playlist_lock:
				q = list(self.player._queue)
			self.schedule_update(q)

			self.root.protocol("WM_DELETE_WINDOW", self.stop)
			self.root.after(1000, refresh_loop)
			self.root.mainloop()
		except Exception as e:
			print(f"[Menu] UI thread crashed: {e}")
			return
