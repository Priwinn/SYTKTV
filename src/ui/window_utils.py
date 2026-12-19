"""Shared QR, brand icon and queue-order helpers for the Qt Next Up window."""


def _make_brand_icon(brand, size=32):
	"""Render a small YouTube or Spotify brand-style icon as a PIL image."""
	from PIL import Image, ImageDraw

	px = max(12, int(size))
	s = px * 4
	img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
	d = ImageDraw.Draw(img)
	key = str(brand or "").strip().lower()
	if key.startswith("you"):
		pad_x = int(round(0.04 * s))
		top = int(round(0.18 * s))
		bottom = int(round(0.82 * s))
		rad = max(2, int(round(0.24 * (bottom - top))))
		d.rounded_rectangle(
			(pad_x, top, s - pad_x, bottom),
			radius=rad, fill=(255, 0, 0, 255),
		)
		cx = s * 0.5
		cy = (top + bottom) * 0.5
		tri_h = (bottom - top) * 0.42
		tri_w = tri_h * 0.86
		d.polygon(
			[
				(cx - tri_w * 0.34, cy - tri_h * 0.5),
				(cx - tri_w * 0.34, cy + tri_h * 0.5),
				(cx + tri_w * 0.66, cy),
			],
			fill=(255, 255, 255, 255),
		)
	elif key.startswith("spo"):
		d.ellipse((0, 0, s - 1, s - 1), fill=(29, 185, 84, 255))

		def _curve(x1, x2, y, rise, width):
			pts = []
			for i in range(25):
				t = i / 24.0
				xx = x1 + (x2 - x1) * t
				yy = y - rise * (1.0 - (2.0 * t - 1.0) ** 2)
				pts.append((xx, yy))
			w = max(1, int(round(width)))
			d.line(pts, fill=(0, 0, 0, 255), width=w, joint="curve")
			r = w / 2.0
			for ex, ey in (pts[0], pts[-1]):
				d.ellipse((ex - r, ey - r, ex + r, ey + r), fill=(0, 0, 0, 255))

		_curve(s * 0.23, s * 0.77, s * 0.39, s * 0.065, s * 0.085)
		_curve(s * 0.28, s * 0.72, s * 0.55, s * 0.055, s * 0.072)
		_curve(s * 0.34, s * 0.66, s * 0.70, s * 0.045, s * 0.060)
	else:
		d.ellipse((0, 0, s - 1, s - 1), fill=(100, 116, 139, 255))
	resample = getattr(Image, "Resampling", Image).LANCZOS
	return img.resize((px, px), resample)


def _make_qr_images(items, target_px=220):
	"""items: [(name, url)] -> [(name, PIL.Image)] all exactly the same
	square pixel size. Both QR codes use the same QR version/module grid
	(so neither code gets extra white margins) and crisp integer modules."""
	import qrcode
	from PIL import Image

	items = [(name, url) for name, url in items if url]
	if not items:
		return []
	common_version = 1
	for _name, url in items:
		qr = qrcode.QRCode(version=None, border=2)
		qr.add_data(url)
		qr.make(fit=True)
		common_version = max(common_version, int(qr.version or 1))
	raw = []
	for name, url in items:
		qr = qrcode.QRCode(version=common_version, border=2)
		qr.add_data(url)
		qr.make(fit=False)
		qr.box_size = 1
		img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
		raw.append((name, url, img.size[0]))
	common = max(mods for _n, _u, mods in raw)
	box = max(1, int(target_px) // common)
	size = common * box
	out = []
	for name, url, _mods in raw:
		qr = qrcode.QRCode(version=common_version, border=2)
		qr.add_data(url)
		qr.make(fit=False)
		qr.box_size = box
		img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
		if img.size[0] == size:
			canvas = img
		else:
			canvas = Image.new("RGB", (size, size), "white")
			canvas.paste(img, ((size - img.size[0]) // 2, (size - img.size[1]) // 2))
		out.append((name, canvas))
	return out


def _latest_queue_tracks(queue_snapshot, limit=3):
	"""Return up to `limit` tracks most recently added to the queue.

	Uses each track's monotonic queue-addition order rather than its
	current position in the queue, so tier reordering/shuffling and
	playback moves do not make older tracks look newly added.
	"""
	tracks = list(queue_snapshot or [])
	try:
		limit = max(0, int(limit))
	except Exception:
		limit = 3
	if limit <= 0 or not tracks:
		return []

	def _key(pair):
		idx, track = pair
		raw = getattr(track, "queue_added_seq", None)
		try:
			seq = int(raw) if raw is not None else -1
		except Exception:
			seq = -1
		return (seq, idx)

	ranked = sorted(enumerate(tracks), key=_key, reverse=True)
	return [track for _idx, track in ranked[:limit]]
