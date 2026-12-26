# 🎶 Spotify / YouTube KTV (SYTKTV)

A small Python utility that queues content from YouTube and Spotify playlists and opens them for KTV-style playback.

## Features

- **One karaoke queue for YouTube and Spotify** — load public playlists, keep the queue fresh automatically, and prioritize songs you have played least.
- **A clear Next Up screen** — see what is playing, what is coming next, and the latest additions; shuffle, reorder by dragging, adjust system volume, and go fullscreen. Works on one screen or two, with a button to swap the playing and UI screens if your monitors are the other way around.
- **Play your way** — use normal browser playback, or let SYTKTV prepare songs for a dedicated karaoke view with video, synced lyrics, and separated backing tracks. If preparation is unavailable, it falls back to browser playback.
- **Lyrics that follow the song** — fetch synced lyrics from online lyric sources or video captions, or generate them from the audio with speech recognition. Optional AI cleanup fixes misheard words and rough timing. Lyrics adapt automatically to early/late sources and can show pinyin/romaji, karaoke highlighting, speaker colors, and 1–3 lines at a time.
- **Karaoke-style audio** — remove vocals live with the Voice Mix control while singing, or save prepared songs once and replay them with backing tracks.
- **Share a prepared library between computers** — one computer can prepare and store songs for everyone; other computers can download songs automatically when needed, see progress, and play from their local copy.
- **SYTKTV browser extension** — required for songs that play in the browser: it opens and closes the song tab and tells the app when a video ends. It also adds lyrics over YouTube and offers optional AI transcription, correction, and title detection.
- **Convenient extras** — QR codes for playlists, saved play counts and settings, adjustable lyric timing and size, and a choice of lyrics source.


## Installation presets

Choose the preset that matches how you use SYTKTV. **YouTube is the recommended source** in every setup; Spotify is optional. Python 3.11+, the virtualenv and `requirements.txt` are required for every preset.

| Preset | Features enabled | Install / configure | Features not enabled (unless you add the optional stack) |
| --- | --- | --- | --- |
| **Browser YouTube only** | YouTube queue and controls; browser YouTube playback; extension lyrics with seek/pause sync and auto-next; optional extension AI transcription/correction/title parsing; one- or two-screen UI | Python + `requirements.txt`; browser + SYTKTV Lyrics extension (required); YouTube playlist URL; set Preprocess off (`SYTKTV_PREPROCESS=0`) and Spotify capture off (`SYTKTV_SPOTIFY_CAPTURE=0`) | Preprocessed/mpv YouTube playback, Spotify playlists/playback, Spotify capture/cache, live VR voice removal, remote cache service, local preprocessing/ASR/separation |
| **Spotify only** | Spotify queue and controls; desktop Spotify playback (Premium); desktop Spotify lyrics (optional spicetify); one- or two-screen UI | Python + `requirements.txt`; Spotify Developer credentials + playlist URL; Spotify desktop app (for lyrics); optional spicetify; set Preprocess off and Spotify capture off unless caching | YouTube playlists/browser extension features, cached Spotify stems playback, Spotify capture/prefetch cache, live VR voice removal, remote cache service, local preprocessing |
| **Local preprocessing** | Everything in basic playback **plus**: prepares karaoke-ready YouTube songs on this computer with synced lyrics, backing tracks, cleaned titles and cached playback; optional automatic Spotify song saving; live VR vocal removal; no network sharing required | Python + `requirements.txt`; ffmpeg; Deno + Node.js/POT server; CUDA PyTorch; separator models (auto-downloaded); mpv for prepared playback; VB-Cable + SoundVolumeView for Spotify capture/live VR (optional if YouTube-only); Gemini key optional (needed for the default ASR); keep Preprocess On and Remote Cache Off | Remote cache sharing between computers (use the Server + Client presets for that); browser extension is needed only for falling back to browser YouTube |
| **Preprocess server (PREP)** | Everything in basic playback **plus**: prepares and stores karaoke-ready songs with synced lyrics, backing tracks and cleaned titles; optional automatic Spotify song saving; shares the prepared library with other computers | Python + `requirements.txt`; ffmpeg; Deno + Node.js/POT server; CUDA PyTorch; separator models (auto-downloaded); VB-Cable + SoundVolumeView only for Spotify capture; Gemini key optional (LLM title cleanup, Gemini Transcribe (the default ASR), LLM correction); set Remote Cache role Server | Nothing required for serving — mpv, browser extension, and GUI playback are optional only if the server also plays locally |
| **Preprocess client (PLAY)** | Plays prepared YouTube and Spotify songs from the shared library with synced lyrics and backing tracks; automatic downloads with progress; cleaned song titles while downloading; local-only delete and re-download; two-screen UI | Python + `requirements.txt`; mpv; Remote Cache role Client + server URL/token; Preprocess off (`SYTKTV_PREPROCESS=0`). Optional: Chrome extension (required for the non-cached browser fallback), KaiTi font, ffmpeg/ffprobe (fallback/dimension probing) | Local preprocessing/ASR/separation, Spotify capture/prefetch, live VR voice removal, remote server role — install the PREP stack on the client only if you want local preprocessing/VR/Spotify fallbacks when the remote is unavailable |

