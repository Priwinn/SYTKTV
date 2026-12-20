# 🎶 Spotify / YouTube KTV (SYTKTV)

A small Python utility that queues content from YouTube and Spotify playlists and opens them for KTV-style playback.

## Features

- 🎬 Fetches videos from public YouTube playlists
- 🎵 Fetches tracks from public Spotify playlists
- 🎲 Small GUI showing the upcoming queue, supports shuffle, drag-reorder, and play/pause controls
- 🌐 Opens YouTube videos and Spotify songs in your default browser and (optionally) focuses the Spotify desktop app to show lyrics
- ✨ Built-in SYTKTV Lyrics browser extension: synced lyric overlay on YouTube (LRCLIB / YouTube CC sources, CJK romanization) that also reports seek/pause/end back to the app so playback stays in sync when you use the YouTube UI directly
- 💾 Persists a play-count file so tracks with the lowest counts are prioritized (delete the file to reset)
- Live voice removal using demucs


## Setup

### 1. Install dependencies

Install runtime dependencies from `requirements.txt`:

```bash
pip install -r requirements.txt
```

Install torch with CUDA (It will be too laggy without CUDA)

```bash
pip install torch --index-url https://download.pytorch.org/whl/cu126
```

Install demucs with no deps (can be problematic with 3.13+)

```bash
pip install --no-deps demucs
```

Notes:
- The pinned `requirements.txt` contains the packages used during development. Some GUI features (image preview for QR codes) require `Pillow`/`qrcode` which are included.
- On Windows, pixel-based automation (used by VR/voice-removal helpers) is resolution/scale dependent — see the **Test environment** note below.

### 2. Spotify API Credentials

To access Spotify playlists, you need API credentials:

