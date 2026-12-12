"""Random Playlist Player launcher."""

import io
import os
import threading
from contextlib import redirect_stdout

import qrcode
from dotenv import load_dotenv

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


def main():
    """Main entry point."""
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

    # Initialize player through backend module boundary
    player = PlayerCore()
    # Preload the Demucs separator in the background (VR buttons activate instantly)
    try:
        player.prewarm_demucs_model()
    except Exception:
        pass
    player.load_playlists(youtube_url, spotify_url, spotify_client_id, spotify_client_secret)

    if not player.all_tracks:
        print("\n❌ No tracks loaded. Please check your playlist URLs.")
        return

    # Start auto-refresh
    player.start_auto_refresh()
    # Start Next Up GUI (replaces next_up.txt)
    try:
        player.start_menu_window()
    except Exception:
        pass

    # Generate QR codes once; the URLs do not change during the session
    spotify_lines = get_qr_lines(spotify_url) if spotify_url else []
    youtube_lines = get_qr_lines(youtube_url) if youtube_url else []
    print_qr_codes(spotify_lines, youtube_lines)

    # No interactive CLI: the Next Up GUI drives playback from here.
    # Block until Ctrl+C (GUI Quit exits the process directly).
    print("\n🎶 SYTKTV running — use the Next Up window for controls. Ctrl+C to quit.")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        player.stop_current(wait_after=False)
        try:
            player.shutdown()  # stops mpv player + preprocess worker/POT server
        except Exception:
            pass
        player.stop_auto_refresh()
        try:
            player.stop_menu_window()
        except Exception:
            pass
        print("\n👋 Goodbye!")


if __name__ == "__main__":
    main()
