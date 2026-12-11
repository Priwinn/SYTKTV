# SYTKTV Lyrics (YouTube extension)

A small MV3 Chrome extension that shows time-synced lyrics over the YouTube
player (inside `#movie_player`, so they stay visible in fullscreen).

Lyrics come from Musixmatch first (guest-token flow via `token.get`, refreshed
on 401 — the same approach as Spicetify Lyrics Plus forks), with LRCLIB as an
automatic fallback. Sync follows the `<video>` element's own clock, so pauses
and seeks stay accurate. No account or configuration needed.

## Install

1. Open `chrome://extensions` in Chrome (or any Chromium browser).
2. Enable **Developer mode** (top right).
3. Click **Load unpacked** and select this `extension/` folder.
4. Open any YouTube music video — lyrics appear at the bottom of the player
   when a match is found.

## Settings (toolbar popup)

Click the SYTKTV Lyrics toolbar icon while a YouTube tab is active:

- **Show lyrics** — master on/off (the × on the overlay does the same)
- **Lines shown** — 1, 2 (current + next), or 3 (prev + current + next)
- **Size** — Tiny → Maximum font scaling
- **Auto-scroll plain lyrics** — advance unsynced lyrics proportionally
- **Global offset** — ±10s slider (positive = lyrics later), all videos
- **This video offset** — ±500ms buttons per video, stored per video ID

Settings apply live to open YouTube tabs, no reload needed.

Hover controls above the lyrics (same settings, in-player): hide (×, this
video only — a "♪ Lyrics" pill brings it back), lines mode, font size,
±250ms offset for this video, and the plain-lyrics auto-scroll toggle.

## Notes

- YouTube only for now (YouTube Music/Spotify not covered).
- Matching uses the watch-page title + channel + video duration, so unusual
  video titles may occasionally match nothing or the wrong version.
- The Musixmatch guest token is cached in extension storage and re-minted on
  401 (throttled); if Musixmatch rate-limits it, LRCLIB still covers most tracks.
