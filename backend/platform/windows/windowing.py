"""Windows window-focus and Spotify desktop playback helpers."""

from __future__ import annotations

import os
import subprocess


def _foreground_window():
    try:
        import win32gui

        return win32gui.GetForegroundWindow()
    except Exception:
        return None


def _is_spotify_window(hwnd) -> bool:
    """True when hwnd belongs to Spotify.exe (Windows)."""
    if not hwnd:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        import win32process

        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if not pid:
            return False
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [
            wintypes.DWORD, wintypes.BOOL, wintypes.DWORD,
        ]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        k32.CloseHandle.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = k32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(buf))
            if not k32.QueryFullProcessImageNameW(
                handle, 0, buf, ctypes.byref(size)
            ):
                return False
            return os.path.basename(buf.value).lower() == "spotify.exe"
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return False


def _restore_foreground(hwnd) -> None:
    """Return focus to hwnd only if Spotify itself grabbed the foreground.
    Never steal focus from a window the user switched to (e.g. while typing
    in the Next Up Advanced fields during background capture)."""
    if not hwnd:
        return
    try:
        import win32gui

        if not win32gui.IsWindow(hwnd):
            return
        current = win32gui.GetForegroundWindow()
        if current == hwnd:
            return
        if current and not _is_spotify_window(current):
            return
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass


def _spotify_window_handles() -> list:
    """Visible top-level windows belonging to Spotify.exe (Windows)."""
    try:
        import win32gui
        import win32process

        pids: set[int] = set()
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq Spotify.exe", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=5,
        ).stdout
        for line in out.splitlines():
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) >= 2 and parts[0].lower() == "spotify.exe":
                try:
                    pids.add(int(parts[1]))
                except Exception:
                    pass
        if not pids:
            return []
        wins_visible: list = []
        wins_hidden: list = []

        def _cb(hwnd, _):
            try:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                if pid in pids:
                    title = (win32gui.GetWindowText(hwnd) or "").strip()
                    if title:
                        if win32gui.IsWindowVisible(hwnd):
                            wins_visible.append(hwnd)
                        else:
                            wins_hidden.append(hwnd)
            except Exception:
                pass

        win32gui.EnumWindows(_cb, None)
        return wins_visible + wins_hidden
    except Exception:
        return []


def _pause_spotify_playback() -> bool:
    """Pause the desktop Spotify player via WM_APPCOMMAND media play/pause
    targeted at its own window (does not touch other apps/media)."""
    try:
        import win32gui

        for hwnd in _spotify_window_handles():
            win32gui.PostMessage(hwnd, 0x0319, 0, 14 << 16)
            return True
    except Exception:
        pass
    return False


def _start_spotify_uri(uri: str) -> bool:
    """Open/play a Spotify URI in the desktop app without a browser tab."""
    try:
        os.startfile(uri)
        return True
    except Exception:
        return False
