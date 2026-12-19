"""yt-dlp video download and metadata/duration helpers."""

import os
import shutil

from . import common


def _apply_download_info(track, info):
    """Copy duration/description/dimensions returned by yt-dlp onto track."""
    if getattr(track, "duration", None) is None and info and info.get("duration"):
        try:
            track.duration = float(info["duration"])
        except Exception:
            pass
    if info and info.get("description"):
        try:
            track._yt_description = str(info["description"])[:1500]
        except Exception:
            pass
    if info and info.get("width") and info.get("height"):
        try:
            track._yt_width = int(info["width"])
            track._yt_height = int(info["height"])
        except Exception:
            pass


class DownloadMixin:
    """yt-dlp download method mixed into PreprocessManager."""

    def _download(self, track, tmp, vid=None):
        import yt_dlp

        def _hook(d):
            if vid and d.get("status") == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate")
                if total:
                    frac = 0.05 + 0.35 * (d.get("downloaded_bytes", 0) / total)
                    self._set_progress(vid, "Downloading", frac)

        f = common.facade()
        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        opts = {
            "format": (
                f"bv*[height<={self.height}]+ba/"
                f"bv*[height<={self.height}]+ba/best[height<={self.height}]"
            ),
            "merge_output_format": "mp4",
            "outtmpl": os.path.join(tmp, "video.%(ext)s"),
            "postprocessors": [{
                "key": "FFmpegVideoRemuxer",
                "preferedformat": "mp4",
            }],
            "ffmpeg_location": os.path.dirname(ffmpeg),
            "quiet": True,
            "no_warnings": True,
            "js_runtimes": (
                {"deno": {"path": f._find_deno()}} if f._find_deno() else {"deno": {}}
            ),
            "remote_components": {"ejs:github"},
            "progress_hooks": [_hook],
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(track.url, download=True)
        _apply_download_info(track, info)
        video = os.path.join(tmp, "video.mp4")
        if not (os.path.exists(video) and os.path.getsize(video) > 0):
            raise RuntimeError("download produced no video.mp4")
