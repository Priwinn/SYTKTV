# SYTKTV Lyrics (YouTube extension)

A small MV3 Chrome extension that shows time-synced lyrics over the YouTube
player (inside `#movie_player`, so they stay visible in fullscreen).

Lyrics come from YouTube CC (manual first, ASR last) and LRCLIB (line-synced
and word-synced records), with optional LLM title parsing. The **Gemini
download + Transcribe** source downloads the video's audio, requests Gemini
Transcribe 1 with word timestamps and speaker diarization, and (when
**LLM-correct Gemini Transcribe** is enabled, default) runs a second Gemini
call to correct misheard words/line grouping while preserving speaker labels,
guessed speaker genders and timestamps. Diarized lines are coloured per
speaker, and simultaneous lines are shown in separate lanes. Sync follows the
`<video>` element's own clock, so pauses and seeks stay accurate. No account
or configuration needed beyond the Google API key for the Gemini source.

The extension is also how the SYTKTV app plays songs in the browser: without
it, songs that are not cached are skipped. See the main README for setup.

## App playback

While a YouTube tab is open, the background worker asks the app
(`127.0.0.1:8765`) for commands. It works with lyrics switched off, and does
nothing visible when the app is not running.

- Songs play in one tab that the app opened; other tabs are never navigated,
  paused or closed.
- The video fills the window and the window goes full screen. **Esc** leaves
  that for the current song. The previous window state returns when the app
  closes the tab.
- Ads are not reported as the song ending; videos that cannot play are skipped.
- If the browser blocks autoplay, the app's Next Up window asks you to click the
  video once.
- Closing the song tab, or going elsewhere in it, moves the app to the next
  song and leaves the tab alone from then on.

## Install

1. Open `chrome://extensions` in Chrome (or any Chromium browser) — for app
   playback, your default browser.
2. Enable **Developer mode** (top right).
3. Click **Load unpacked** and select this `extension/` folder.
4. Open any YouTube music video. The lyrics overlay starts **disabled** — open the
   popup and tick **Show lyrics** (display only) or **Gemini services
   (start / finish)** (which also enables the overlay and starts Gemini
   parsing/transcription services) to begin.

After updating the files, click the extension's reload button on
`chrome://extensions` and close (or reload) open YouTube tabs.

## Settings (toolbar popup)

Click the SYTKTV Lyrics toolbar icon while a YouTube tab is active:

- **Show lyrics** — master display on/off, default **off** (the × on the
  overlay hides it for the current video only). Turning it off also finishes
  active Gemini jobs and pauses CC retries. App playback is not affected.
- **Gemini services (start / finish)** — default **off**. Turning it on
  starts the on-demand Gemini services for the current tab (title parsing and
  Gemini download + Transcribe/correction; also enables Show lyrics if it was
  off). Turning it off finishes/aborts active Gemini downloads, transcription
  and correction, and prevents new Gemini calls; cached Gemini lyrics can
  still be shown and non-Gemini sources still work.
- **Lines shown** — 1, 2 (current + next), or 3 (prev + current + next)
- **Size** — Tiny → Maximum font scaling
- **Auto-scroll plain lyrics** — advance unsynced lyrics proportionally
- **Global offset** — wide-range slider (positive = lyrics later), all videos
- **This video offset** — ±500ms buttons per video (hold to repeat); resets the next time the video is opened
- **Karaoke highlight** — progress wipe on the current line
- **Source / AI parse** — lyrics source plus optional LLM title parsing
  (includes **Gemini download + Transcribe**, which needs a Google API key in
  the popup; it fetches the full audio via YouTube at selection time, sends it
  to Gemini Transcribe 1 with word timestamps + speaker diarization, then
  LLM-corrects the transcript with speaker labels/genders preserved, and
  caches the result per video)
- **LLM-correct Gemini Transcribe (speaker-aware)** — default on: runs the
  second Gemini correction pass on the Gemini download source; turn off to
  use the raw diarized Gemini Transcribe transcript (raw/corrected results
  are cached separately)

Settings apply live to open YouTube tabs, no reload needed.

Hover controls below the lyrics (same settings, in-player): hide (×, this
video only — a "♪ Lyrics" pill brings it back), per-video source dropdown
(Auto / LRC synced / CC language), lines mode, font size, ±250ms offset for
this video (hold to repeat), plain-lyrics auto-scroll, and highlight toggle.

## Notes

- YouTube only for now (YouTube Music/Spotify not covered).
- Matching uses the watch-page title + channel + video duration, so unusual
  video titles may occasionally match nothing or the wrong version.
