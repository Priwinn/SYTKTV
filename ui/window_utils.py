"""Window placement and QR helpers for the Tk Next Up window."""

import ctypes
import sys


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


def _make_qr_images(items, target_px=540):
	"""items: [(name, url)] -> [(name, PIL.Image)] all exactly the same
	square pixel size: box size derived from the largest QR's module
	count, smaller codes centered on white padding (modules stay
	uniform, unlike resampling)."""
	import qrcode
	from PIL import Image

	raw = []
	for name, url in items:
		qr = qrcode.QRCode(version=1, border=2)
		qr.add_data(url)
		qr.make(fit=True)
		qr.box_size = 1
		img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
		raw.append((name, url, img.size[0]))
	if not raw:
		return []
	common = max(mods for _n, _u, mods in raw)
	box = max(1, target_px // common)
	size = common * box
	out = []
	for name, url, _mods in raw:
		qr = qrcode.QRCode(version=1, border=2)
		qr.add_data(url)
		qr.make(fit=True)
		qr.box_size = box
		img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
		canvas = Image.new("RGB", (size, size), "white")
		canvas.paste(img, ((size - img.size[0]) // 2, (size - img.size[1]) // 2))
		out.append((name, canvas))
	return out
