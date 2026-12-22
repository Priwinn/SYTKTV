# 🎶 Spotify / YouTube KTV (SYTKTV)

A small Python utility that queues content from YouTube and Spotify playlists and opens them for KTV-style playback.

## Features

- 🎬 Fetches videos from public YouTube playlists
- 🎵 Fetches tracks from public Spotify playlists
- 🎲 Small GUI showing the upcoming queue, supports shuffle, drag-reorder, and play/pause controls
- 🌐 Opens YouTube videos and Spotify songs in your default browser and (optionally) focuses the Spotify desktop app to show lyrics
- ✨ Built-in SYTKTV Lyrics browser extension: synced lyric overlay on YouTube (LRCLIB / YouTube CC sources, CJK romanization) that also reports seek/pause/end back to the app so playback stays in sync when you use the YouTube UI directly
- 💾 Persists a play-count file so tracks with the lowest counts are prioritized (delete the file to reset)
- Live voice removal using the karaoke `bs` RoFormer separator


## Setup

### 0. System prerequisites

Recommended: a 64-bit Python install, a recent NVIDIA GPU driver for CUDA, and the repo at a **simple local path without commas or unusual punctuation** (for example `C:\SYTKTV`). Some path characters (e.g. a comma in a synced-folder path) can confuse Qt's plugin lookup and slow down Deno's first start.

On Windows, install the helper tools with `winget` from PowerShell:

```powershell
winget install --id Gyan.FFmpeg -e --source winget
winget install --id shinchiro.mpv -e --source winget
winget install --id DenoLand.Deno -e --source winget
winget install --id OpenJS.NodeJS.LTS -e --source winget
```

- **ffmpeg / ffprobe** — needed by `yt-dlp` to merge video+audio and by stem/lyrics processing
- **mpv** — needed for preprocessed / cached playback
- **Deno** — runs the local bgutil POT server used for YouTube preprocessing
- **Node.js** — only needed once to install the POT server's npm dependencies

If an install fails or is interrupted, re-run that `winget` command. **Close and reopen your terminal / editor afterwards**: already-running shells keep their old `PATH`, so `ffmpeg` or `deno` will look missing until you restart them. Check with `ffmpeg -version`, `mpv --version`, `deno --version` and `node --version`.

### 1. Python environment and dependencies

Use a 64-bit **Python 3.10+** (the pinned requirements resolve on 3.11–3.14). Create and use a virtual environment from the repo root:

```powershell
python -m venv venv
venv\Scripts\python.exe -m pip install --upgrade pip wheel setuptools
venv\Scripts\python.exe -m pip install -r requirements.txt
```

`pip install` can take several minutes (some packages may be built from source and `transformers` is large to byte-compile) — let it finish.

Playback/voice removal needs a **CUDA build of PyTorch** (the CPU-only build is too slow). Install PyTorch and, if needed, `torchaudio` from the same CUDA wheel index so the versions stay compatible, for example:

```powershell
venv\Scripts\python.exe -m pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu126
```

If pip resolves mismatched torch/torchaudio versions, pin both to the same release from that index. Verify CUDA is visible:

```powershell
venv\Scripts\python.exe -c "import torch; print(torch.__version__, torch.cuda.is_available())"
```

#### bgutil POT server (used for preprocessed YouTube playback)

The app starts a local POT server from `tools/bgutil-pot-provider/server` through Deno when it needs to download YouTube audio. Set it up once:

