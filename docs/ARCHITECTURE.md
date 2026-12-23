# SYTKTV Architecture

## Source layout

Application source lives under `src/`:

- `src/models.py`: shared Track model.
- `src/playlist_player.py`: application entrypoint.
- `src/backend/`, `src/ui/`, `src/vr/`: application packages.

Repository-level tests, docs, browser extension and developer tooling stay at
the root (`tests/`, `docs/`, `extension/`, `scripts/`). Third-party helper
binaries go in a local `tools` folder that is not committed.

## Layering

- `src/backend/domain/`: shared data contracts (Track/WordTimestamp/TranscriptLine).
- `src/backend/platform/`: Windows adapters (window handling, SoundVolumeView and
  console output).
- `src/backend/core/`: player orchestration split by responsibility:
  - `core/player.py`: lifecycle, shutdown, menu/ticker/UI state hooks
  - `core/settings.py`: `.env`/offset persistence and typed setting accessors
  - `core/queue.py`: queue state, play-count tiers, queue-added order, playlists
  - `core/remote_settings.py`: remote cache role/URL/token and live apply
- `src/backend/audio/`: system volume and audio-device helpers
- `src/backend/playback/`: everything that changes what is playing.
  - `playback/worker.py`: the playback worker thread and its command queue
  - `playback/session.py`: public entry points, queue stepping and the track
    lifecycle
  - `playback/controller.py`, `playback/auto_advance.py`,
    `playback/browser.py`: now-playing info and pause, watchdog timer and
    extension reports, browser songs
  - `playback/spotify_api.py`, `playback/spotify_desktop.py`: Spotify Web API
    and desktop playback
  - `playback/spotify_end.py`: pure logic that decides from Spotify polls
    whether the track ended
  - `playback/mpv_backend.py`, `playback/capture_controller.py`,
    `playback/vr_controller.py`: cached playback, capture and VR controls
  - `playback/mpv/`: mpv discovery, stem engine and synced player
- `src/backend/lyrics/`: LLM config/quota/Gemini client, metadata parsing, ASR
  correction and timestamp alignment, speaker/diarization helpers, plus
  `lyrics/render/` for lyric parsing/ruby/fonts/gender-aware speaker
  palettes/overlap lanes/ASS/subtitle selection. `lyrics/render/lrc.py` parses
  LRC, enhanced LRC and LRCLIB lyricsfile records and mirrors
  `extension/lyrics_parse.js`.
- `src/backend/services/`:
  - `preprocess/`: cache, worker, download, POT server, stems, ASR providers,
    lyrics pipeline and public `PreprocessManager` facade
  - `spotify/`: capture manager/cache/foreground/background/finalize/session,
    routing, desktop audio helpers and public facades
  - `separator/`: separator weights, offline separation, streaming separator
  - `remote_cache/`: HTTP server/client and protocol for sharing caches
  - `browser_link.py`, `position_bridge.py`: commands, acknowledgements and
    heartbeat of the browser extension, and the loopback HTTP server for them
  - `cache_base.py`, `remote_mirror.py`, `json_io.py`: cache bookkeeping,
    remote mirroring and atomic metadata shared by the preprocess and Spotify
    caches
  - `romanization/`: language-specific romanizers behind the existing package API
  - `roformer/`: vendored MSST model code (kept untouched; under 1000-line hard cap)
- `src/ui/qt/`: PySide6 UI split into theme, reusable widgets, panel builders,
  snapshot formatting, controller helpers and `Menu`.
- `src/vr/live/`: live VR separator, mix controller, loopback harness and device CLI.
- `extension/`: Chrome/Chromium content scripts split into `lyrics_parse.js`,
  `lyrics_lrclib.js`, `lyrics_cc.js`, `lyrics_llm.js`,
  `lyrics_diarization.js`, `lyrics_gemini_common.js`, `lyrics_gemini_util.js`,
  `lyrics_gemini_text.js`, `lyrics_gemini_align.js`, `lyrics_gemini_map.js`,
  `lyrics_gemini_correct.js`,
  `lyrics_gemini_download.js`, `lyrics.js`,
  `content_state.js`, `content_controls.js`, `content_render.js`,
  `content.js`, plus `romanization*.js`; load order is declared in
  `manifest.json`. The app link is separate from the lyrics code:
  `background_link.js` (service worker) and `content_link.js`.