Minimal `.env` examples:

```env
# Browser YouTube only
YOUTUBE_PLAYLIST_URL=https://www.youtube.com/playlist?list=...
SYTKTV_PREPROCESS=0
SYTKTV_SPOTIFY_CAPTURE=0
```

```env
# Spotify only (no local preprocess/cache)
SPOTIFY_PLAYLIST_URL=https://open.spotify.com/playlist/...
SPOTIPY_CLIENT_ID=...
SPOTIPY_CLIENT_SECRET=...
SYTKTV_PREPROCESS=0
SYTKTV_SPOTIFY_CAPTURE=0
```

```env
# Local preprocessing (single computer, no remote cache)
YOUTUBE_PLAYLIST_URL=https://www.youtube.com/playlist?list=...
# Optional, only if saving Spotify songs on this computer (needs VB-Cable):
SPOTIFY_PLAYLIST_URL=https://open.spotify.com/playlist/...
SPOTIPY_CLIENT_ID=...
SPOTIPY_CLIENT_SECRET=...
SYTKTV_PREPROCESS=1
SYTKTV_SPOTIFY_CAPTURE=1
```

```env
# Preprocess server (also set Remote Cache role = Server in Next Up > Advanced)
YOUTUBE_PLAYLIST_URL=https://www.youtube.com/playlist?list=...
# Optional, only if capturing Spotify on this server:
SPOTIFY_PLAYLIST_URL=https://open.spotify.com/playlist/...
SPOTIPY_CLIENT_ID=...
SPOTIPY_CLIENT_SECRET=...
SYTKTV_REMOTE_CACHE_SERVE=1
SYTKTV_REMOTE_CACHE_HOST=0.0.0.0
SYTKTV_REMOTE_CACHE_PORT=8790
SYTKTV_REMOTE_CACHE_TOKEN=change-me
SYTKTV_PREPROCESS=1
```

```env
# Preprocess client (also set Remote Cache role = Client in Next Up > Advanced)
YOUTUBE_PLAYLIST_URL=https://www.youtube.com/playlist?list=...
# Optional, only if playing remote-cached Spotify:
SPOTIFY_PLAYLIST_URL=https://open.spotify.com/playlist/...
SPOTIPY_CLIENT_ID=...
SPOTIPY_CLIENT_SECRET=...
SYTKTV_REMOTE_CACHE_URL=http://prep-host:8790
SYTKTV_REMOTE_CACHE_TOKEN=change-me
SYTKTV_PREPROCESS=0
```

For the client, the server must be reachable over your private network/VPN (for example Tailscale). The client needs only the small playback stack above, not the full preprocessing stack; install the preprocess server requirements on it only if you want local preprocessing/VR fallbacks when the remote is unavailable.


## Setup

Steps marked **[All presets]**, **[Preprocess]**, **[YouTube preprocessing]**, **[Spotify capture]**, **[Browser YouTube]** or **[VR]** indicate which enabled feature/preset needs them. Optional items can be skipped for a minimal setup.

### 0. System prerequisites

Use a 64-bit Python install and place the repo at a **simple local path without commas or unusual punctuation** (for example `C:\SYTKTV`). Some path characters (e.g. a comma in a synced-folder path) can confuse Qt's plugin lookup and slow down Deno's first start. A recent NVIDIA GPU driver for CUDA is recommended only for local preprocessing, a preprocess server, or live VR voice removal.

On Windows, install the helper tools with `winget` from PowerShell (install only the ones your preset needs):

