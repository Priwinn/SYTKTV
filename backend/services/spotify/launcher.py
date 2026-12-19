"""Detect and launch the desktop Spotify application."""

from __future__ import annotations

import os
import shutil
import subprocess
import time

SPOTIFY_PROCESS = "Spotify.exe"
DEFAULT_WAIT_TIMEOUT = 12.0


def _tasklist_creationflags() -> int:
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) if os.name == "nt" else 0


def is_spotify_running() -> bool:
    """True if a desktop Spotify process is currently running."""
    if os.name == "nt":
        try:
            result = subprocess.run(
                [
                    "tasklist", "/FI", f"IMAGENAME eq {SPOTIFY_PROCESS}",
                    "/FO", "CSV", "/NH",
                ],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=_tasklist_creationflags(),
            )
            stdout = result.stdout or ""
            for line in stdout.splitlines():
                parts = [p.strip().strip('"') for p in line.split('","')]
                if parts and parts[0].lower() == SPOTIFY_PROCESS.lower():
                    return True
            return False
        except Exception:
            return False
    try:
        result = subprocess.run(
            ["pgrep", "-x", "Spotify"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
        )
        return result.returncode == 0
    except Exception:
        return False


def find_spotify_executable() -> str | None:
    """Locate the installed desktop Spotify executable, if available."""
    candidates = []
    env_path = os.getenv("SYTKTV_SPOTIFY_EXE", "").strip()
    if env_path:
        candidates.append(env_path)
    appdata = os.getenv("APPDATA", "").strip()
    if appdata:
        candidates.append(os.path.join(appdata, "Spotify", "Spotify.exe"))
    localappdata = os.getenv("LOCALAPPDATA", "").strip()
    if localappdata:
        candidates.append(
            os.path.join(localappdata, "Microsoft", "WindowsApps", "Spotify.exe")
        )
    for name in (SPOTIFY_PROCESS, "spotify"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    for path in candidates:
        try:
            if path and os.path.isfile(path):
                return path
        except Exception:
            continue
    return None


def launch_spotify() -> bool:
    """Start desktop Spotify without waiting for it to become ready."""
    exe = find_spotify_executable()
    if exe:
        try:
            flags = 0
            if os.name == "nt":
                flags = int(getattr(subprocess, "DETACHED_PROCESS", 0)) | int(
                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                )
            subprocess.Popen(
                [exe],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=flags,
            )
            return True
        except Exception:
            pass
    if os.name == "nt":
        try:
            os.startfile("spotify:")
            return True
        except Exception:
            return False
    return False


def wait_for_spotify_running(timeout: float = DEFAULT_WAIT_TIMEOUT,
                             poll: float = 0.4) -> bool:
    """Poll until Spotify.exe is visible in the process list."""
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        if is_spotify_running():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(max(0.05, float(poll)))


def ensure_spotify_running(timeout: float = DEFAULT_WAIT_TIMEOUT) -> bool:
    """Return True if Spotify is running, launching it if needed."""
    if is_spotify_running():
        return True
    if not launch_spotify():
        return False
    return wait_for_spotify_running(timeout=timeout)