1. Download and extract [Brainicism/bgutil-ytdlp-pot-provider](https://github.com/Brainicism/bgutil-ytdlp-pot-provider) (use the release matching the `bgutil-ytdlp-pot-provider` pin in `requirements.txt`) into `tools/bgutil-pot-provider` so that `tools\bgutil-pot-provider\server\src\main.ts` exists.
2. Install its dependencies (keep dev dependencies — Deno expects `@types/node`):

```powershell
cd tools\bgutil-pot-provider\server
npm install
cd ..\..\..
```

Notes:
- Deno's **first** start has to compile `youtubei.js` and can take a while; later starts are much faster. The app waits about 20 seconds for it, so the first preprocessed track may log `[preprocess] POT server did not come up` — the server keeps starting in the background and the next check picks it up.
- `SYTKTV_BGUTIL_HOME` can point at a different `server` folder, and `SYTKTV_DENO_PATH` at an explicit `deno.exe`.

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

Configuration is read from `.env` only (there are no interactive prompts). Replace the `----` placeholders with real values — leaving `----` in place makes the app treat them as real playlist URLs/credentials. If both playlist URLs are empty, the app prints a warning and exits.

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

### 6. Install VB-Cable and SoundVolumeView (Optional, for live VR voice removal)

If you want to use live VR voice removal (karaoke `bs` separator) you will need to install VB-cable
https://vb-audio.com/Cable/

For automatic per-app audio routing to the cable when VR voice removal is turned on, also place NirSoft's `SoundVolumeView.exe` in the repo's `tools/` folder (or set `SYTKTV_SVV_PATH` in `.env`):
https://www.nirsoft.net/utils/sound_volume_view.html

Set `SYTKTV_AUTO_ROUTE=0` in `.env` to disable automatic routing and route audio manually instead.

VB-Cable is a virtual audio driver and requires a **reboot** after installation to finish setting up.

In the Next Up window, leave the VR output device on **Default** (or pick your speakers/headphones). Do **not** pin it to `CABLE Input`: `CABLE Input` is the virtual sink used when VR routing is on, and sending normal/preprocessed playback to it makes audio inaudible through the speakers. In `.env`, `SYTKTV_VR_OUTPUT_DEVICE` should be empty (follow the system default device) or the name of your speakers/headphones.

## Usage

- Open the Spotify desktop app if you plan to use Spotify playback/lyrics.
- (Optional) If you use spicetify/lyrics plugins, open them before running the program.
- For best results when using pixel-based automation (voice removal helpers) set display resolution to 1920×1080 and Windows scale to 125% — otherwise pixel coordinates used by the helpers may need manual adjustment.


Run the program in PowerShell in the root of the program using the virtualenv's Python:

```powershell
venv\Scripts\python.exe src\playlist_player.py
```

A "Next Up" window opens automatically to show the upcoming queue and controls.

If the app crashes while printing emoji with a `UnicodeEncodeError` in an older console, run `$env:PYTHONUTF8=1` first (or use Windows Terminal / PowerShell 7).

- Spotify desktop mode: with live VR voice removal (karaoke `bs` separator) we can use the desktop app instead of browser playback. Click **VR ON** in the Next Up window to launch live voice removal (the embedded Voice Mix slider adjusts vocals live); app audio is routed to the VB cable automatically when SoundVolumeView is installed (step 6), otherwise set the app's output to the cable input manually.

## How It Works

1. **YouTube**: Uses `yt-dlp` to extract video information from the playlist without downloading
2. **Spotify**: Uses the Spotify Web API via `spotipy` to fetch playlist tracks
3. **Playback**: 
   - Videos and songs open in your default web browser

## Requirements

- Python 3.10+ (64-bit)
- ffmpeg, mpv, Deno, and Node.js (for the bgutil POT server) — see step 0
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

## Troubleshooting (Windows setup)

- **`ERROR: ... ffmpeg is not installed` from `yt-dlp`** — the terminal/app was started before ffmpeg was installed and still has an old `PATH`. Close and reopen the terminal/editor (or reboot), confirm `where.exe ffmpeg` prints a path, then launch the app from that new shell.
- **Qt dialog: "This application failed to start because no Qt platform plugin could be initialized"** — often caused by the repo path containing a comma or similar punctuation. Move the project to a simple path such as `C:\SYTKTV` and recreate the venv, or point Qt at the venv's plugins before launching:
  ```powershell
  $env:QT_PLUGIN_PATH = "$PWD\venv\Lib\site-packages\PySide6\plugins"
  $env:QT_QPA_PLATFORM_PLUGIN_PATH = "$PWD\venv\Lib\site-packages\PySide6\plugins\platforms"
  ```
- **`torch.cuda.is_available()` is `False`** — a CPU-only PyTorch got installed. Reinstall a CUDA `torch` + matching `torchaudio` pair as shown in step 1.
- **Qt GUI works but the terminal prints garbled emoji or `UnicodeEncodeError`** — use Windows Terminal / PowerShell 7, or set `$env:PYTHONUTF8=1` before running.
- **mpv/preprocessed tracks show video but play no audio through the speakers** — make sure the system default playback device is your speakers/headphones, and that `SYTKTV_VR_OUTPUT_DEVICE` in `.env` (or the VR output dropdown) is empty/Default or your speakers — not `CABLE Input`.
- **POT server is slow or reports unavailable on the first track** — see the notes in step 1. Keeping the repo on a local drive (not a synced folder) helps.
- **`pip install` seems slow** — building wheels and byte-compiling `transformers` can take a long time; let it finish. Using a recent 64-bit Python (3.11–3.14) avoids most source builds.

## Test environment
This app was tested with Windows 11 with display resolution of 1920x1080 and scale 125%.

## Disclaimer

This app was majorly vibecoded, as such, it is very rough around the edges.