```powershell
winget install --id Gyan.FFmpeg -e --source winget          # Preprocess (YouTube download/stems/Spotify capture)
winget install --id shinchiro.mpv -e --source winget         # Local preprocessing / preprocess client (cached playback)
winget install --id DenoLand.Deno -e --source winget         # Preprocess server / YouTube local preprocess
winget install --id OpenJS.NodeJS.LTS -e --source winget     # Preprocess server / POT server setup only
```

- **Required for all presets:** 64-bit Python 3.11+; PySide6/Pillow/qrcode etc. come from `requirements.txt`; a browser (for browser playback) or Spotify desktop app (for Spotify playback).
- **ffmpeg / ffprobe** — required for preprocess server/local preprocessing (`yt-dlp` merge, stems, ASR, Spotify capture) and Spotify cache finalization; optional on a preprocess client unless you want local preprocess fallback or `ffprobe` dimension probing for entries without metadata.
- **mpv** — required to play cached/preprocessed songs (local preprocessing or a preprocess client); optional on a preprocess server only if it also plays locally.
- **Deno** — required only for YouTube preprocessing (local or preprocess server); not needed for browser-only, Spotify-only, or a cache-only client.
- **Node.js** — required only once to install the POT server's npm dependencies on the machine doing YouTube preprocessing.
- **NVIDIA GPU + CUDA PyTorch** — required only for local preprocessing (separation and the Cohere ASR models) or live VR voice removal; not needed for browser playback or cache-only client playback.
- **VB-Cable (+ SoundVolumeView)** — required only for Spotify capture/prefetch and live VR voice removal; not needed for browser playback or plain preprocessed YouTube clients.
- **Gemini API key** — optional, but recommended for preprocessing: it enables LLM title/artist parsing, LLM ASR correction and Gemini Transcribe 1, the default ASR model. Without a key, titles are parsed with simple rules and the default ASR does not run, so lyrics come only from LRCLIB and video captions. To use ASR without a key, choose Cohere 2 or Cohere 2 Nano (they run on this computer) in Next Up > Advanced > ASR Model.
- **SYTKTV Lyrics extension** — required for any YouTube song that plays in the browser; not needed for songs that play from the cache in mpv.

**Optional: Chinese lyrics font.** SYTKTV renders Chinese lyrics with Windows **KaiTi** (`simkai.ttf`) and pinyin with **Yu Gothic**. KaiTi is not present on every Windows install. To install it, enable **Chinese (Simplified) Supplemental Fonts** in Settings > System > Optional features > Add a feature, or from an Administrator PowerShell run:

```powershell
Add-WindowsCapability -Online -Name Language.Fonts.Hans~~~und-HANS~0.0.1.0
```

If KaiTi is not installed, rendering falls back to Microsoft YaHei and still works, but installing KaiTi gives the intended look and spacing. Restart SYTKTV after installing the font.

If an install fails or is interrupted, re-run that `winget` command. **Close and reopen your terminal / editor afterwards**: already-running shells keep their old `PATH`, so `ffmpeg` or `deno` will look missing until you restart them. Check with `ffmpeg -version`, `mpv --version`, `deno --version` and `node --version`.

### 1. Python environment and dependencies **[All presets]**

Use a 64-bit **Python 3.11+** (3.11–3.14 are supported). Create and use a virtual environment from the repo root:

```powershell
python -m venv venv
venv\Scripts\python.exe -m pip install --upgrade pip wheel setuptools
venv\Scripts\python.exe -m pip install -r requirements.txt
```

`pip install` can take several minutes (some packages may be built from source and `transformers` is large to byte-compile) — let it finish.

#### CUDA PyTorch **[Preprocess / VR only — not needed for browser-only or cache-only client]**

Local preprocessing/voice removal needs a **CUDA build of PyTorch** (the CPU-only build is too slow). Skip this for browser YouTube-only, Spotify-only, or a preprocess client using remote caches. The app only imports `torch`; if `torchaudio` is also installed, take both from the same CUDA wheel index so the versions stay compatible, for example:

```powershell
venv\Scripts\python.exe -m pip install torch --index-url https://download.pytorch.org/whl/cu126
```

`requirements.txt` does not list `torch`, but `rotary-embedding-torch` depends on it, so installing the requirements pulls in the CPU-only `torch` from PyPI (not `torchaudio`). If pip then answers "Requirement already satisfied" for the CUDA command above, repeat it with `--force-reinstall`.

If pip resolves mismatched torch/torchaudio versions, pin both to the same release from that index. Verify CUDA is visible:

```powershell
venv\Scripts\python.exe -c "import torch; print(torch.__version__, torch.cuda.is_available())"
```

#### bgutil POT server **[YouTube preprocessing only — skip for browser-only, Spotify-only, and cache-only client]**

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

### 2. Spotify API Credentials **[Spotify presets only — skip for YouTube-only]**

To access Spotify playlists, you need API credentials:

1. Go to [Spotify Developer Dashboard](https://developer.spotify.com/dashboard)
2. Log in with your Spotify account
3. Click "Create App"
4. Fill in the app details (name, description)
5. Under **Redirect URIs**, add `http://127.0.0.1:8888/callback` (must match `SPOTIPY_REDIRECT_URI`); the first Spotify playback opens a browser login that needs it
6. Copy your **Client ID** and **Client Secret**

### 3. Configure environment **[All presets — fill in only the services you use]**

Copy `.env.example` to `.env` (or create a `.env` file) and fill in the values for your preset (see the minimal examples above):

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

Configuration is read from `.env` at startup (there are no interactive prompts). Playlist links, credentials and most options can also be changed in Next Up > Advanced, which saves them back to `.env` when the app quits. Replace the `----` placeholders with real values for the services you use, and set the unused playlist URL(s) to empty — leaving `----` in place makes the app treat them as real playlist URLs/credentials. If both playlist URLs are empty, the app prints a warning and exits.

You can use Spotify collaboration links or standard playlist links. Note: some Spotify collaboration links may expire — verify link behavior with Spotify if you rely on invite links.

### 4. Install spicetify and modded lyrics plus **[Optional — Spotify desktop lyrics only]**
In order to use extended lyrics options, including romanization of Korean, Chinese and Japanese, follow instructions to install the extended spicetify lyrics plus:

https://github.com/Priwinn/extendedLyrics

### 5. Install the SYTKTV Lyrics extension **[Required for browser YouTube]**

The `extension/` folder in this repo is a Chrome/Chromium extension. The app uses it to play songs in the browser (it talks to the app on `127.0.0.1:8765`), and it shows synced lyrics over YouTube videos. **Without it, songs that are not cached are skipped** and the Next Up window says *"Browser songs need the SYTKTV extension (see README)"*.

1. Open `chrome://extensions` (or `edge://extensions`) **in your default browser** — the app opens YouTube there
2. Enable **Developer mode** (top-right toggle)
3. Click **Load unpacked** and select this repo's `extension/` folder
4. Pin the extension if you want quick access to its settings popup (lyrics on/off, Gemini services start/finish, source, size, offsets)

**After updating SYTKTV**, open `chrome://extensions`, click the reload button on SYTKTV Lyrics, and close any YouTube tab the app had open. If the app says *"Reload the SYTKTV extension"*, an older version is still loaded.

What the app does in the browser:

- It plays songs in **one tab that it opened itself**, and reuses it for the next song. It never navigates, pauses, or closes a YouTube tab you opened.
- The video fills the browser window, which is put into full screen. **Esc** leaves that mode for the current song; the next song fills the screen again. Closing the song tab (quitting, or moving to a cached or Spotify song) restores the window.
- Pause, resume and seek in YouTube itself; this is reported back to the app.
- Closing the song tab (or its window), or going to another page or video in it, moves on to the next song at once, like closing the mpv window; that tab is then yours again. The next song gets a new tab.
- If the browser blocks autoplay, the Next Up window and the console say so: click the video once, and allow sound for youtube.com in the browser's site settings.
- If no extension answers, browser songs are skipped until it connects or you press **Next**; cached and Spotify songs keep playing. Close the one tab the app tried to open: it cannot control that one.

The lyrics overlay starts **disabled** (no overlay, no Gemini calls); playback control works either way. Open the popup and tick **Show lyrics** for local lyrics/display, or **Gemini services (start / finish)** to start Gemini title parsing and Gemini download + Transcribe/correction for the current tab. Untick Gemini services (or Show lyrics) to finish/abort active Gemini jobs.

If Chrome asks whether *"www.youtube.com wants to communicate with devices on your local network"*, you can click **Allow**: it is only used as a fallback for playback reports when the extension's background worker cannot be reached.

**Optional: Gemini download + LLM correction / speaker diarization.** With **Gemini services (start / finish)** enabled in the popup, picking the **Gemini download + Transcribe** source (in the popup or the in-player source dropdown) asks Gemini Transcribe 1 for word timestamps with speaker diarization and, with **LLM-correct Gemini Transcribe** enabled (default in the popup), runs a second Gemini call to correct misheard words and line grouping while preserving speaker labels, guessed speaker genders and the original timings. Diarized lines are coloured per speaker (male-guess blue, female-guess red, extra speakers get extra colours) and simultaneous lines get their own lanes. Requires the Google API key above and the **Gemini services** toggle on; unticking it aborts any active Gemini download/transcribe/correction job.

**Optional: AI title parsing.** Some YouTube titles are hard to parse heuristically (trailers, label channels, unusual formats). Paste a free Google AI Studio API key (https://aistudio.google.com/apikey) into the popup's **Google API key** field and the extension calls Gemini directly (using `gemini-3.5-flash-lite`, falling back to `gemini-3.8-flash`) to extract artist + title + language, which becomes the primary lyrics search pair; heuristics remain the fallback and results are still validated as usual. The key is stored only in your browser profile - treat it as a secret and use a dedicated key. (An optional custom proxy endpoint can be set in the popup instead; type `off` there to disable parsing entirely.)

Privacy/cost notes: the video title, channel name, and description are sent to Google's Gemini API; the Gemini download source also sends the downloaded audio to Gemini Transcribe 1 and (when LLM correction is enabled) to the Gemini correction model. Nothing is sent anywhere else. Free-tier quotas are ample for personal use.

### 6. Install VB-Cable and SoundVolumeView **[Optional — live VR voice removal and Spotify capture/prefetch]**

If you want to use live VR voice removal (karaoke `bs` separator) or Spotify capture/prefetch, you will need to install VB-cable
https://vb-audio.com/Cable/

For automatic per-app audio routing to the cable when VR voice removal is turned on, also place NirSoft's `SoundVolumeView.exe` in the repo's `tools/` folder (or set `SYTKTV_SVV_PATH` in `.env`):
https://www.nirsoft.net/utils/sound_volume_view.html

Routing is automatic whenever `SoundVolumeView.exe` is found. Without it, live VR still works if you route app audio to the cable manually, but Spotify capture/prefetch cannot start.

VB-Cable is a virtual audio driver and requires a **reboot** after installation to finish setting up.

In the Next Up window, leave the VR output device on **Default** (or pick your speakers/headphones). Do **not** pin it to `CABLE Input`: `CABLE Input` is the virtual sink used when VR routing is on, and sending normal/preprocessed playback to it makes audio inaudible through the speakers. In `.env`, `SYTKTV_VR_OUTPUT_DEVICE` should be empty (follow the system default device) or the name of your speakers/headphones.

## Usage

- Open the Spotify desktop app if you plan to use Spotify playback/lyrics.
- (Optional) If you use spicetify/lyrics plugins, open them before running the program.

Run the program in PowerShell in the root of the program using the virtualenv's Python:

```powershell
venv\Scripts\python.exe src\playlist_player.py
```

A "Next Up" window opens automatically to show the upcoming queue and controls.

To keep a log, redirect the output to a file; it is written as UTF-8.

- Live voice removal for songs that are not cached (browser YouTube and desktop Spotify): click **VR ON** in the Next Up window to launch live voice removal (the embedded Voice Mix slider adjusts vocals live); app audio is routed to the VB cable automatically when SoundVolumeView is installed (step 6), otherwise set the app's output to the cable input manually.

## Updating

1. Update the code, then install the current packages into the virtualenv: `venv\Scripts\python.exe -m pip install -r requirements.txt`. If this replaced your CUDA `torch`, reinstall it as in step 1.
2. Reload the extension on `chrome://extensions` and close any YouTube tab the app had open.
3. Computers that share a cache must be updated together: old clients cannot download Spotify songs from a new server.

## How It Works

1. **YouTube**: Uses `yt-dlp` to extract video information from the playlist without downloading
2. **Spotify**: Uses the Spotify Web API via `spotipy` to fetch playlist tracks
3. **Playback**:
   - Prepared songs play locally in mpv with separate vocal/instrumental stems
   - Other YouTube videos open in your default web browser; other Spotify songs play in the Spotify desktop app

## Requirements

**Required for every preset**
- Python 3.11+ (64-bit) and the packages in `requirements.txt`
- Internet connection
- At least one playlist URL (`YOUTUBE_PLAYLIST_URL` and/or `SPOTIFY_PLAYLIST_URL`)

**Optional / preset-specific**
- **Spotify playlists/playback:** Spotify Developer account (free) for `SPOTIPY_CLIENT_ID`/`SPOTIPY_CLIENT_SECRET`; Spotify Desktop App for Spotify lyrics; optional spicetify (step 4)
- **Browser YouTube playback:** Chrome/Edge/Chromium as the default browser, with the SYTKTV Lyrics extension (step 5)
- **Local preprocessing or preprocess server:** mpv (to play the prepared songs on that computer), ffmpeg/ffprobe, Deno, Node.js (POT server setup), NVIDIA GPU + CUDA PyTorch, separator models
- **Preprocess client/PLAY:** mpv (cached playback); optional ffmpeg/ffprobe; the extension for browser fallback
- **Spotify capture/prefetch:** VB-Cable, SoundVolumeView (required), ffmpeg, CUDA PyTorch separator
- **Live VR voice removal:** VB-Cable, optional SoundVolumeView, CUDA PyTorch separator
- **Optional Chinese font:** KaiTi (Chinese Simplified Supplemental Fonts) for intended Chinese lyric look/spacing; falls back to Microsoft YaHei
- **Optional LLM features:** Gemini API key for Gemini title parsing, Gemini Transcribe (the default ASR) and LLM ASR correction
- **Spotify Premium** is needed for live Spotify playback and capture: the app starts/pauses desktop Spotify through the Web API player endpoints, which are Premium-only, and there is no fallback

## Notes

- Both playlists must be **public** to be accessible
- YouTube extraction doesn't require any API keys
- Reading public Spotify playlists only needs API credentials; playback control additionally asks you to log in to Spotify once in the browser
- Songs play full screen. Tip: use Alt+TAB and/or a second monitor to interact with the menu
- **YouTube is the recommended source for all songs**, ideally prepared with ASR lyrics. Use Spotify for songs you can't find on YouTube.
- Lyrics made with speech recognition (ASR) are timed to the song's own audio, so they also fit YouTube videos with talking or extra scenes. Prepared songs use ASR automatically when it is available; in the browser, pick the extension's **Gemini download + Transcribe** source.
- Without ASR, YouTube lyrics are less reliable: LRCLIB lyrics are timed to the released recording, so they work best with official MVs that have no non-music segments in the middle (extra time at the start can be corrected with the lyrics offset).
- Next-track advancement is driven by playback state, not a wall-clock timer: YouTube tracks advance when the SYTKTV Lyrics extension reports the video ended (lyrics can be off), and Spotify tracks advance when the API reports the track ended. A generous watchdog timer remains only in case a report gets lost.
- **Next** skips one song per press. A song that is still being prepared shows as **Loading: <song>** (the current one keeps playing); pressing Next again skips it. Pause and resume in the player itself: YouTube, Spotify or mpv.
- A song that cannot start is skipped. After 5 failures in a row (or every song in a shorter queue) playback stops; press Next to try again. Browser songs skipped because the extension is missing do not count as failures.
- Closing the mpv window (or an mpv crash), or the browser song tab, skips to the next song.
- If browser songs are skipped, check step 5: the extension must be loaded and reloaded after updates, in your default browser. If two browsers have it, the app keeps using the one that played the last song, as long as it has a YouTube tab open.

## Appendix: technical details

- **Queue/UI:** YouTube playlists are read with `yt-dlp`; Spotify playlists use the Spotify Web API via `spotipy`. The Next Up window is PySide6/Qt with responsive portrait/landscape layouts. Queue order prefers the lowest play count (`play_counts.json`), while settings such as display lines, lyric source, offsets, font scale, and screen-swap state are saved in `preprocess_offsets.json`. The UI scale is derived from the target screen's logical available area.
- **Playback:** Browser playback is driven by the SYTKTV extension, which long-polls the app's loopback bridge on `127.0.0.1:8765` for open/close commands. Prepared YouTube entries play in mpv with a separate `video.mp4` and stems (`vocals.wav` + `instrumental.wav`), plus generated ASS subtitles; loudness is matched using stored peak levels. Prepared Spotify entries use a generated black `video.mp4` with the same ASS lyric renderer and stems, or audio-only stems if video is unavailable. Unavailable prepared entries fall back to browser/live playback.
- **Lyrics pipeline:** Sources include LRCLIB (including enhanced word-synced LRC), manual and auto YouTube captions, Cohere ASR, and Gemini Transcribe 1 (word timestamps + diarization). Optional LLM ASR correction uses song knowledge, LRC/manual-CC reference text, optional audio, and timestamped context. Gemini gets 16 kHz audio; if it returns far too few words for the song's length, the app retries at 48 kHz and then uses Cohere 2 on this computer, if it is already downloaded. Collapsed Gemini timing blocks are repaired using timed LRC reference lines; synced LRC lines are optionally auto-offset against vocal-stem energy. Chinese LRC lines are split to at most 8 characters, and line/word mappings enforce drift guards and speaker/gender labels.
- **Lyric rendering:** ASS events support karaoke fill, per-character Chinese highlighting synchronized with pinyin ruby events, Japanese/Korean romanization modes, speaker palettes and simultaneous-speaker lanes, 1–3 display lines, offsets and font scaling. Chinese Han text requests Windows KaiTi (`simkai.ttf`, with per-user font detection and Microsoft YaHei fallback); pinyin uses Yu Gothic.
- **Preprocessing/cache:** YouTube preprocessing downloads video, fetches/generates lyrics, optionally runs LLM correction, separates stems with the configured RoFormer separator preset, and stores a cache entry. Spotify capture routes Spotify to VB-Cable, records/resamples/trims audio, runs lyrics preparation and separation, and stores a black video plus stems. Cache limits evict oldest-played entries; a master toggle disables new background work while keeping existing caches playable.
- **Remote cache:** A PREP machine runs the app with Remote Cache role Server, exposing `/v1/preprocess` and `/v1/spotify` HTTP endpoints (optional bearer token) for manifests/files and played events. A PLAY client mirrors entries, prefetches queued tracks, downloads on demand into its local cache, reports played events for central eviction, and ignores remote-only entries for local-readiness UI until downloaded. Deleting a row on a client removes only its local mirror; the remote copy remains and can be re-downloaded. Update both machines together: a client from before `raw.wav` was dropped from the Spotify cache downloads a newer server's Spotify songs over and over without keeping them.
- **Voice removal:** Live VR voice removal uses the karaoke `bs` RoFormer separator with a live vocal-mix control. Automatic per-app routing uses VB-Cable plus SoundVolumeView when available; without SoundVolumeView, route audio manually.
- **Browser extension:** The Chrome/Chromium extension plays the app's songs in its own tab, displays lyrics (LRCLIB/CC), reports seek/pause/ended events to the app, and optionally performs Gemini title parsing, Gemini download/Transcribe, LLM correction, and diarization rendering.


## Troubleshooting (Windows setup)

- **`ERROR: ... ffmpeg is not installed` from `yt-dlp`** — the terminal/app was started before ffmpeg was installed and still has an old `PATH`. Close and reopen the terminal/editor (or reboot), confirm `where.exe ffmpeg` prints a path, then launch the app from that new shell.
- **Qt dialog: "This application failed to start because no Qt platform plugin could be initialized"** — often caused by the repo path containing a comma or similar punctuation. Move the project to a simple path such as `C:\SYTKTV` and recreate the venv, or point Qt at the venv's plugins before launching:
  ```powershell
  $env:QT_PLUGIN_PATH = "$PWD\venv\Lib\site-packages\PySide6\plugins"
  $env:QT_QPA_PLATFORM_PLUGIN_PATH = "$PWD\venv\Lib\site-packages\PySide6\plugins\platforms"
  ```
- **`torch.cuda.is_available()` is `False`** — a CPU-only PyTorch got installed. Reinstall a CUDA `torch` as shown in step 1 (with a matching `torchaudio` if you have it).
- **Qt GUI works but the terminal prints garbled emoji** — use Windows Terminal / PowerShell 7.
- **mpv/preprocessed tracks show video but play no audio through the speakers** — make sure the system default playback device is your speakers/headphones, and that `SYTKTV_VR_OUTPUT_DEVICE` in `.env` (or the VR output dropdown) is empty/Default or your speakers — not `CABLE Input`.
- **POT server is slow or reports unavailable on the first track** — see the notes in step 1. Keeping the repo on a local drive (not a synced folder) helps.
- **`pip install` seems slow** — building wheels and byte-compiling `transformers` can take a long time; let it finish. Using a 64-bit Python 3.11–3.14 avoids most source builds.

## Test environment
This app was tested with Windows 11 with display resolution of 1920x1080 and scale 125%.
