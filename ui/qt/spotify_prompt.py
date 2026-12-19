"""Startup prompt asking whether to launch desktop Spotify."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

_STARTUP_APP = None


def ensure_qt_application() -> QApplication:
    """Create (and keep alive) the Qt application for startup prompts."""
    global _STARTUP_APP
    app = QApplication.instance()
    if app is None:
        _STARTUP_APP = app = QApplication(["sytktv"])
    try:
        # The prompt closes before the main window exists; don't let that
        # trigger application shutdown.
        app.setQuitOnLastWindowClosed(False)
    except Exception:
        pass
    return app


def build_spotify_launch_prompt(parent=None):
    box = QMessageBox(parent)
    box.setWindowTitle("Spotify is not running")
    box.setIcon(QMessageBox.Question)
    box.setText("Spotify is not running.")
    box.setInformativeText(
        "Launch Spotify now?\n\n"
        "If you skip launching it, unprocessed Spotify tracks will be left "
        "out of the queue; only already-processed Spotify tracks can play."
    )
    launch_btn = box.addButton("Launch Spotify", QMessageBox.AcceptRole)
    skip_btn = box.addButton("Not now", QMessageBox.RejectRole)
    box.setDefaultButton(launch_btn)
    box.setEscapeButton(skip_btn)
    try:
        box.setWindowFlag(Qt.WindowStaysOnTopHint, True)
    except Exception:
        pass
    return box, launch_btn


def ask_launch_spotify(parent=None) -> bool:
    """Show the startup popup; True means the user wants Spotify launched."""
    ensure_qt_application()
    box, launch_btn = build_spotify_launch_prompt(parent)
    box.exec()
    return box.clickedButton() is launch_btn
