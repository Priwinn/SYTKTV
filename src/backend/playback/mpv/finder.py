"""Locate a local mpv binary."""

import os
import shutil


def find_mpv():
    """Locate mpv.exe (PATH, then standard install dirs). None if absent."""
    w = shutil.which("mpv")
    if w:
        return w
    for cand in (
        r"C:\Program Files\MPV Player\mpv.exe",
        r"C:\Program Files (x86)\MPV Player\mpv.exe",
    ):
        if os.path.exists(cand):
            return cand
    return None
