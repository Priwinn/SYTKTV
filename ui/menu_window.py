"""Tkinter Next Up window for playlist player."""

import threading
import time
import types
from typing import Optional

from backend.services.media_ids import spotify_track_id, youtube_video_id
from ui.window_utils import (
	_make_qr_images,
	_maximize_on_monitor,
	_secondary_monitor_rect,
)


class Menu:
	"""A small Tkinter window that displays the upcoming queue and refreshes automatically."""

	def __init__(self, player: "RandomPlayer"):
		self.player = player
		self._thread: Optional[threading.Thread] = None
		self.root = None
		self._running = threading.Event()
		self._top_lbl = None
		self._listbox = None
		self._tree_row_tracks = {}
		self._row_delete_hits = {}
		self._hover_row_iid = None
		self._hover_cross_iid = None
		self._suppress_tree_double_until = 0.0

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
			try:
				_sp_ready = self.player.spotify_capture_ready_ids()
			except Exception:
				_sp_ready = set()
			def _row_cat(t):
				if getattr(t, "platform", None) == "spotify":
					_sid = spotify_track_id(getattr(t, "uri", None) or getattr(t, "url", "") or "")
					return "sp_pre" if _sid and _sid in _sp_ready else "sp_raw"
				_vid = youtube_video_id(getattr(t, "url", "") or "")
				return "yt_pre" if _vid and _vid in _ready else "yt_raw"

			def _display(t):
				try:
					fn = getattr(self.player, "display_title_artist", None)
					if callable(fn):
						dt, da = fn(t)
						return (
							dt or getattr(t, "title", "") or "",
							da or getattr(t, "artist", "") or "",
						)
				except Exception:
					pass
				return (
					getattr(t, "title", "") or "",
					getattr(t, "artist", "") or "",
				)

			displays = [_display(t) for t in queue_snapshot]
			sig = (
				tuple((t.url or t.title) for t in queue_snapshot),
				tuple(displays),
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
					_sh = getattr(self, "_top_shadow", None)
					if _sh is not None:
						try:
							_sh.config(state="normal")
							_sh.delete("1.0", "end")
							_sh.insert("1.0", "Next up: (none)")
							_sh.tag_add("ctr", "1.0", "end")
							_sh.config(state="disabled")
						except Exception:
							pass
					if tree is not None:
						for ch in tree.get_children():
							tree.delete(ch)
					elif listbox is not None:
						listbox.delete(0, "end")
					self._tree_row_tracks = {}
					self._row_delete_hits = {}
					self._hover_row_iid = None
					self._hover_cross_iid = None
					return

				first = queue_snapshot[0]
				first_title, first_artist = displays[0] if displays else (
					getattr(first, "title", "") or "",
					getattr(first, "artist", "") or "",
				)
				title_short = (first_title[:30]) if first_title else ""
				artist_short = (first_artist[:20]) if first_artist else ""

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
						try:
							top_lbl.tag_add("ctr", "1.0", "end")
							if top_text.startswith("Next: "):
								top_lbl.tag_add("nextpre", "1.0", "1.6")
						except Exception:
							pass
						top_lbl.config(state="disabled")
						_sh = getattr(self, "_top_shadow", None)
						if _sh is not None:
							try:
								_sh.config(state="normal")
								_sh.delete("1.0", "end")
								_sh.insert("1.0", top_text)
								_sh.tag_add("ctr", "1.0", "end")
								_sh.config(state="disabled")
							except Exception:
								pass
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
					_row_tracks = {}
					for i, t in enumerate(queue_snapshot, start=1):
						row_title, row_artist = (
							displays[i - 1] if i - 1 < len(displays)
							else (getattr(t, "title", "") or "", getattr(t, "artist", "") or "")
						)
						title_short = (row_title[:48]) if row_title else ""
						artist_short = (row_artist[:32]) if row_artist else ""
						ab = getattr(t, "added_by_name", None) or getattr(t, "added_by_id", None)
						ab_short = ""
						if getattr(self.player, "_show_adder_nextup", False) and ab:
							ab_short = (ab[:18]) if isinstance(ab, str) else str(ab)

						try:
							iid = tree.insert("", "end", iid=str(i), values=(i, title_short, artist_short, ab_short), tags=(f"cat_{_row_cat(t)}", f"cat_{_row_cat(t)}_{i % 2}"))
						except Exception:
							iid = tree.insert("", "end", values=(i, title_short, artist_short, ab_short), tags=(f"cat_{_row_cat(t)}", f"cat_{_row_cat(t)}_{i % 2}"))
						_row_tracks[str(iid)] = t
					self._tree_row_tracks = _row_tracks
					self._row_delete_hits = {}
					self._hover_row_iid = None
					self._hover_cross_iid = None
				else:
					# Listbox fallback: fixed-width lines (only built here)
					self._tree_row_tracks = {}
					listbox.delete(0, "end")
					for idx, t in enumerate(queue_snapshot, start=1):
						row_title, row_artist = (
							displays[idx - 1] if idx - 1 < len(displays)
							else (getattr(t, "title", "") or "", getattr(t, "artist", "") or "")
						)
						t_title = row_title[:30] if row_title else ""
						t_artist = row_artist[:20] if row_artist else ""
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
			title_pct = 0.46
			artist_pct = 0.30
			adder_pct = 0.20
		else:
			idx_pct = 0.04
			title_pct = 0.54
			artist_pct = 0.42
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
			import math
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

			# Screen-proportion UI scale: sizes derive from the target
			# monitor width (secondary when present) relative to the
			# 1100px design reference, clamped to [0.85, 1.35].
			_mon_w = (_rect[2] - _rect[0]) if _rect is not None else self.root.winfo_screenwidth()
			_ui_scale = min(1.35, max(0.85, _mon_w / 1100))

			# Modern dark-flat theme (clam ttk + Segoe UI).
			_BG = "#0a0e1e"
			_PANEL = "#141830"
			_FG = "#eef2ff"
			_FG_DIM = "#9aa7d0"
			_ACCENT = "#0ea5b7"
			self.root.configure(bg=_BG)
			self.root.option_add("*Frame.background", _PANEL)
			self.root.option_add("*Label.background", _PANEL)
			self.root.option_add("*Label.foreground", _FG)
			try:
				_style = ttk.Style(self.root)
				_style.theme_use("clam")
				_style.configure("Treeview", background="#10142a", fieldbackground="#10142a", foreground=_FG, relief="flat", borderwidth=0)
				_style.map("Treeview", background=[("selected", "#db2777")], foreground=[("selected", "#ffffff")])
				_style.configure("Treeview.Heading", background="#221b4d", foreground="#67e8f9", font=("Bahnschrift", max(8, int(round(14 * _ui_scale))), "bold"), relief="flat", borderwidth=0)
				_style.map("Treeview.Heading", background=[("active", "#2d2566")])
				_style.configure("TCombobox", fieldbackground="#0d1128", foreground=_FG, selectbackground=_ACCENT, selectforeground="#ffffff", padding=(3, 9))
				_style.map("TCombobox", fieldbackground=[("readonly", "#0d1128"), ("disabled", "#10142a")], foreground=[("readonly", _FG), ("disabled", _FG_DIM)])
				_style.configure("VerticalScrollbar", background="#312e63", troughcolor=_BG, bordercolor=_BG, arrowcolor=_FG)
				_style.map("VerticalScrollbar", background=[("active", "#db2777")])
			except Exception:
				pass

			# Currently Playing line above the Next Up area.
			bg = self.root.cget("bg")
			np_font = tkfont.Font(family="Segoe UI Black", size=max(8, int(round(34 * _ui_scale))))
			_np_frame = tk.Frame(self.root, bg=_BG)
			_np_frame.pack(fill="x", padx=16, pady=(8, 0))
			_np_frame.pack_propagate(False)
			_np_frame.config(height=np_font.metrics("linespace") * 2 + 4)
			_np_txt = tk.Text(
				_np_frame, name="now_playing_top", height=2, wrap="word",
				font=np_font, bd=0, relief="flat", bg=_BG, fg=_FG,
			)
			_np_txt.tag_configure("ctr", justify="center")
			_np_txt.tag_configure("nowpre", foreground="#67e8f9")
			_np_txt.insert("1.0", "Now Playing: (nothing)")
			_np_txt.tag_add("ctr", "1.0", "end")
			_np_txt.tag_add("nowpre", "1.0", "1.12")
			_np_txt.config(state="disabled")
			_np_txt.place(x=0, y=0, relwidth=1.0)
			self._np_lbl = _np_txt
			self._np_last_text = "Now Playing: (nothing)"

			# Top area: always-visible "Next" label
			top_font = tkfont.Font(family="Segoe UI Black", size=max(8, int(round(34 * _ui_scale))))

			_top_frame = tk.Frame(self.root, bg=_BG)
			_top_frame.pack(fill="x", padx=16, pady=(0, 6))
			_top_frame.pack_propagate(False)
			_top_frame.config(height=top_font.metrics("linespace") * 2 + 4)
			_top_shadow = tk.Text(_top_frame, name="nextup_top_shadow", height=2, wrap="word", font=top_font, bd=0, relief="flat", bg=_BG, fg="#2a1650")
			_top_shadow.tag_configure("ctr", justify="center")
			_top_shadow.config(state="disabled")
			_top_shadow.place(x=3, y=3, relwidth=1.0)
			self._top_shadow = _top_shadow
			top_txt = tk.Text(_top_frame, name="nextup_top", height=2, wrap="word", font=top_font, bd=0, relief="flat")
			top_txt.tag_configure("ctr", justify="center")
			top_txt.tag_configure("nextpre", foreground="#f472b6")
			top_txt.config(bg=bg, fg=_FG)
			top_txt.config(state="disabled")
			top_txt.place(x=0, y=0, relwidth=1.0)
			self._top_lbl = top_txt

			# Neon gradient accent strip under the title (KTV marquee).
			_strip = tk.Canvas(self.root, height=max(3, int(round(7 * _ui_scale))), highlightthickness=0, bd=0, bg=_BG)
			_strip.pack(fill="x", padx=16, pady=(0, 6))

			def _draw_strip(e=None):
				_w = _strip.winfo_width()
				if _w <= 1:
					return
				_strip.delete("all")
				_hh = _strip.winfo_height() or 7
				for _x in range(0, _w, 4):
					_t = _x / max(1, _w - 4)
					_r = int(34 + (244 - 34) * _t)
					_g = int(211 + (114 - 211) * _t)
					_b = int(238 + (182 - 238) * _t)
					_base_c = f"#{_r:02x}{_g:02x}{_b:02x}"
					_lite_c = f"#{int(_r + (255 - _r) * 0.45):02x}{int(_g + (255 - _g) * 0.45):02x}{int(_b + (255 - _b) * 0.45):02x}"
					_strip.create_rectangle(_x, 0, min(_w, _x + 4), _hh // 2, fill=_lite_c, outline="")
					_strip.create_rectangle(_x, _hh // 2, min(_w, _x + 4), _hh, fill=_base_c, outline="")

			_strip.bind("<Configure>", _draw_strip)

			# Controls
			btn_font = tkfont.Font(family="Arial Rounded MT Bold", size=max(8, int(round(14 * _ui_scale))))
			_btn_w = 10.2  # main button width in characters (slight bump)
			_unit_px = int(round(_btn_w * btn_font.measure("0") + 20))  # one grid unit = button width incl. internal padding
			_btn_pady = max(6, int(round(22 * _ui_scale)))
			btn_frame = tk.Frame(self.root)
			btn_frame.pack(fill="x", padx=8, pady=(4, 4))
			btn_frame2 = tk.Frame(self.root)
			btn_frame2.pack(fill="x", padx=8, pady=(0, 8))
			btn_frame3 = tk.Frame(self.root)
			btn_frame3.pack(fill="x", padx=8, pady=(0, 8))
			btn_frame_pre = tk.Frame(self.root)
			btn_frame_pre.pack(fill="x", padx=8, pady=(0, 8))
			btn_frame4 = tk.Frame(self.root)
			btn_frame4.pack(fill="x", padx=8, pady=(0, 8))

			class WrapRow(tk.Frame):
				"""Centered row of controls that wraps onto new lines when the
				available width is too small. Trailing spacer cells are shown
				only while the full row still fits on one line."""

				def __init__(self, parent, **kw):
					kw.setdefault("bg", _PANEL)
					super().__init__(parent, **kw)
					self._items = []
					self._last_w = -1
					self._pending = False
					self.bind("<Configure>", self._on_configure)
					self.bind("<Map>", self._on_map)

				def add(self, widget, padx=8, pady=4, spacer=False):
					self._items.append((widget, padx, pady, bool(spacer)))
					self._schedule_reflow()
					return widget

				def _on_configure(self, event):
					if event.width > 1 and event.width != self._last_w:
						self._reflow(event.width)

				def _on_map(self, event=None):
					self._schedule_reflow()

				def _schedule_reflow(self):
					if self._pending:
						return
					self._pending = True
					self.after_idle(self._scheduled_reflow)

				def _scheduled_reflow(self):
					self._pending = False
					self._reflow(force=True)

				def _reflow(self, width=None, force=False):
					try:
						if width is None or width <= 1:
							width = self.winfo_width()
						if width <= 1:
							return
						if not force and width == self._last_w:
							return
						self._last_w = width
						if not self._items:
							self.configure(height=1)
							return

						def _item_w(it):
							return it[0].winfo_reqwidth() + 2 * it[1]

						def _item_h(it):
							return it[0].winfo_reqheight() + 2 * it[2]

						real = [it for it in self._items if not it[3]]
						full_w = sum(_item_w(it) for it in self._items)
						if full_w <= width:
							lines = [self._items]
						else:
							lines = []
							line = []
							line_w = 0
							for it in real:
								iw = _item_w(it)
								if line and line_w + iw > width:
									lines.append(line)
									line = []
									line_w = 0
								line.append(it)
								line_w += iw
							if line:
								lines.append(line)
							if not lines:
								lines = [[self._items[-1]]]

						for widget, _px, _py, _sp in self._items:
							widget.place_forget()
						y = 0
						for line in lines:
							line_w = sum(_item_w(it) for it in line)
							line_h = max(_item_h(it) for it in line)
							x = max(0, (width - line_w) // 2)
							for widget, px, _py, _sp in line:
								iw = widget.winfo_reqwidth()
								ih = widget.winfo_reqheight()
								widget.place(x=x + px, y=y + (line_h - ih) // 2)
								x += iw + 2 * px
							y += line_h
						self.configure(height=max(1, y))
					except Exception:
						pass

			# Centered inner rows on a common one-button-per-cell grid
			# (slider spans two cells; spacer cells pad rows to 7 units
			# so columns align across rows). WrapRow flows controls onto
			# new centered lines when the window is narrower than the grid.
			_row2 = WrapRow(btn_frame2)
			_row2.pack(fill="x")
			_row3 = WrapRow(btn_frame3)
			_row3.pack(fill="x")
			_pre_head = tk.Frame(btn_frame_pre)
			_pre_head.pack(anchor="center")
			_row_pre = WrapRow(btn_frame_pre)  # packed only when expanded
			_row4 = tk.Frame(btn_frame4)
			_row4.pack(anchor="center")
			_row1 = WrapRow(btn_frame)
			_row1.pack(fill="x")

			frame = tk.Frame(self.root)
			frame.pack(fill="both", expand=True, padx=8, pady=(0, 8))

			list_font = tkfont.Font(family="Bahnschrift", size=max(8, int(round(20 * _ui_scale))))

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

			def _reset_counts():
				try:
					cleared = self.player.reset_play_counts()
					print(f"Play counts reset from NextUp window ({cleared} entries cleared)")
				except Exception as e:
					_report("Play count reset failed", e)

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
						_qr_items = [
							(n, u) for n, u in (
								("spotify_playlist", spotify_url),
								("youtube_playlist", youtube_url),
							) if u
						]
						for name, pil_img in _make_qr_images(_qr_items):
							photo = ImageTk.PhotoImage(pil_img)
							sub = tk.Frame(self._qr_frame)
							sub.pack(side="left", padx=8, pady=4)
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

			class RoundedButton(tk.Canvas):
				"""Flat button with truly rounded corners (canvas-drawn):
				hover/press shading, click-to-invoke. External
				<ButtonPress-1>/<ButtonRelease-1> binds (the +/-
				hold-to-repeat steppers) replace the press/release
				visuals exactly as with tk.Button, keeping their
				hold-to-repeat logic intact."""

				def __init__(self, parent, text="", command=None, font=None, width=0, padx=10, pady=max(6, int(round(12 * _ui_scale))), radius=16, **kw):
					self._text = text
					self._command = command
					self._font = font
					self._radius = radius
					self._bg_c = "#221d45"
					self._fg_c = "#e0e7ff"
					self._active_c = "#2e2760"
					self._hover_c = "#342c6b"
					self._border_c = "#4c3a8a"
					self._border_hover_c = "#8b5cf6"
					self._pressed = False
					self._hover = False
					_tw = max((font.measure(_ln) for _ln in text.split("\n")), default=0) if font is not None else 0
					_cw = font.measure("0") if font is not None else 7
					_lh = font.metrics("linespace") if font is not None else 20
					self._w_px = max(_tw, int(round(float(width) * _cw))) + 2 * padx
					self._h_px = _lh + 2 * pady
					super().__init__(parent, width=self._w_px, height=self._h_px, highlightthickness=0, bd=0, cursor="hand2", bg=_PANEL)
					self.bind("<ButtonPress-1>", self._press)
					self.bind("<ButtonRelease-1>", self._release)
					self.bind("<Enter>", self._enter)
					self.bind("<Leave>", self._leave)
					self._draw()

				def _set_style(self, bg, fg, active, hover):
					self._bg_c, self._fg_c, self._active_c, self._hover_c = bg, fg, active, hover
					self._draw()

				def _enter(self, e=None):
					self._hover = True
					self._draw()

				def _leave(self, e=None):
					self._hover = False
					self._pressed = False
					self._draw()

				def _press(self, e=None):
					self._pressed = True
					self._draw()

				def _release(self, e=None):
					_was = self._pressed
					self._pressed = False
					self._draw()
					if (
						_was and self._command is not None and e is not None
						and 0 <= e.x <= self._w_px and 0 <= e.y <= self._h_px
					):
						self._command()

				def _draw(self):
					self.delete("all")
					_x1, _y1 = 1, 1
					_x2, _y2 = self._w_px - 1, self._h_px - 1
					_r = min(self._radius, max(1, (_y2 - _y1) // 2))
					_fill = self._active_c if self._pressed else (self._hover_c if self._hover else self._bg_c)
					_border = self._border_hover_c if (self._hover or self._pressed) else self._border_c
					_pts = []
					for _cx, _cy, _a0, _a1 in (
						(_x2 - _r, _y1 + _r, -90, 0),
						(_x2 - _r, _y2 - _r, 0, 90),
						(_x1 + _r, _y2 - _r, 90, 180),
						(_x1 + _r, _y1 + _r, 180, 270),
					):
						for _i in range(5):
							_a = math.radians(_a0 + (_a1 - _a0) * _i / 4)
							_pts += [_cx + _r * math.cos(_a), _cy + _r * math.sin(_a)]
					self.create_polygon(_pts, fill=_fill, outline=_border, width=1)
					_h = _fill.lstrip("#")
					_rgb = [int(_h[i:i + 2], 16) for i in (0, 2, 4)]
					_shadow_c = "#%02x%02x%02x" % tuple(int(_v * 0.35) for _v in _rgb)
					self.create_text(
						self._w_px / 2 + 2, self._h_px / 2 + 2 + (1 if self._pressed else 0),
						text=self._text, font=self._font, fill=_shadow_c,
					)
					self.create_text(
						self._w_px / 2, self._h_px / 2 + (1 if self._pressed else 0),
						text=self._text, font=self._font, fill=self._fg_c,
					)

			def _style_btn(w, kind=None):
				_cfgs = {
					"accent": ("#db2777", "#ffffff", "#be185d", "#ec4899"),
					"go": ("#059669", "#ffffff", "#047857", "#10b981"),
					"danger": ("#7f1d2d", "#fecdd3", "#991b1b", "#9f2a3c"),
					None: ("#221d45", "#e0e7ff", "#2e2760", "#342c6b"),
				}
				_bg, _fg, _active, _hover = _cfgs[kind]
				w._set_style(_bg, _fg, _active, _hover)

			tip_font = tkfont.Font(family="Segoe UI", size=max(8, int(round(11 * _ui_scale))))
			_tip_state = {"job": None, "win": None, "label": None}

			def _hide_tip():
				job = _tip_state.get("job")
				if job is not None:
					try:
						self.root.after_cancel(job)
					except Exception:
						pass
					_tip_state["job"] = None
				win = _tip_state.get("win")
				if win is not None:
					try:
						win.withdraw()
					except Exception:
						pass

			def _show_tip(widget, text):
				_tip_state["job"] = None
				try:
					if not widget.winfo_exists():
						return
					win = _tip_state.get("win")
					if win is None:
						win = tk.Toplevel(self.root)
						win.withdraw()
						win.overrideredirect(True)
						try:
							win.wm_attributes("-topmost", True)
						except Exception:
							pass
						lbl = tk.Label(
							win, text="", justify="left", anchor="w",
							bg="#1e1b3a", fg=_FG, font=tip_font,
							relief="solid", bd=1,
							padx=max(6, int(round(9 * _ui_scale))),
							pady=max(4, int(round(5 * _ui_scale))),
						)
						lbl.pack()
						_tip_state["win"] = win
						_tip_state["label"] = lbl
					lbl = _tip_state["label"]
					lbl.configure(
						text=text,
						wraplength=max(180, int(round(320 * _ui_scale))),
					)
					win.update_idletasks()
					tw = win.winfo_reqwidth()
					th = win.winfo_reqheight()
					tx = widget.winfo_rootx()
					ty = widget.winfo_rooty()
					ww = widget.winfo_width()
					wh = widget.winfo_height()
					rx = self.root.winfo_rootx()
					ry = self.root.winfo_rooty()
					rw = self.root.winfo_width()
					rh = self.root.winfo_height()
					x = tx + (ww - tw) // 2
					y = ty + wh + 6
					if y + th > ry + rh - 4:
						y = ty - th - 6
					# Keep the tooltip within the app window's monitor.
					x = max(rx + 4, min(x, rx + rw - tw - 4))
					y = max(ry + 4, min(y, ry + rh - th - 4))
					if x >= 0 and y >= 0:
						win.geometry(f"+{int(x)}+{int(y)}")
					else:
						# Tk interprets negative geometry offsets as distances
						# from the right/bottom edge, which puts the tooltip on
						# the wrong monitor. Use absolute Win32 coordinates
						# after mapping for monitors left of/above the primary.
						win.geometry(f"+{max(0, int(x))}+{max(0, int(y))}")
					win.deiconify()
					win.lift()
					if x < 0 or y < 0:
						try:
							import ctypes

							win.update_idletasks()
							hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
							ctypes.windll.user32.SetWindowPos(
								hwnd, 0, int(x), int(y), 0, 0,
								0x0001 | 0x0004 | 0x0010,  # SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE
							)
							win.update_idletasks()
						except Exception:
							pass
				except Exception:
					pass

			def _bind_tip(widget, text, delay=450):
				if widget is None or not text:
					return widget

				def _enter(_e=None):
					_hide_tip()
					try:
						_tip_state["job"] = widget.after(
							delay, lambda: _show_tip(widget, text)
						)
					except Exception:
						pass

				def _leave(_e=None):
					_hide_tip()

				widget.bind("<Enter>", _enter, add="+")
				widget.bind("<Leave>", _leave, add="+")
				widget.bind("<ButtonPress>", _leave, add="+")
				return widget

			def _labelled(parent, text, font, width_px=None, height_px=None, tip=None):
				"""Sub-frame with its caption on top; the caller packs
				the control inside and packs the sub-frame itself at
				the desired position in the parent row. width/height_px
				fix the cell size (one grid unit) so columns align across
				rows regardless of the control's requested width."""
				sub = tk.Frame(parent, width=width_px or 0, height=height_px or 0)
				if width_px:
					sub.pack_propagate(False)
				caption = tk.Label(sub, text=text, font=font, anchor="center")
				caption.pack(side="top", fill="x")
				_bind_tip(caption, tip)
				return sub

			b_shuffle = RoundedButton(_row1, text="Shuffle", command=_shuffle_queue, font=btn_font, width=_btn_w, padx=10, pady=_btn_pady)
			b_next = RoundedButton(_row1, text="Next", command=_next_track, font=btn_font, width=_btn_w, padx=10, pady=_btn_pady)
			b_reset = RoundedButton(_row1, text="Reset\nCounts", command=_reset_counts, font=btn_font, width=_btn_w, padx=10, pady=_btn_pady)
			b_vron = RoundedButton(_row2, text="VR ON", command=_vr_on, font=btn_font, width=_btn_w, padx=10, pady=_btn_pady)
			b_vroff = RoundedButton(_row2, text="VR OFF", command=_vroff, font=btn_font, width=_btn_w, padx=10, pady=_btn_pady)
			b_adder = RoundedButton(_row1, text="Adder", command=_toggle_adder, font=btn_font, width=_btn_w, padx=10, pady=_btn_pady)
			b_qr = RoundedButton(_row1, text="QR", command=_toggle_qr_display, font=btn_font, width=_btn_w, padx=10, pady=_btn_pady)
			b_quit = RoundedButton(_row1, text="Quit", command=_quit_app, font=btn_font, width=_btn_w, padx=10, pady=_btn_pady)
			_style_btn(b_next, "accent")
			_style_btn(b_vron, "go")
			_style_btn(b_quit, "danger")
			for _b in (b_shuffle, b_reset, b_vroff, b_adder, b_qr):
				_style_btn(_b)
			for _b, _tip in (
				(b_shuffle, "Mix up the songs coming up next."),
				(b_next, "Skip to the next song."),
				(b_reset, "Set every song's play count to zero."),
				(b_vron, "Turn vocal removal on using your saved voice mix."),
				(b_vroff, "Turn vocal removal off and restore normal sound."),
				(b_adder, "Show or hide who added each song."),
				(b_qr, "Show or hide scannable codes for the playlists."),
				(b_quit, "Stop music and close the app."),
			):
				_bind_tip(_b, _tip)

			# VR playback (monitor) output selector
			try:
				_vr_devices = self.player.list_vr_output_devices()
			except Exception:
				_vr_devices = []
			_vr_out_initial = "Default"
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
					if name == "Default":
						self.player.set_vr_output_override(None)
						print("VR output: system default (captured at VR ON)")
					else:
						res = self.player.set_vr_output_by_name(name)
						print(f"VR output: {res}")
				except Exception as e:
					_report("VR output select failed", e)

			_tmp_oc = ttk.Combobox(self.root, values=["x"], width=10, font=btn_font)
			self.root.update_idletasks()
			_out_over = _tmp_oc.winfo_reqwidth() - 10 * btn_font.measure("0")
			_out_h = _tmp_oc.winfo_reqheight()
			_tmp_oc.destroy()
			_out_w = max(4, int(round((_unit_px - _out_over) / btn_font.measure("0"))))
			_out_sub = _labelled(
				_row2, "Output", btn_font,
				width_px=_unit_px,
				height_px=btn_font.metrics("linespace") + _out_h + 4,
				tip="Audio output for vocal-removal playback. 'Default' uses your current output.",
			)
			vr_out_combo = ttk.Combobox(_out_sub, textvariable=vr_out_var, values=["Default"] + [_n for _i, _n in _vr_devices], state="readonly", width=_out_w, font=btn_font)
			vr_out_combo.bind("<<ComboboxSelected>>", _on_vr_out_selected)

			# Row 1 (transport): sequential one-unit grid cells + spacer
			# to the common 7-unit row width (columns align across rows).
			for _b in (b_next, b_shuffle, b_reset, b_adder, b_qr, b_quit):
				_row1.add(_b, padx=8, pady=4)
			_row1.add(tk.Frame(_row1, width=_unit_px, height=2), padx=8, pady=4, spacer=True)
			# Row 2 (VR): on/off, then Voice Mix + output selector below.
			_row2.add(b_vron, padx=8, pady=4)
			_row2.add(b_vroff, padx=8, pady=4)

			# Embedded Voice Mix slider (same shared StemMixController the
			# standalone MixSliderUI popup drives; 0 = instrumental only,
			# 100 = instrumental + full vocals).
			self._vr_mix_dragging = False
			_scale_w = max(10, int(round(34 * _ui_scale)))
			try:
				_tmp_sc = tk.Scale(self.root, from_=0, to=100, orient=tk.HORIZONTAL, length=100, width=_scale_w, showvalue=False)
				self.root.update_idletasks()
				_scale_over = _tmp_sc.winfo_reqwidth() - 100
				_scale_h = _tmp_sc.winfo_reqheight()
				_tmp_sc.destroy()
			except Exception:
				_scale_over, _scale_h = 6, _scale_w + 8
			_mix_sub = tk.Frame(_row2, width=2 * _unit_px + 16, height=btn_font.metrics("linespace") + _scale_h + 4)
			_mix_sub.pack_propagate(False)
			_row2.add(_mix_sub, padx=8, pady=3)
			_mix_top = tk.Frame(_mix_sub)
			_mix_top.pack(side="top", fill="x")
			_mix_lbl = tk.Label(_mix_top, text="Voice Mix", font=btn_font, anchor="w")
			_mix_lbl.pack(side="left")
			_bind_tip(_mix_lbl, "How loud the singer is: 0% = instrumental only, 100% = full vocals.")
			self._vr_mix_value_lbl = tk.Label(_mix_top, text="", font=btn_font, width=4, anchor="e")
			self._vr_mix_value_lbl.pack(side="right", padx=2)
			try:
				_mix_controller = self.player.get_demucs_mix_controller()

				def _on_vr_mix_change(value):
					try:
						v = float(value)
						_mix_controller.set_vocal_mix(v / 100.0)
						self._vr_mix_value_lbl.config(text=f"{int(round(v))}%")
					except Exception as e:
						_report("Voice mix change failed", e)

				_scale_w = max(10, int(round(34 * _ui_scale)))
				_tmp_sc = tk.Scale(self.root, from_=0, to=100, orient=tk.HORIZONTAL, length=100, width=_scale_w, showvalue=False)
				self.root.update_idletasks()
				_scale_over = _tmp_sc.winfo_reqwidth() - 100
				_tmp_sc.destroy()
				_tmp_sc = None  # (scale overhead measured above, before _mix_sub)
				self._vr_mix_scale = tk.Scale(
					_mix_sub, from_=0, to=100, orient=tk.HORIZONTAL,
					length=max(120, 2 * _unit_px + 16 - _scale_over), width=_scale_w, sliderlength=max(16, int(round(30 * _ui_scale))), showvalue=False, command=_on_vr_mix_change,
					bg="#241d4d", fg=_FG, troughcolor="#4c3a8a",
					activebackground="#db2777", highlightthickness=0,
					relief="flat", bd=0,
				)
				self._vr_mix_scale.set(int(round(_mix_controller.get_vocal_mix() * 100.0)))
				self._vr_mix_scale.bind("<ButtonPress-1>", lambda e: setattr(self, "_vr_mix_dragging", True))
				self._vr_mix_scale.bind("<ButtonRelease-1>", lambda e: setattr(self, "_vr_mix_dragging", False))
				self._vr_mix_scale.pack(side="left", padx=0, pady=2)
				self._vr_mix_value_lbl.config(text=f"{int(round(_mix_controller.get_vocal_mix() * 100.0))}%")
			except Exception as e:
				_report("Embedded voice mix slider failed", e)
				self._vr_mix_scale = None

			_row2.add(_out_sub, padx=8, pady=3)
			vr_out_combo.pack(side="top", fill="x", pady=2)
			for _ in range(2):
				_row2.add(tk.Frame(_row2, width=_unit_px, height=2), padx=8, pady=4, spacer=True)

			# Preprocess quality selector + cache-size limit + row legend.
			small_font = tkfont.Font(family="Bahnschrift SemiBold", size=max(8, int(round(13 * _ui_scale))))
			# One grid unit in small_font chars; combos reserve ~24px for
			# the dropdown arrow so their total width matches a button.
			_tmp_c = ttk.Combobox(self.root, values=["x"], width=10, font=small_font)
			self.root.update_idletasks()
			_combo_over = _tmp_c.winfo_reqwidth() - 10 * small_font.measure("0")
			_combo_h = _tmp_c.winfo_reqheight()
			_tmp_c.destroy()
			_combo_w = max(4, int(round((_unit_px - _combo_over) / small_font.measure("0"))))
			_tmp_e = tk.Entry(self.root, width=10, font=small_font)
			self.root.update_idletasks()
			_entry_over = _tmp_e.winfo_reqwidth() - 10 * small_font.measure("0")
			_entry_h = _tmp_e.winfo_reqheight()
			_tmp_e.destroy()
			_entry_w = max(4, int(round((_unit_px - _entry_over) / small_font.measure("0"))))
			_step_h = small_font.metrics("linespace") + 2 * max(4, int(round(9 * _ui_scale)))
			_sub_h3 = small_font.metrics("linespace") + max(_combo_h, _entry_h, _step_h) + 4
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

			_pre_head_lbl = tk.Label(_pre_head, text="▸ Preprocess", font=small_font, fg=_FG_DIM, cursor="hand2")
			_pre_head_lbl.pack(side="left")
			_pre_expanded = {"v": False}

			def _toggle_pre(event=None):
				if _pre_expanded["v"]:
					_row_pre.pack_forget()
					_pre_expanded["v"] = False
					_pre_head_lbl.config(text="▸ Preprocess")
				else:
					_row_pre.pack(fill="x")
					_pre_expanded["v"] = True
					_pre_head_lbl.config(text="▾ Preprocess")

			_pre_head_lbl.bind("<ButtonPress-1>", _toggle_pre)
			_pre_head_lbl.bind("<Enter>", lambda e: _pre_head_lbl.config(fg=_FG))
			_pre_head_lbl.bind("<Leave>", lambda e: _pre_head_lbl.config(fg=_FG_DIM))
			_bind_tip(_pre_head_lbl, "Show or hide saving and processing settings.")

			_q_sub = _labelled(
				_row_pre, "Quality", small_font,
				width_px=_unit_px, height_px=_sub_h3,
				tip="Video quality for downloaded YouTube songs.",
			)
			_row_pre.add(_q_sub, padx=8, pady=3)
			_pre_q_combo = ttk.Combobox(_q_sub, textvariable=_pre_q_var, values=["360p", "480p", "720p", "1080p"], state="readonly", width=_combo_w, font=small_font)
			_pre_q_combo.bind("<<ComboboxSelected>>", _on_pre_quality)
			_pre_q_combo.pack(side="top", fill="x", pady=2)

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

			_cache_sub = _labelled(
				_row_pre, "Cache MB", small_font,
				width_px=_unit_px, height_px=_sub_h3,
				tip="Storage limit for saved songs; songs played longest ago are removed first.",
			)
			_row_pre.add(_cache_sub, padx=8, pady=3)
			_cache_entry = tk.Entry(_cache_sub, textvariable=_cache_var, width=_entry_w, font=small_font, bg="#0d131c", fg=_FG, insertbackground=_FG, relief="flat", highlightthickness=1, highlightcolor=_ACCENT, highlightbackground="#4c3a8a")
			_cache_entry.bind("<FocusOut>", _apply_cache_mb)
			_cache_entry.bind("<Return>", _apply_cache_mb)
			_cache_entry.pack(side="top", fill="x", pady=2)

			try:
				_sep_parallel_init = bool(self.player.get_preprocess_sep_parallel())
			except Exception:
				_sep_parallel_init = True
			_sep_mode_var = tk.StringVar(value="Parallel" if _sep_parallel_init else "Sequential")

			def _on_sep_mode(event=None):
				try:
					parallel = str(_sep_mode_var.get()).strip().lower() == "parallel"
					self.player.set_preprocess_sep_parallel(parallel)
					print(f"Preprocess separator mode: {_sep_mode_var.get()}")
				except Exception as e:
					_report("Preprocess separator mode failed", e)

			_sep_sub = _labelled(
				_row_pre, "Separator", small_font,
				width_px=_unit_px, height_px=_sub_h3,
				tip="Vocal-removal mode: Parallel is faster; Sequential uses less memory.",
			)
			_row_pre.add(_sep_sub, padx=8, pady=3)
			_sep_combo = ttk.Combobox(_sep_sub, textvariable=_sep_mode_var, values=["Parallel", "Sequential"], state="readonly", width=_combo_w, font=small_font)
			_sep_combo.bind("<<ComboboxSelected>>", _on_sep_mode)
			_sep_combo.pack(side="top", fill="x", pady=2)

			try:
				_sep_batch_init = int(self.player.get_preprocess_sep_batch())
			except Exception:
				_sep_batch_init = 1
			_sep_batch_var = tk.StringVar(value=str(_sep_batch_init))

			def _apply_sep_batch(event=None):
				try:
					batch = int(float(_sep_batch_var.get()))
					self.player.set_preprocess_sep_batch(batch)
					_sep_batch_var.set(str(int(self.player.get_preprocess_sep_batch())))
					print(f"Preprocess separator batch: {_sep_batch_var.get()}")
				except Exception as e:
					_report("Preprocess separator batch failed", e)

			_sep_batch_sub = _labelled(
				_row_pre, "Batch", small_font,
				width_px=_unit_px, height_px=_sub_h3,
				tip="Parts processed at once; higher is faster but uses more memory.",
			)
			_row_pre.add(_sep_batch_sub, padx=8, pady=3)
			_sep_batch_entry = tk.Entry(_sep_batch_sub, textvariable=_sep_batch_var, width=_entry_w, font=small_font, bg="#0d131c", fg=_FG, insertbackground=_FG, relief="flat", highlightthickness=1, highlightcolor=_ACCENT, highlightbackground="#4c3a8a")
			_sep_batch_entry.bind("<FocusOut>", _apply_sep_batch)
			_sep_batch_entry.bind("<Return>", _apply_sep_batch)
			_sep_batch_entry.pack(side="top", fill="x", pady=2)

			try:
				_sp_cap_init = bool(self.player.get_spotify_capture_enabled())
			except Exception:
				_sp_cap_init = False
			_sp_cap_var = tk.StringVar(value="On" if _sp_cap_init else "Off")

			def _on_sp_cap(event=None):
				try:
					enabled = str(_sp_cap_var.get()).strip().lower() == "on"
					self.player.set_spotify_capture_enabled(enabled)
					print(f"Spotify cable capture: {_sp_cap_var.get()}")
				except Exception as e:
					_report("Spotify capture toggle failed", e)

			_sp_cap_sub = _labelled(
				_row_pre, "Spotify", small_font,
				width_px=_unit_px, height_px=_sub_h3,
				tip="Save Spotify songs automatically for lyrics and vocal removal.",
			)
			_row_pre.add(_sp_cap_sub, padx=8, pady=3)
			_sp_cap_combo = ttk.Combobox(_sp_cap_sub, textvariable=_sp_cap_var, values=["Off", "On"], state="readonly", width=_combo_w, font=small_font)
			_sp_cap_combo.bind("<<ComboboxSelected>>", _on_sp_cap)
			_sp_cap_combo.pack(side="top", fill="x", pady=2)

			try:
				_llm_fix_init = bool(self.player.get_preprocess_llm_asr_correct())
			except Exception:
				_llm_fix_init = True
			_llm_fix_var = tk.StringVar(value="On" if _llm_fix_init else "Off")

			def _on_llm_fix(event=None):
				try:
					enabled = str(_llm_fix_var.get()).strip().lower() == "on"
					self.player.set_preprocess_llm_asr_correct(enabled)
					print(f"Preprocess LLM ASR correction: {_llm_fix_var.get()}")
				except Exception as e:
					_report("Preprocess LLM ASR correction failed", e)

			_llm_fix_sub = _labelled(
				_row_pre, "LLM ASR", small_font,
				width_px=_unit_px, height_px=_sub_h3,
				tip="Use AI to fix automatic lyrics before saving.",
			)
			_row_pre.add(_llm_fix_sub, padx=8, pady=3)
			_llm_fix_combo = ttk.Combobox(_llm_fix_sub, textvariable=_llm_fix_var, values=["Off", "On"], state="readonly", width=_combo_w, font=small_font)
			_llm_fix_combo.bind("<<ComboboxSelected>>", _on_llm_fix)
			_llm_fix_combo.pack(side="top", fill="x", pady=2)

			def _reset_cache():
				def _do():
					try:
						_removed, _failed = self.player.reset_preprocess_cache()
						print(f"Preprocess cache reset: {_removed} entries removed, {_failed} failed", flush=True)
					except Exception as e:
						_report("Reset cache failed", e)

				threading.Thread(target=_do, daemon=True).start()

			b_reset_cache = RoundedButton(_row_pre, text="Reset Cache", command=_reset_cache, font=small_font, width=12.2, padx=6, pady=max(4, int(round(9 * _ui_scale))))
			_style_btn(b_reset_cache)
			_bind_tip(b_reset_cache, "Delete all saved YouTube songs and lyrics.")
			_row_pre.add(b_reset_cache, padx=8, pady=3)

			_leg_head = tk.Label(_row4, text="Legend", font=small_font, fg=_FG_DIM)
			_leg_head.pack(side="left", padx=(0, 4), pady=4)
			_bind_tip(_leg_head, "Bright rows are saved and ready; dark rows are not saved yet.")
			for _leg_text, _leg_bg, _leg_fg, _leg_tip in (
				("YouTube unprocessed", "#4a1824", "#fca5a5", "YouTube song not saved yet; plays in your browser."),
				("YouTube processed", "#dc2626", "#ffffff", "Saved YouTube song; ready with lyrics and vocal removal."),
				("Spotify unprocessed", "#103a2b", "#86efac", "Spotify song not saved yet; plays in the Spotify app."),
				("Spotify processed", "#16a34a", "#ffffff", "Saved Spotify song; ready with lyrics and vocal removal."),
			):
				_leg_lbl = tk.Label(_row4, text=_leg_text, bg=_leg_bg, fg=_leg_fg, font=small_font, padx=8, pady=2)
				_leg_lbl.pack(side="left", padx=3, pady=4)
				_bind_tip(_leg_lbl, _leg_tip)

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

			_lyr_sub = _labelled(
				_row3, "Lyrics", small_font,
				width_px=_unit_px, height_px=_sub_h3,
				tip="Auto picks best. LRC = timed lyrics, CC = video captions, ASR = audio transcript.",
			)
			_row3.add(_lyr_sub, padx=8, pady=3)
			_lyr_combo = ttk.Combobox(_lyr_sub, textvariable=_lyr_var, values=["Auto", "LRC", "CC", "ASR"], state="readonly", width=_combo_w, font=small_font)
			_lyr_combo.bind("<<ComboboxSelected>>", _on_lyr_selected)
			_lyr_combo.pack(side="top", fill="x", pady=2)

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

			_lines_sub = _labelled(
				_row3, "Lines", small_font,
				width_px=_unit_px, height_px=_sub_h3,
				tip="Lyric lines shown on screen at once.",
			)
			_row3.add(_lines_sub, padx=8, pady=3)
			_lines_combo = ttk.Combobox(_lines_sub, textvariable=_lines_var, values=["1", "2", "3"], state="readonly", width=_combo_w, font=small_font)
			_lines_combo.bind("<<ComboboxSelected>>", _on_lines_selected)
			_lines_combo.pack(side="top", fill="x", pady=2)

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

			_rom_sub = _labelled(
				_row3, "Romaji", small_font,
				width_px=_unit_px, height_px=_sub_h3,
				tip="Off hides pronunciation; Above puts it over lyrics; Only shows just the pronunciation.",
			)
			_row3.add(_rom_sub, padx=8, pady=3)
			_rom_combo = ttk.Combobox(_rom_sub, textvariable=_rom_var, values=["Off", "Above", "Only"], state="readonly", width=_combo_w, font=small_font)
			_rom_combo.bind("<<ComboboxSelected>>", _on_rom_selected)
			_rom_combo.pack(side="top", fill="x", pady=2)

			_off_sub = _labelled(
				_row3, "Offset", small_font,
				width_px=_unit_px, height_px=_sub_h3,
				tip="Sync lyrics in 0.5-second steps. Hold - or + to repeat.",
			)
			_row3.add(_off_sub, padx=8, pady=3)
			self._offset_lbl = tk.Label(_off_sub, text="+0.0s", font=small_font, width=6, anchor="center")
			_off_minus = RoundedButton(_off_sub, text="-", font=small_font, width=2, padx=6, pady=max(4, int(round(9 * _ui_scale))))
			_off_plus = RoundedButton(_off_sub, text="+", font=small_font, width=2, padx=6, pady=max(4, int(round(9 * _ui_scale))))
			_style_btn(_off_minus)
			_style_btn(_off_plus)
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
			_bind_tip(_off_minus, "Lyrics 0.5 seconds earlier (hold to repeat).")
			_bind_tip(_off_plus, "Lyrics 0.5 seconds later (hold to repeat).")
			_off_minus.pack(side="left", padx=2, pady=2)
			self._offset_lbl.pack(side="left", padx=2, pady=2)
			_off_plus.pack(side="left", padx=2, pady=2)

			# Subtitle font-size scale (extension size setting mirror).
			try:
				_font_init = float(self.player.get_subtitle_scale())
			except Exception:
				_font_init = 1.0
			_font_sub = _labelled(
				_row3, "Font", small_font,
				width_px=_unit_px, height_px=_sub_h3,
				tip="Change lyric text size. Hold - or + to repeat.",
			)
			_row3.add(_font_sub, padx=8, pady=3)
			self._font_lbl = tk.Label(_font_sub, text=f"{int(round(_font_init * 100))}%", font=small_font, width=6, anchor="center")
			_fs_minus = RoundedButton(_font_sub, text="-", font=small_font, width=2, padx=6, pady=max(4, int(round(9 * _ui_scale))))
			_fs_plus = RoundedButton(_font_sub, text="+", font=small_font, width=2, padx=6, pady=max(4, int(round(9 * _ui_scale))))
			_style_btn(_fs_minus)
			_style_btn(_fs_plus)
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
			_bind_tip(_fs_minus, "Lyric text 10% smaller (hold to repeat).")
			_bind_tip(_fs_plus, "Lyric text 10% bigger (hold to repeat).")
			_fs_minus.pack(side="left", padx=2, pady=2)
			self._font_lbl.pack(side="left", padx=2, pady=2)
			_fs_plus.pack(side="left", padx=2, pady=2)
			for _ in range(2):
				_row3.add(tk.Frame(_row3, width=_unit_px, height=2), padx=8, pady=4, spacer=True)

			# Scrolling table for the rest (Treeview for columns). Reuse
			# the palette _style: creating a fresh ttk.Style() here would
			# reset the theme and wipe the combobox styling above.
			row_h = list_font.metrics("linespace")
			_style.configure("Treeview", font=list_font, rowheight=row_h + 4)

			tree = ttk.Treeview(frame, columns=("idx", "title", "artist", "adder"), show="headings", height=14)
			tree.heading("idx", text="#")
			tree.heading("title", text="Title")
			tree.heading("artist", text="Artist")
			tree.heading("adder", text="Adder")
			# Row colors: YouTube red / Spotify green, with dark = unprocessed
			# and bright = processed/cached.
			# Zebra banding per category (_0 even, _1 odd) under the true
			# 1px row borders drawn by the transparent overlay below.
			_cat_palette = {
				"yt_raw": ("#4a1824", "#36121c", "#fca5a5"),
				"yt_pre": ("#dc2626", "#b91c1c", "#ffffff"),
				"sp_raw": ("#103a2b", "#0b2a1f", "#86efac"),
				"sp_pre": ("#16a34a", "#15803d", "#ffffff"),
			}
			for _cat, (_c_even, _c_odd, _c_fg) in _cat_palette.items():
				tree.tag_configure(f"cat_{_cat}", background=_c_even, foreground=_c_fg)
				tree.tag_configure(f"cat_{_cat}_0", background=_c_even, foreground=_c_fg)
				tree.tag_configure(f"cat_{_cat}_1", background=_c_odd, foreground=_c_fg)
			self._reflow_columns(tree, getattr(self.player, "_show_adder_nextup", False))

			vsb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
			tree.configure(yscrollcommand=vsb.set)
			tree.pack(side="left", fill="both", expand=True)
			vsb.pack(side="right", fill="y")
			self._tree = tree
			frame.bind("<Configure>", lambda e: self._reflow_columns(tree, getattr(self.player, "_show_adder_nextup", False)))

			# Horizontal row borders: Tk Treeview has no native row-border
			# option. A separate top-level overlay window proved invisible
			# on the secondary monitor (color-key transparency), so rows
			# are rendered on a child canvas placed over the tree (same
			# window, guaranteed visible): row backgrounds, texts,
			# selection, and violet lines under every row/heading. Mouse
			# events are forwarded to the tree handlers below.
			self._draw_row_lines = lambda: None
			try:
				_rl_cv = tk.Canvas(frame, highlightthickness=0, bd=0, bg="#10142a")
				_rl_cv.place(x=0, y=0)
				_cat_bg = dict(_cat_palette)

				def _row_colors(iid):
					for _t in tree.item(iid, "tags") or ():
						if _t.startswith("cat_"):
							_base = _t[4:]
							if _base.endswith("_0") or _base.endswith("_1"):
								_base = _base[:-2]
							if _base in _cat_bg:
								_even, _odd, _fgc = _cat_bg[_base]
								return (_odd if _t.endswith("_1") else _even), _fgc
					return "#10142a", "#eef2ff"

				def _row_is_cached(iid):
					for _t in tree.item(iid, "tags") or ():
						if not _t.startswith("cat_"):
							continue
						_base = _t[4:]
						if _base.endswith("_0") or _base.endswith("_1"):
							_base = _base[:-2]
						if _base in ("yt_pre", "sp_pre"):
							return True
					return False

				def _draw_row_lines():
					try:
						_w = tree.winfo_width()
						_h = tree.winfo_height()
						if _w < 10 or _h < 10:
							return
						_rl_cv.place(x=0, y=0, width=_w, height=_h)
						_rl_cv.delete("all")
						self._row_delete_hits = {}
						_hover_iid = getattr(self, "_hover_row_iid", None)
						_hover_cross = getattr(self, "_hover_cross_iid", None)
						_sel = set(tree.selection())
						_first_y = None
						_col_geom = {}
						for _iid in tree.get_children():
							_bb = tree.bbox(_iid)
							if not _bb:
								continue
							if _first_y is None:
								_first_y = _bb[1]
							_x, _y, _rw, _rh = _bb
							_bgc, _fgc = _row_colors(_iid)
							if _iid in _sel:
								_bgc, _fgc = "#db2777", "#ffffff"
							_rl_cv.create_rectangle(0, _y, _w, _y + _rh, fill=_bgc, outline="")
							_vals = tree.item(_iid, "values")
							for _ci, _col in enumerate(tree["displaycolumns"]):
								_cb = tree.bbox(_iid, _col)
								if not _cb:
									continue
								if _col not in _col_geom:
									_col_geom[_col] = (_cb[0], _cb[2])
								if _ci >= len(_vals):
									break
								if _col == "idx":
									_rl_cv.create_text(_cb[0] + _cb[2] - 4, _y + _rh / 2, anchor="e", text=str(_vals[_ci]), font=list_font, fill=_fgc)
								else:
									_rl_cv.create_text(_cb[0] + 4, _y + _rh / 2, anchor="w", text=str(_vals[_ci]), font=list_font, fill=_fgc)
							_rl_cv.create_line(0, _y + _rh - 1, _w, _y + _rh - 1, fill="#a78bfa", width=2)
							if _row_is_cached(_iid):
								_cx = _w - max(14, int(round(18 * _ui_scale)))
								_cy = _y + _rh / 2.0
								_cr = max(7, int(round(9 * _ui_scale)))
								self._row_delete_hits[_iid] = (_cx, _cy, _cr + 2)
								if _hover_iid == _iid:
									_active = _hover_cross == _iid
									_rl_cv.create_oval(
										_cx - _cr, _cy - _cr, _cx + _cr, _cy + _cr,
										fill=("#dc2626" if _active else "#7f1d1d"),
										outline=("#ffffff" if _active else "#fca5a5"), width=1,
									)
									_d = _cr * 0.42
									_rl_cv.create_line(_cx - _d, _cy - _d, _cx + _d, _cy + _d, fill="#ffffff", width=2)
									_rl_cv.create_line(_cx - _d, _cy + _d, _cx + _d, _cy - _d, fill="#ffffff", width=2)
						_hy = _first_y or 28
						_rl_cv.create_rectangle(0, 0, _w, _hy, fill="#221b4d", outline="")
						_rl_cv.create_line(0, _hy - 1, _w, _hy - 1, fill="#a78bfa", width=2)
						_hx = 0
						for _col in tree["displaycolumns"]:
							_gx, _gw = _col_geom.get(_col, (_hx, tree.column(_col, "width")))
							_htxt = {"idx": "#", "title": "Title", "artist": "Artist", "adder": "Adder"}.get(_col, _col)
							if _col == "idx":
								_rl_cv.create_text(_gx + _gw - 4, _hy / 2, anchor="e", text=_htxt, font=("Bahnschrift", max(8, int(round(14 * _ui_scale))), "bold"), fill="#67e8f9")
							else:
								_rl_cv.create_text(_gx + 4, _hy / 2, anchor="w", text=_htxt, font=("Bahnschrift", max(8, int(round(14 * _ui_scale))), "bold"), fill="#67e8f9")
							_hx += _gw
					except Exception:
						pass

				self._draw_row_lines = _draw_row_lines

				def _fwd(e, handler):
					try:
						handler(e)
					finally:
						self.root.after_idle(_draw_row_lines)

				def _on_row_hover(event):
					try:
						_iid = tree.identify_row(event.y)
						_geom = self._row_delete_hits.get(_iid) if _iid else None
						_hit = None
						if _geom:
							_cx, _cy, _rad = _geom
							if abs(event.x - _cx) <= _rad and abs(event.y - _cy) <= _rad:
								_hit = _iid
						_new_hover = _iid if _geom else None
						if (
							getattr(self, "_hover_row_iid", None) != _new_hover
							or getattr(self, "_hover_cross_iid", None) != _hit
						):
							self._hover_row_iid = _new_hover
							self._hover_cross_iid = _hit
							_draw_row_lines()
						_rl_cv.config(cursor="hand2" if _hit else "")
					except Exception:
						pass

				def _on_row_leave(event):
					try:
						if (
							getattr(self, "_hover_row_iid", None) is not None
							or getattr(self, "_hover_cross_iid", None) is not None
						):
							self._hover_row_iid = None
							self._hover_cross_iid = None
							_rl_cv.config(cursor="")
							_draw_row_lines()
					except Exception:
						pass

				_rl_cv.bind("<ButtonPress-1>", lambda e: _on_row_canvas_press(e))
				_rl_cv.bind("<B1-Motion>", lambda e: _fwd(e, _on_tree_motion))
				_rl_cv.bind("<ButtonRelease-1>", lambda e: _fwd(e, _on_tree_button_release))
				_rl_cv.bind("<Double-1>", lambda e: _fwd(e, _on_tree_double_click))
				_rl_cv.bind("<Motion>", _on_row_hover)
				_rl_cv.bind("<Leave>", _on_row_leave)
				_rl_cv.bind("<MouseWheel>", lambda e: (tree.yview_scroll(int(-e.delta / 120) if e.delta else 0, "units"), self.root.after_idle(_draw_row_lines)))
				_draw_row_lines()

				def _yview_cmd(*a):
					tree.yview(*a)
					self.root.after_idle(_draw_row_lines)

				vsb.config(command=_yview_cmd)
				tree.bind("<MouseWheel>", lambda e: self.root.after_idle(_draw_row_lines), add="+")
				tree.bind("<Configure>", lambda e: self.root.after_idle(_draw_row_lines), add="+")
			except Exception:
				pass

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

			def _delete_cached_row(iid):
				try:
					track = getattr(self, "_tree_row_tracks", {}).get(iid)
					if track is None:
						try:
							idx = int(iid) - 1
							snap = getattr(self, "_last_snapshot", []) or []
							if 0 <= idx < len(snap):
								track = snap[idx]
						except Exception:
							track = None
					if track is None:
						return
					key = (
						getattr(track, "platform", ""),
						getattr(track, "url", "") or getattr(track, "title", ""),
					)
					busy = getattr(self, "_cache_delete_busy", None)
					if busy is None:
						busy = set()
						self._cache_delete_busy = busy
					if key in busy:
						return
					busy.add(key)
					title = getattr(track, "title", "") or ""
					def _do():
						try:
							r, f = self.player.delete_track_cache(track)
							print(f"Deleted cache for '{title}': {r} removed, {f} failed", flush=True)
						except Exception as e:
							_report("Delete track cache failed", e)
						finally:
							busy.discard(key)
							try:
								self.player.update_menu_file()
							except Exception:
								pass
					threading.Thread(target=_do, daemon=True).start()
				except Exception as e:
					_report("Delete track cache failed", e)

			def _on_row_canvas_press(event):
				try:
					iid = tree.identify_row(event.y)
					if iid:
						geom = getattr(self, "_row_delete_hits", {}).get(iid)
						if geom:
							cx, cy, rad = geom
							if abs(event.x - cx) <= rad and abs(event.y - cy) <= rad:
								self._dragging = False
								self._drag_iid = None
								self._suppress_tree_double_until = time.time() + 0.5
								_delete_cached_row(iid)
								self._hover_row_iid = None
								self._hover_cross_iid = None
								try:
									_rl_cv.config(cursor="")
								except Exception:
									pass
								self.root.after_idle(self._draw_row_lines)
								return
					tree.focus_set()
					_fwd(event, _on_tree_button_press)
				except Exception as e:
					_report("Tree row press handler failed", e)

			def _on_tree_double_click(event):
				# Move the clicked track to the front: it becomes the next
				# track to play (does not interrupt the current one).
				try:
					if time.time() < getattr(self, "_suppress_tree_double_until", 0.0):
						return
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

			# Spotify background recording progress strip (green).
			_sp_prog_canvas = tk.Canvas(frame, height=12, highlightthickness=0, bd=0, bg=frame.cget("bg"))
			self._sp_prog_canvas = _sp_prog_canvas
			self._sp_prog_y = 0

			def _fwd_sp_prog(event, handler):
				handler(types.SimpleNamespace(y=event.y + getattr(self, "_sp_prog_y", 0)))

			_sp_prog_canvas.bind("<ButtonPress-1>", lambda e: _fwd_sp_prog(e, _on_tree_button_press))
			_sp_prog_canvas.bind("<B1-Motion>", lambda e: _fwd_sp_prog(e, _on_tree_motion))
			_sp_prog_canvas.bind("<ButtonRelease-1>", lambda e: _fwd_sp_prog(e, _on_tree_button_release))
			_sp_prog_canvas.bind("<Double-1>", lambda e: _fwd_sp_prog(e, _on_tree_double_click))
			_sp_prog_canvas.place_forget()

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
					_prog_canvas.create_rectangle(0, 0, _width, 12, fill="#2a1e4a", outline="")
					_bw = max(0, min(_width, int(_width * frac)))
					if _bw > 0:
						_prog_canvas.create_rectangle(0, 0, _bw, 12, fill="#22d3ee", outline="")
					_prog_canvas.create_text(
						_width - 4, 6, anchor="e",
						font=("Bahnschrift", max(8, int(round(10 * _ui_scale))), "bold"), fill="#dbe7f7",
						text=f"{stage} {int(frac * 100)}%",
					)
				except Exception:
					pass

			def _draw_spotify_progress_overlay():
				try:
					prog = self.player.spotify_capture_progress()
					if not prog:
						_sp_prog_canvas.place_forget()
						return
					sid, stage, frac = prog
					snap = getattr(self, "_last_snapshot", []) or []
					iid = None
					for _i, _t in enumerate(snap, start=1):
						if getattr(_t, "platform", None) != "spotify":
							continue
						_tsid = spotify_track_id(
							getattr(_t, "uri", None) or getattr(_t, "url", "") or ""
						)
						if _tsid and _tsid == sid:
							iid = str(_i)
							break
					if iid is None:
						_sp_prog_canvas.place_forget()
						return
					bb = tree.bbox(iid)
					if not bb:
						_sp_prog_canvas.place_forget()
						return
					_x, _y, _w, _h = bb
					self._sp_prog_y = _y
					_width = max(1, tree.winfo_width())
					_sp_prog_canvas.place(x=0, y=_y, width=_width, height=12)
					_sp_prog_canvas.delete("all")
					_sp_prog_canvas.create_rectangle(0, 0, _width, 12, fill="#2a1e4a", outline="")
					if frac is None:
						_bw = _width
						_txt = str(stage)
					else:
						_f = max(0.0, min(1.0, float(frac)))
						_bw = max(0, min(_width, int(_width * _f)))
						_txt = f"{stage} {int(_f * 100)}%"
					if _bw > 0:
						_sp_prog_canvas.create_rectangle(0, 0, _bw, 12, fill="#22c55e", outline="")
					_sp_prog_canvas.create_text(
						_width - 4, 6, anchor="e",
						font=("Bahnschrift", max(8, int(round(10 * _ui_scale))), "bold"), fill="#f0fdf4",
						text=_txt,
					)
				except Exception:
					pass

			def _sync_now_playing():
				try:
					lbl = getattr(self, "_np_lbl", None)
					if lbl is None:
						return
					try:
						info = self.player.current_playing_info()
					except Exception:
						info = None
					if info:
						title = (info.get("title") or "")[:40]
						artist = (info.get("artist") or "")[:28]
						txt = f"Now Playing: {title}"
						if artist:
							txt += f" — {artist}"
					else:
						txt = "Now Playing: (nothing)"
					if getattr(self, "_np_last_text", None) == txt:
						return
					self._np_last_text = txt
					lbl.config(state="normal")
					lbl.delete("1.0", "end")
					lbl.insert("1.0", txt)
					lbl.tag_add("ctr", "1.0", "end")
					if txt.startswith("Now Playing:"):
						lbl.tag_add("nowpre", "1.0", "1.12")
					lbl.config(state="disabled")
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
					_sync_now_playing()
					_sync_offset_label()
					_draw_progress_overlay()
					_draw_spotify_progress_overlay()
					self.root.after(120, self._draw_row_lines)
					self.root.after(1000, refresh_loop)
				except Exception as e:
					_report("Refresh loop failed", e)

			def _progress_tick():
				if not self._running.is_set():
					return
				try:
					_sync_now_playing()
					_draw_progress_overlay()
					_draw_spotify_progress_overlay()
				except Exception:
					pass
				if self._running.is_set():
					self.root.after(150, _progress_tick)

			with self.player._playlist_lock:
				q = list(self.player._queue)
			self.schedule_update(q)

			self.root.protocol("WM_DELETE_WINDOW", self.stop)
			self.root.after(150, self._draw_row_lines)
			self.root.after(150, _progress_tick)
			self.root.after(1000, refresh_loop)
			self.root.mainloop()
		except Exception as e:
			print(f"[Menu] UI thread crashed: {e}")
			return
