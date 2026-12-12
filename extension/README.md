# SYTKTV Lyrics (YouTube extension)

A small MV3 Chrome extension that shows time-synced lyrics over the YouTube
player (inside `#movie_player`, so they stay visible in fullscreen).

Lyrics come from YouTube CC (manual first, ASR last) and LRCLIB (line-synced
and word-synced records), with optional LLM title parsing. Sync follows the
`<video>` element's own clock, so pauses and seeks stay accurate. No account
or configuration needed. See the main README for setup (including the
Chrome local-network permission the extension needs to talk to the app).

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
- **Global offset** — wide-range slider (positive = lyrics later), all videos
- **This video offset** — ±500ms buttons per video (hold to repeat), stored per video ID
- **Karaoke highlight** — progress wipe on the current line
- **Source / AI parse** — lyrics source plus optional LLM title parsing

Settings apply live to open YouTube tabs, no reload needed.

Hover controls below the lyrics (same settings, in-player): hide (×, this
video only — a "♪ Lyrics" pill brings it back), per-video source dropdown
(Auto / LRC synced / CC language), lines mode, font size, ±250ms offset for
this video (hold to repeat), plain-lyrics auto-scroll, and highlight toggle.

## Notes

- YouTube only for now (YouTube Music/Spotify not covered).
- Matching uses the watch-page title + channel + video duration, so unusual
  video titles may occasionally match nothing or the wrong version.
