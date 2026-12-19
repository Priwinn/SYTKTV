# SYTKTV Architecture

## Layering

- `backend/domain/`: shared data contracts (Track/WordTimestamp/TranscriptLine).
- `backend/interfaces/`: Protocol interfaces for player commands/state, ASR,
  playback, lyrics rendering and caches.
- `backend/platform/`: platform capability protocols and Windows adapters;
  future macOS adapters belong here behind the same protocols.
- `backend/core/`: player orchestration split by responsibility:
  - `core/player.py`: lifecycle, shutdown, menu/ticker/UI state hooks
  - `core/settings.py`: `.env`/offset persistence and typed setting accessors
  - `core/queue.py`: queue state, play-count tiers, queue-added order, playlists
- `backend/playback/`: transport, mpv/stem playback, browser automation,
  autoplay/position sync, capture controls, VR controls and desktop Spotify API.
  - `playback/mpv/`: mpv discovery, stem engine and synced player
- `backend/lyrics/`: LLM config/quota/Gemini client, metadata parsing, ASR
  correction and timestamp alignment, plus `lyrics/render/` for lyric
  parsing/ruby/fonts/ASS/subtitle selection.
- `backend/services/`:
  - `preprocess/`: cache, worker, download, POT server, stems, ASR providers,
    lyrics pipeline and public `PreprocessManager` facade
  - `spotify/`: capture manager/cache/foreground/background/finalize/session,
    routing, desktop audio helpers and public facades
  - `separator/`: separator weights, offline separation, streaming separator
  - `audio/`: system volume and audio-device helpers
  - `romanization/`: language-specific romanizers behind the existing package API
  - `roformer/`: vendored MSST model code (kept untouched; under 1000-line hard cap)
- `ui/qt/`: PySide6 UI split into theme, reusable widgets, panel builders,
  snapshot formatting, controller helpers and `Menu`.
- `vr/live/`: live VR separator, mix controller, loopback harness and device CLI.
- `extension/`: Chrome/Chromium content scripts split into `lyrics_parse.js`,
  `lyrics_lrclib.js`, `lyrics_cc.js`, `lyrics_llm.js`, `lyrics.js`,
  `content_state.js`, `content_controls.js`, `content_render.js`,
  `content.js`, plus `romanization*.js`; load order is declared in
  `manifest.json`.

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
- `vr.rt_audio_harness_demucs` facade/CLI

New code should import from the specific implementation module; facades are
for backwards compatibility and tests.

## File-size policy

- **Hard cap: 1,000 physical lines per source file.**
- **Preferred target: under 500 lines** for first-party Python modules.
- Vendored `backend/services/roformer/` files are exempt from the preferred
  500-line advisory but still obey the 1,000-line hard cap.

Enforce locally with:

```bash
venv\Scripts\python.exe scripts\check_architecture.py --soft-500
venv\Scripts\python.exe -m unittest tests.test_architecture
```

At the time of the refactor there are **0 source files over 500 lines**
(first-party code) and **0 over 1,000**; the two vendored RoFormer model files
remain intact under the hard cap.

The checker also verifies that domain/interface modules do not import UI or
service internals, and UI modules do not import `backend.core`/`backend.playback`
internals directly. `tests/test_architecture.py` enforces both the hard and
preferred limits, plus layer boundaries.

## Threading and state ownership

- Queue, cache, ASR model loading and background capture remain protected by
  their existing locks; UI commands go through player methods
  (`move_track`, `move_track_to_next`, `delete_track_cache`, etc.) with a
  compatibility fallback for older test doubles.
- Public facades preserve the existing thread-safety and monkeypatch points
  used by background workers and tests. Facade lookup helpers in
  `backend/services/preprocess/common.py`, `backend/services/spotify/compat.py`,
  and `backend/services/separator/_compat.py` preserve historical monkeypatch
  behavior without coupling implementation modules back to the facades.

## Test entrypoints

```bash
venv\Scripts\python.exe scripts\check_architecture.py --soft-500
venv\Scripts\python.exe -m unittest discover -s tests -v
```

`tests/` covers architecture limits/layer boundaries, config/preset
normalization, queue command methods, facade import compatibility, LLM model
priority and parse transport, lyric/ASS rendering, and romanization.