1. Go to [Spotify Developer Dashboard](https://developer.spotify.com/dashboard)
2. Log in with your Spotify account
3. Click "Create App"
4. Fill in the app details (name, description)
5. Copy your **Client ID** and **Client Secret**

### 3. Configure environment

Copy `.env.example` to `.env` (or create a `.env` file) and fill in the values:

```bash
copy .env.example .env
```

Then edit `.env` and set:

```
SPOTIPY_CLIENT_ID=your_client_id_here
SPOTIPY_CLIENT_SECRET=your_client_secret_here
YOUTUBE_PLAYLIST_URL=https://www.youtube.com/playlist?list=PLxxxxx
SPOTIFY_PLAYLIST_URL=https://open.spotify.com/playlist/xxxxx
```

If the environment variables are not present, the program will prompt you to enter playlist URLs and (if needed) Spotify credentials at startup.

You can use Spotify collaboration links or standard playlist links. Note: some Spotify collaboration links may expire — verify link behavior with Spotify if you rely on invite links.

### 4. Install spicetify and modded lyrics plus (Optional)
In order to use extended lyrics options, including romanization of Korean, Chinese and Japanese, follow instructions to install the extended spicetify lyrics plus:

https://github.com/Priwinn/extendedLyrics

### 5. Install the SYTKTV Lyrics extension (recommended)

The `extension/` folder in this repo is a Chrome/Chromium extension that shows synced lyrics over YouTube videos and reports transport events (seek / pause / video ended) to the Python app on `127.0.0.1:8765`, so the app can resync its playback timing when you scrub or pause in the YouTube UI instead of the SYTKTV UI.

1. Open `chrome://extensions` (or `edge://extensions`)
2. Enable **Developer mode** (top-right toggle)
3. Click **Load unpacked** and select this repo's `extension/` folder
4. Pin the extension if you want quick access to its settings popup (lyrics on/off, Gemini services start/finish, source, size, offsets)

The extension starts **disabled** (no overlay, no Gemini calls, no bridge reporting). Open its popup and tick **Show lyrics** for local lyrics/display, or **Gemini services (start / finish)** to start Gemini title parsing and Gemini download + Transcribe/correction for the current tab. Untick Gemini services (or Show lyrics) to finish/abort active Gemini jobs.

**Grant local-network access (important):** the extension talks to the Python app on your own machine (`127.0.0.1`). The first time a YouTube video plays while SYTKTV is running, Chrome may show a prompt like *"www.youtube.com wants to communicate with devices on your local network"* — click **Allow**. This permission is what lets the extension sync seeks/pauses and tell the app when a video ends (which is where next-track advancement comes from now).

If you dismissed or blocked the prompt, nothing breaks loudly — lyrics still show, but manual seeks/pauses in the YouTube UI won't resync the app, and YouTube tracks won't auto-advance (Spotify tracks are unaffected). To fix: click the tune/lock icon in the address bar on a YouTube tab → **Site settings** → **Local network access** → **Allow**, then reload the video.

**Optional: Gemini download + LLM correction / speaker diarization.** With **Gemini services (start / finish)** enabled in the popup, picking the **Gemini download + Transcribe** source (in the popup or the in-player source dropdown) asks Gemini Transcribe 1 for word timestamps with speaker diarization and, with **LLM-correct Gemini Transcribe** enabled (default in the popup), runs a second Gemini call to correct misheard words and line grouping while preserving speaker labels, guessed speaker genders and the original timings. Diarized lines are coloured per speaker (male-guess blue, female-guess red, extra speakers get extra colours) and simultaneous lines get their own lanes. Requires the Google API key above and the **Gemini services** toggle on; unticking it aborts any active Gemini download/transcribe/correction job.

**Optional: AI title parsing.** Some YouTube titles are hard to parse heuristically (trailers, label channels, unusual formats). Paste a free Google AI Studio API key (https://aistudio.google.com/apikey) into the popup's **Google API key** field and the extension calls Gemini directly (using `gemini-3.5-flash-lite`) to extract artist + title + language, which becomes the primary lyrics search pair; heuristics remain the fallback and results are still validated as usual. The key is stored only in your browser profile - treat it as a secret and use a dedicated key. (An optional custom proxy endpoint can be set in the popup instead; type `off` there to disable parsing entirely.)

Privacy/cost notes: the video title, channel name, and description are sent to Google's Gemini API; the Gemini download source also sends the downloaded audio to Gemini Transcribe 1 and (when LLM correction is enabled) to the Gemini correction model. Nothing is sent anywhere else. Free-tier quotas are ample for personal use.

### 6. Install VB-Cable and SoundVolumeView (Optional, for Demucs voice removal)

If you want to use the demucs voice removal you will need to install VB-cable
https://vb-audio.com/Cable/

For automatic per-app audio routing to the cable when VR voice removal is turned on, also place NirSoft's `SoundVolumeView.exe` in the repo's `tools/` folder (or set `SYTKTV_SVV_PATH` in `.env`):
https://www.nirsoft.net/utils/sound_volume_view.html

Set `SYTKTV_AUTO_ROUTE=0` in `.env` to disable automatic routing and route audio manually instead.

## Usage

- Open the Spotify desktop app if you plan to use Spotify playback/lyrics.
- (Optional) If you use spicetify/lyrics plugins, open them before running the program.
- For best results when using pixel-based automation (voice removal helpers) set display resolution to 1920×1080 and Windows scale to 125% — otherwise pixel coordinates used by the helpers may need manual adjustment.


Run the program in powershell in the root of the program:

```bash
python src/playlist_player.py
```

A "Next Up" window opens automatically to show the upcoming queue and controls.

- Spotify desktop mode: with Demucs voice removal we can use the desktop app instead of browser playback. Click **VR ON** in the Next Up window to launch Demucs voice removal (the embedded Voice Mix slider adjusts vocals live); app audio is routed to the VB cable automatically when SoundVolumeView is installed (step 6), otherwise set the app's output to the cable input manually.

## How It Works

1. **YouTube**: Uses `yt-dlp` to extract video information from the playlist without downloading
2. **Spotify**: Uses the Spotify Web API via `spotipy` to fetch playlist tracks
3. **Playback**: 
   - Videos and songs open in your default web browser

## Requirements

- Python 3.10+
- Chrome/Edge/Chromium with the SYTKTV Lyrics extension (step 5) for YouTube lyrics + sync
- Spotify Desktop App (for Spotify lyrics, optional)
- Internet connection
- Spotify Developer account (free) for API credentials
- Spotify Premium not required by the code, but some playback/lyrics workflows were tested with Premium and may behave differently on free accounts

## Notes

- Both playlists must be **public** to be accessible
- YouTube extraction doesn't require any API keys
- Spotify requires API credentials but doesn't need user authentication for public playlists
- Avoid messing with the fullscreen, as a rule of thumb fullscreen should be active at all times. Tip: use Alt+TAB and/or a second monitor to interact with the menu
- Youtube lyrics are not very reliable, it works best with official MVs that do not include non-music segments in the middle of the video (initial or tailing ones can be adjusted using the track delay)
- Rule of thumb: if the lyrics are more important than the video use spotify, otherwise use youtube
- Next-track advancement is driven by playback state, not a wall-clock timer: YouTube tracks advance when the SYTKTV Lyrics extension reports the video ended (requires the extension + local-network permission, step 5), and Spotify tracks advance when the API reports the track ended. Scrubbing, rewinding, or pausing directly in the YouTube UI is fine — the extension resyncs the app automatically. A generous watchdog timer remains only as a fallback if the extension is absent.
- If YouTube tracks stop auto-advancing, check step 5: the browser's local-network permission for YouTube was probably denied.

## Test environment
This app was tested with Windows 11 with display resolution of 1920x1080 and scale 125%.

## Disclaimer

This app was majorly vibecoded, as such, it is very rough around the edges.
