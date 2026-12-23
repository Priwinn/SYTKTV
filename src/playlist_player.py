"""Random Playlist Player launcher."""

import io
import os
from contextlib import redirect_stdout

import qrcode
from dotenv import load_dotenv

from backend.platform.console import make_output_safe
from backend.player_core_desktop import RandomPlayer as PlayerCore

# Load environment variables
load_dotenv()


def get_qr_lines(url: str) -> list[str]:
    """Generate QR code ASCII lines for a URL."""
    qr = qrcode.QRCode(version=1, box_size=1, border=1)
    qr.add_data(url)
    qr.make(fit=True)
    f = io.StringIO()
    with redirect_stdout(f):
        qr.print_ascii()
    ascii_str = f.getvalue()
    lines = ascii_str.split("\n")
    return lines


def print_qr_codes(spotify_lines: list[str], youtube_lines: list[str]) -> None:
    """Print pre-generated QR lines side by side (or whichever exist)."""
    if spotify_lines and youtube_lines:
        print("\n📱 Spotify Playlist QR Code    📱 YouTube Playlist QR Code")
        for i in range(max(len(spotify_lines), len(youtube_lines))):
            s_line = spotify_lines[i] if i < len(spotify_lines) else ""
            y_line = youtube_lines[i] if i < len(youtube_lines) else ""
            print(f"{s_line}    {y_line}")
    elif spotify_lines:
        print("\n📱 Spotify Playlist QR Code:")
        for line in spotify_lines:
            print(line)
    elif youtube_lines:
        print("\n📱 YouTube Playlist QR Code:")
        for line in youtube_lines:
            print(line)


def prepare_spotify_desktop(spotify_url: str) -> bool:
    """Check Spotify on startup and prompt to launch it if it is not running.

    Returns True when desktop Spotify can be used for unprocessed tracks.
    """
    if not spotify_url:
        return True
    try:
        from backend.services.spotify.launcher import (
            ensure_spotify_running,
            is_spotify_running,
        )

        if is_spotify_running():
            return True
        from ui.qt.spotify_prompt import ask_launch_spotify

        if not ask_launch_spotify():
            print(
                "Spotify was not launched; unprocessed Spotify tracks will be "
                "filtered out of the queue."
            )
            return False
        if ensure_spotify_running():
            print("Spotify launched.")
            return True
        print(
            "Spotify did not start; unprocessed Spotify tracks will be "
            "filtered out of the queue."
        )
        return False
    except Exception as e:
        print(f"Spotify startup check failed: {e}")
        try:
            return bool(is_spotify_running())
        except Exception:
            return False


def main():
    """Main entry point."""
    make_output_safe()
    print("=" * 50)
    print("🎶 Random Playlist Player")
    print("   YouTube + Spotify Edition")
    print("=" * 50)

    # Get configuration from environment or prompt user
    youtube_url = os.getenv("YOUTUBE_PLAYLIST_URL", "")
    spotify_url = os.getenv("SPOTIFY_PLAYLIST_URL", "")
    spotify_client_id = os.getenv("SPOTIPY_CLIENT_ID", "")
    spotify_client_secret = os.getenv("SPOTIPY_CLIENT_SECRET", "")

    # Configuration comes from .env only (no interactive prompts)
    if not youtube_url:
        print("\n⚠️  YOUTUBE_PLAYLIST_URL is not set in .env — YouTube tracks unavailable.")
    if spotify_url and not spotify_client_id:
        print("\n⚠️  Spotify requires API credentials (SPOTIPY_CLIENT_ID/SECRET in .env).")
        print("   Get them from: https://developer.spotify.com/dashboard")

    if not youtube_url and not spotify_url:
        print("\n❌ No playlist URLs configured. Set YOUTUBE_PLAYLIST_URL / SPOTIFY_PLAYLIST_URL in .env. Exiting.")
        return

    # Check desktop Spotify before loading playlists so unprocessed Spotify
    # tracks can be filtered from the queue when it is not available.
    spotify_available = prepare_spotify_desktop(spotify_url)

    # Initialize player through backend module boundary
    player = PlayerCore()
    try:
        player.set_spotify_available(spotify_available)
    except Exception:
        pass
    # The live karaoke separator is loaded lazily only when live VR
    # separation actually starts (VR ON on unprocessed playback).
    try:
        player.load_playlists(youtube_url, spotify_url, spotify_client_id, spotify_client_secret)
    except Exception as e:
        print(f"Playlist load failed: {e}")

    if not player.all_tracks:
        print(
            "\n⚠️  No tracks loaded yet (network down or wrong playlist URLs?). "
            f"Retrying every {player.refresh_interval}s; the queue fills when it works."
        )

    # Start auto-refresh
    player.start_auto_refresh()
    # Start the PySide6 Next Up window
    player.start_menu_window()

    # Generate QR codes once; the URLs do not change during the session
    spotify_lines = get_qr_lines(spotify_url) if spotify_url else []
    youtube_lines = get_qr_lines(youtube_url) if youtube_url else []
    print_qr_codes(spotify_lines, youtube_lines)

    # No interactive CLI: the Next Up GUI drives playback from here.
    print("\n🎶 SYTKTV running — use the Next Up window for controls. Ctrl+C to quit.")
    try:
        player.run_menu_window_event_loop()
    except KeyboardInterrupt:
        pass
    player.close_app()  # idempotent: the window may already have done it
    try:
        player.stop_menu_window()
    except Exception:
        pass
    print("\n👋 Goodbye!")


if __name__ == "__main__":
    main()