## Compatibility facades

Historical import paths remain stable while callers migrate:

- `backend.player_core.RandomPlayer`
- `backend.player_core_desktop.RandomPlayer`
- `backend.services.preprocess` package (`PreprocessManager`)
- `backend.services.lyrics_llm`
- `backend.services.lyrics_render`
- `backend.services.spotify_capture`
- `backend.services.spotify_audio` / `backend.services.app_audio`
- `backend.services.karaoke_sep`
- `backend.services.mpv_sync_player`
- `backend.services.romanization` package
- `backend.services.mpv_ipc` / `backend.services.asr_config`
- `ui.menu_window_qt.Menu`
- `vr.rt_audio_harness` facade/CLI

New code should import from the specific implementation module; facades are
for backwards compatibility and tests. Imports use package names rooted at
`src/` (e.g. `from backend.core.queue import ...`).

## File-size policy

- **Hard cap: 1,000 physical lines per source file.**
- **Preferred target: under 500 lines** for first-party Python modules.
- Vendored `src/backend/services/roformer/` files are exempt from the preferred
  500-line advisory but still obey the 1,000-line hard cap.

Enforce locally with:

```bash
venv\Scripts\python.exe scripts\check_architecture.py --soft-500
venv\Scripts\python.exe -m unittest tests.test_architecture
```

At the time of the refactor there are **0 source files over 500 lines**
(first-party code) and **0 over 1,000**; the two vendored RoFormer model files
remain intact under the hard cap.

The checker also verifies that domain modules do not import UI or
service internals, and UI modules do not import `backend.core`/`backend.playback`
internals directly. `tests/test_architecture.py` enforces both the hard and
preferred limits, plus layer boundaries.

## Threading and state ownership

- One worker thread (`PlaybackWorker`) owns the playback state. The GUI, mpv
  callbacks, timers, the Spotify poller and the extension bridge only queue
  commands (`request_next`, `request_toggle_pause`, `notify_track_ended`, ...);
  these return at once.
- Every change of track gets a new session token. An end-of-track event carries
  the token it was created for and is ignored once that is stale.
- Waits and slow calls made while loading a song are interruptible
  (`sleep` / `wait_call`): a newer Next, Play, Stop or shutdown raises
  `Superseded`, and the load is abandoned.
- Shutdown is bounded: if a command hangs, audio routing is still restored.
- Queue, cache, ASR model loading and background capture are protected by their
  own locks; UI commands go through player methods (`move_track`,
  `move_track_to_next`, `delete_track_cache`, etc.).
- Some facades are also patch points. The lookup helpers in
  `src/backend/services/preprocess/common.py`,
  `src/backend/services/spotify/compat.py` and
  `src/backend/services/separator/_compat.py` resolve names on the facade at
  call time, so implementation modules do not import the facades.

## Browser playback

The app never automates windows or keystrokes. The extension's service worker
runs one long poll (`POST /sytktv/poll`) that carries its heartbeat and command
results and returns commands (`open`, `toggle`, `close`); content scripts report
transport state through it to `POST /sytktv/position`. Only the tab the app
opened is ever controlled. `src/backend/services/browser_link.py` holds the
shared state, `src/backend/services/position_bridge.py` serves it on
`127.0.0.1`, and `src/backend/playback/browser.py` is the player's side.

## Test entrypoints

```bash
venv\Scripts\python.exe scripts\check_architecture.py --soft-500
venv\Scripts\python.exe -m unittest discover -s tests -v
```

The unittest run also runs the extension's Node tests (skipped without `node`):

- `tests/extension_link.test.js` and `tests/extension_content_link.test.js`
  (app link), through `tests/test_extension_link_js.py`
- `tests/extension_diarization.test.js`, through
  `tests/test_extension_diarization_js.py`
- `tests/lyrics_parity.test.js`, through `tests/test_lyrics_parity.py`, which
  runs the cases in `tests/fixtures/lyrics_parity` against both the Python and
  the extension lyrics code

The Python tests cover architecture limits and layer boundaries, playback
ordering, the worker, track ends, the browser link, Spotify control, polling,
startup, playlists and capture completeness, the queue, the caches (including
remote and mirrored), configs, lyrics and romanization, model loading safety,
and the UI layout. `tests/playback_fakes.py` provides the fake player used by
the playback tests.
