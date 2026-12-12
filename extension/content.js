// SYTKTV Lyrics content script: synced lyric overlay inside the YouTube
// player (so it survives fullscreen), clocked by the <video> element.
// Settings (enabled/layout/size/auto-scroll/offsets) live in
// chrome.storage.local and are edited from the extension popup or the
// hover control bar above the lyrics. The ×/hide button only hides the
// overlay for the current video (a "♪ Lyrics" pill brings it back);
// the popup toggle is the persistent master switch.
(function () {
  "use strict";
  if (window.__sytktvLyricsLoaded) return;
  window.__sytktvLyricsLoaded = true;

  const STYLE_ID = "sytktv-lyrics-style";
  const OVERLAY_ID = "sytktv-lyrics-overlay";
  const PILL_ID = "sytktv-lyrics-show";
  const DEFAULT_PARSE_ENDPOINT = "";
  const DEFAULT_SETTINGS = { enabled: true, mode: 1, size: 1.0, autoScroll: true, globalOffsetMs: 0, source: "auto", highlight: true, parseEndpoint: DEFAULT_PARSE_ENDPOINT, geminiApiKey: "" };
  // The local-bridge parse endpoint was retired (direct Google calls from
  // the extension are the supported path now): migrate stored values of
  // the old local default to "" (disabled unless a key is set); the
  // literal "off" also disables LLM parsing.
  function normalizeParseEndpoint(v) {
    const s = v === undefined || v === null ? "" : String(v).trim();
    if (s === "http://127.0.0.1:8765/sytktv") return "";
    return s;
  }
  const SIZE_STEPS = [0.9, 1.0, 1.25, 1.6, 2.2, 2.8, 3.5, 4.5];
  const state = {
    videoId: null,
    lyrics: null,
    loadDone: false,
    metaTitle: null,
    metaHealed: false,
    loading: false,
    lastSig: null,
    hidden: false,
    sourceOverride: "", // per-video dropdown choice: "" (auto) | "lrc" | "cc:<langCode>"
    settings: { ...DEFAULT_SETTINGS },
    videoOffsets: {},
    settingsLoaded: false,
  };

  function storageGet(keys) {
    return new Promise((resolve) => {
      if (globalThis.chrome && globalThis.chrome.storage && globalThis.chrome.storage.local) {
        globalThis.chrome.storage.local.get(keys, (res) => resolve(res || {}));
      } else {
        resolve({});
      }
    });
  }

  function storageSet(obj) {
    if (globalThis.chrome && globalThis.chrome.storage && globalThis.chrome.storage.local) {
      globalThis.chrome.storage.local.set(obj);
    }
  }

  function persistSettings() {
    storageSet({ sytktvSettings: state.settings });
  }

  function persistVideoOffsets() {
    storageSet({ sytktvVideoOffsets: state.videoOffsets });
  }

  async function loadSettings() {
    const res = await storageGet(["sytktvSettings", "sytktvVideoOffsets"]);
    if (res.sytktvSettings) state.settings = { ...DEFAULT_SETTINGS, ...res.sytktvSettings };
    state.settings.parseEndpoint = normalizeParseEndpoint(state.settings.parseEndpoint);
    if (!["auto", "lrclib", "cc", "off"].includes(state.settings.source)) state.settings.source = "auto"; // legacy "musixmatch" etc.
    if (res.sytktvVideoOffsets) state.videoOffsets = res.sytktvVideoOffsets;
    state.settingsLoaded = true;
    state.lastSig = null; // force rebuild on next render
  }

  if (globalThis.chrome && globalThis.chrome.storage && globalThis.chrome.storage.onChanged) {
    globalThis.chrome.storage.onChanged.addListener((changes, area) => {
      if (area !== "local") return;
      if (changes.sytktvSettings || changes.sytktvVideoOffsets) {
        const wasEnabled = state.settings.enabled;
        const wasSource = state.settings.source;
        const wasEndpoint = state.settings.parseEndpoint;
        loadSettings().then(() => {
          if ((!wasEnabled && state.settings.enabled) || wasSource !== state.settings.source || wasEndpoint !== state.settings.parseEndpoint) {
            loadForCurrentVideo(true);
          }
        });
      }
    });
  }

  function effectiveOffsetMs() {
    const perVideo = state.videoId ? state.videoOffsets[state.videoId] || 0 : 0;
    return (state.settings.globalOffsetMs || 0) + perVideo;
  }

  function ensureStyle() {
    if (document.getElementById(STYLE_ID)) return;
    const style = document.createElement("style");
    style.id = STYLE_ID;
    style.textContent = [
      "#sytktv-lyrics-overlay{position:absolute;left:0;width:100%;bottom:16%;text-align:center;pointer-events:none;z-index:70;font-family:Roboto,Arial,sans-serif}",
      ".sytktv-lines{display:flex;flex-direction:column;align-items:center;gap:.14em}",
      ".sytktv-lyric{display:inline-block;position:relative;z-index:0;max-width:100%;overflow-wrap:break-word;color:rgba(255,255,255,.72);line-height:1.35;text-shadow:-.04em 0 0 rgba(0,0,0,.9),.04em 0 0 rgba(0,0,0,.9),0 -.04em 0 rgba(0,0,0,.9),0 .04em 0 rgba(0,0,0,.9),-.04em -.04em 0 rgba(0,0,0,.9),.04em -.04em 0 rgba(0,0,0,.9),-.04em .04em 0 rgba(0,0,0,.9),.04em .04em 0 rgba(0,0,0,.9),0 2px 6px rgba(0,0,0,.95),0 0 14px rgba(0,0,0,.8);white-space:pre-line;background:rgba(0,0,0,.45);padding:.08em .45em;border-radius:.3em}",
      ".sytktv-lyric.current{color:#fff;font-weight:600}",
      ".sytktv-lyric-sung{position:absolute;left:0;top:0;width:100%;height:100%;box-sizing:border-box;padding:.08em .45em;overflow:hidden;color:#60a5fa;text-shadow:-.04em 0 0 rgba(29,78,216,.95),.04em 0 0 rgba(29,78,216,.95),0 -.04em 0 rgba(29,78,216,.95),0 .04em 0 rgba(29,78,216,.95),-.04em -.04em 0 rgba(29,78,216,.95),.04em -.04em 0 rgba(29,78,216,.95),-.04em .04em 0 rgba(29,78,216,.95),.04em .04em 0 rgba(29,78,216,.95),0 0 .18em rgba(59,130,246,.65);pointer-events:none}",
      ".sytktv-lyric-sung rt{color:#93c5fd}",
      ".sytktv-lyric ruby{ruby-position:above}",
      ".sytktv-lyric rt{font-weight:400;color:rgba(255,255,255,.62);white-space:nowrap;line-height:1}",
      ".sytktv-lyric.current rt{color:rgba(255,255,255,.88)}",
      ".sytktv-controls{position:absolute;bottom:-56px;left:50%;transform:translateX(-50%);display:flex;gap:8px;align-items:center;opacity:0;transition:opacity .15s;pointer-events:none;white-space:nowrap}",
      "#sytktv-lyrics-overlay:hover .sytktv-controls, #sytktv-lyrics-overlay.show-controls .sytktv-controls{opacity:1}",
      ".sytktv-controls button{pointer-events:auto;background:rgba(0,0,0,.55);color:#fff;border:1px solid rgba(255,255,255,.25);border-radius:12px;padding:6px 16px;font-size:24px;cursor:pointer}",
      ".sytktv-controls button:hover{background:rgba(0,0,0,.85)}",
      ".sytktv-controls button.active{background:rgba(255,255,255,.85);color:#111}",
      ".sytktv-controls select{pointer-events:auto;background:rgba(0,0,0,.55);color:#fff;border:1px solid rgba(255,255,255,.25);border-radius:12px;padding:6px 12px;font-size:24px;cursor:pointer;max-width:380px}",
      ".sytktv-offset-val{color:#fff;font-size:24px;text-shadow:0 1px 4px #000;min-width:104px}",
      "#sytktv-lyrics-show{position:absolute;right:14px;bottom:16%;z-index:70;pointer-events:auto;background:rgba(0,0,0,.55);color:#fff;border:1px solid rgba(255,255,255,.3);border-radius:999px;padding:10px 22px;font-size:20px;cursor:pointer;font-family:Roboto,Arial,sans-serif}",
      "#sytktv-lyrics-show:hover{background:rgba(0,0,0,.85)}",
    ].join("\n");
    document.documentElement.appendChild(style);
  }

  function playerElement() {
    return (
      document.querySelector("#movie_player") ||
      document.querySelector("#shorts-player") ||
      document.querySelector("ytd-player") ||
      document.body
    );
  }

  function onControlsClick(e) {
    const btn = e.target.closest ? e.target.closest("button[data-action]") : null;
    if (!btn) return;
    const action = btn.getAttribute("data-action");
    if (action === "hide") {
      state.hidden = true; // session-only; popup toggle remains the master switch
    } else if (action === "mode") {
      state.settings.mode = (state.settings.mode % 3) + 1;
      persistSettings();
    } else if (action === "sizeDown" || action === "sizeUp") {
      let idx = SIZE_STEPS.reduce((best, v, i) => (Math.abs(v - state.settings.size) < Math.abs(SIZE_STEPS[best] - state.settings.size) ? i : best), 0);
      idx = Math.max(0, Math.min(SIZE_STEPS.length - 1, idx + (action === "sizeUp" ? 1 : -1)));
      state.settings.size = SIZE_STEPS[idx];
      persistSettings();
    } else if (action === "offsetDown" || action === "offsetUp") {
      if (!state.videoId) return;
      // Pointer hold-to-repeat handles mouse/touch (see onOffsetPointerDown);
      // swallow the click that follows a hold. Keyboard clicks (no recent
      // pointerdown) still apply a single step.
      if (Date.now() - offsetHoldLastAt < 600) return;
      applyOffsetStep(action === "offsetUp" ? 250 : -250);
    } else if (action === "autoscroll") {
      state.settings.autoScroll = state.settings.autoScroll === false ? true : false;
      persistSettings();
    } else if (action === "highlight") {
      state.settings.highlight = state.settings.highlight === false ? true : false;
      persistSettings();
    }
    state.lastSig = null;
  }

  // Hold-to-repeat for the ±250ms offset buttons: pointerdown steps
  // immediately, then repeats every 60ms until release. Offsets are
  // unclamped (no ±10s limit).
  let offsetHoldTimer = null;
  let offsetHoldLastAt = 0;
  function applyOffsetStep(delta) {
    if (!state.videoId) return;
    const cur = state.videoOffsets[state.videoId] || 0;
    state.videoOffsets[state.videoId] = cur + delta;
    persistVideoOffsets();
  }
  function onOffsetPointerDown(e) {
    const btn = e.target && e.target.closest ? e.target.closest("button[data-action]") : null;
    if (!btn) return;
    const action = btn.getAttribute("data-action");
    if (action !== "offsetDown" && action !== "offsetUp") return;
    offsetHoldLastAt = Date.now();
    const delta = action === "offsetUp" ? 250 : -250;
    applyOffsetStep(delta);
    clearInterval(offsetHoldTimer);
    offsetHoldTimer = setInterval(() => applyOffsetStep(delta), 150);
  }
  function onOffsetPointerEnd() {
    if (offsetHoldTimer) {
      clearInterval(offsetHoldTimer);
      offsetHoldTimer = null;
    }
    offsetHoldLastAt = Date.now(); // swallow the click that follows release
  }

  const CONTROLS_HTML =
    '<div class="sytktv-controls">' +
    '<button data-action="hide" title="Hide lyrics (this video)">×</button>' +
    '<select data-action-source title="Lyrics source for this video"><option value="">Auto</option></select>' +
    '<button data-action="mode" title="Lines shown">1 line</button>' +
    '<button data-action="sizeDown" title="Smaller">A−</button>' +
    '<button data-action="sizeUp" title="Larger">A+</button>' +
    '<button data-action="offsetDown" title="Lyrics earlier">−250ms</button>' +
    '<span class="sytktv-offset-val">0 ms</span>' +
    '<button data-action="offsetUp" title="Lyrics later">+250ms</button>' +
    '<button data-action="autoscroll" title="Auto-scroll plain lyrics">⇅</button>' +
    '<button data-action="highlight" title="Karaoke highlight progress">✦</button>' +
    "</div>";

  function ensureOverlay() {
    ensureStyle();
    const player = playerElement();
    let box = document.getElementById(OVERLAY_ID);
    if (!box || box.parentElement !== player) {
      if (box) box.remove();
      box = document.createElement("div");
      box.id = OVERLAY_ID;
      box.innerHTML = CONTROLS_HTML + '<div class="sytktv-lines"></div>';
      box.addEventListener("click", onControlsClick);
      box.addEventListener("pointerdown", onOffsetPointerDown);
      box.addEventListener("change", onSourceChange);
      player.appendChild(box);
      state.lastSig = null; // fresh box must be repopulated
      if (state.videoId) refreshSourceOptions(state.videoId);
    }
    let pill = document.getElementById(PILL_ID);
    if (!pill || pill.parentElement !== player) {
      if (pill) pill.remove();
      pill = document.createElement("button");
      pill.id = PILL_ID;
      pill.textContent = "♪ Lyrics";
      pill.title = "Show lyrics";
      pill.addEventListener("click", () => {
        state.hidden = false;
        state.lastSig = null;
      });
      pill.style.display = "none";
      player.appendChild(pill);
    }
    return { box, pill };
  }

  function onSourceChange(e) {
    const sel = e.target && e.target.closest ? e.target.closest("[data-action-source]") : null;
    if (!sel) return;
    state.sourceOverride = sel.value || "";
    console.info("[sytktv-lyrics] source override for this video:", state.sourceOverride || "(auto)");
    loadForCurrentVideo(true);
  }

  // Populate the source dropdown for the current video: Auto, LRC synced,
  // and one entry per available caption language.
  async function refreshSourceOptions(id) {
    const box = document.getElementById(OVERLAY_ID);
    const sel = box && box.querySelector("[data-action-source]");
    if (!sel) return;
    let tracks = [];
    try {
      tracks = await globalThis.SYTKTVLyrics._internals.loadCaptionTracks(id);
    } catch (e) {
      tracks = [];
    }
    if (state.videoId !== id) return;
    const langName = (code) => {
      try {
        return new Intl.DisplayNames(["en"], { type: "language" }).of(code) || code;
      } catch (e) {
        return code;
      }
    };
    const escAttr = (s) => String(s).replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
    let opts = '<option value="">Auto</option><option value="lrc">LRC synced</option>';
    const seen = new Set();
    for (const t of tracks || []) {
      const code = t.languageCode;
      if (!code || seen.has(code)) continue;
      seen.add(code);
      const hasManual = tracks.some((x) => x.languageCode === code && x.kind !== "asr");
      opts += `<option value="cc:${escAttr(code)}">CC \u00b7 ${escAttr(langName(code))}${hasManual ? "" : " (ASR)"}</option>`;
    }
    sel.innerHTML = opts;
    sel.value = state.sourceOverride || "";
  }

  function refreshControlLabels(box) {
    const modeBtn = box.querySelector('[data-action="mode"]');
    if (modeBtn) modeBtn.textContent = `${state.settings.mode} line${state.settings.mode > 1 ? "s" : ""}`;
    const autoBtn = box.querySelector('[data-action="autoscroll"]');
    if (autoBtn) autoBtn.classList.toggle("active", state.settings.autoScroll !== false);
    const hlBtn = box.querySelector('[data-action="highlight"]');
    if (hlBtn) hlBtn.classList.toggle("active", state.settings.highlight !== false);
    const srcSel = box.querySelector("[data-action-source]");
    if (srcSel && srcSel.value !== (state.sourceOverride || "") && srcSel.innerHTML) {
      srcSel.value = state.sourceOverride || "";
    }
    const offVal = box.querySelector(".sytktv-offset-val");
    if (offVal) {
      const ms = effectiveOffsetMs();
      offVal.textContent = (ms > 0 ? "+" : "") + ms + " ms";
    }
  }

  function getVideoId() {
    const v = new URLSearchParams(location.search).get("v");
    if (v) return v;
    const parts = location.pathname.split("/").filter(Boolean);
    if (parts[0] === "shorts" && parts[1]) return parts[1];
    return null;
  }

  function getVideoEl() {
    return document.querySelector("video.html5-main-video") || document.querySelector("video");
  }

  function getMetadata() {
    const titleEl = document.querySelector("h1.ytd-watch-metadata yt-formatted-string");
    const title = (titleEl && titleEl.textContent.trim()) || document.title.replace(/\s*-\s*YouTube\s*$/, "");
    const channelEl =
      document.querySelector("#owner ytd-channel-name a") ||
      document.querySelector("ytd-video-owner-renderer #channel-name a") ||
      document.querySelector("#channel-name a");
    const video = getVideoEl();
    const descEl = document.querySelector("#description-inline-expander") || document.querySelector("#description");
    return {
      title,
      videoId: getVideoId(),
      description: descEl ? descEl.textContent.trim().slice(0, 1500) : "",
      artist: channelEl ? channelEl.textContent.trim() : "",
      duration: video && Number.isFinite(video.duration) ? video.duration : null,
    };
  }

  function renderLines() {
    const { box, pill } = ensureOverlay();
    if (!state.settings.enabled) {
      box.style.display = "none";
      pill.style.display = "none";
      return;
    }
    if (state.hidden) {
      box.style.display = "none";
      pill.style.display = "";
      return;
    }
    box.style.display = "";
    pill.style.display = "none";
    refreshControlLabels(box);

    const lyrics = state.lyrics;
    if (!lyrics || !lyrics.lines || !lyrics.lines.length) {
      // Show a notice once the fetch for this video has finished (and
      // found nothing) instead of leaving a mysteriously empty overlay.
      if (!state.loadDone) return;
      const linesEl = box.querySelector(".sytktv-lines");
      if (!linesEl) return;
      const sig = "__nolyrics__|" + (state.settings.size || 1);
      if (sig === state.lastSig) return;
      state.lastSig = sig;
      const px = Math.round(16 * (state.settings.size || 1));
      linesEl.innerHTML = `<div class="sytktv-lyric" style="font-size:${px}px">♪ No lyrics found for this video</div>`;
      return;
    }
    const video = getVideoEl();
    const pos = video ? video.currentTime : 0;
    const duration = video && Number.isFinite(video.duration) ? video.duration : null;
    const effectivePos = Math.max(0, pos - effectiveOffsetMs() / 1000);
    const windowLines = globalThis.SYTKTVLyrics._internals.pickLine(
      lyrics,
      effectivePos,
      duration,
      state.settings.mode,
      state.settings.autoScroll
    );
    const sig =
      windowLines.map((l) => (l.current ? ">" : "<") + l.text).join("\u0000") +
      "|" + state.settings.mode + "|" + state.settings.size + "|" + (state.settings.highlight !== false ? 1 : 0);
    const linesEl = box.querySelector(".sytktv-lines");
    if (!linesEl) return;
    if (sig !== state.lastSig) {
      state.lastSig = sig;
      const scale = state.settings.size || 1.0;
      const romaji = globalThis.SYTKTVRomaji;
      const esc = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
      linesEl.innerHTML = windowLines
        .map((l) => {
          const px = Math.round((l.current ? 28 : 20) * scale);
          const body =
            l.words && l.words.length
              ? l.words.map((w) => `<span class="sytktv-word">${romaji ? romaji.annotate(w.text) : esc(w.text)}</span>`).join("")
              : romaji
                ? romaji.annotate(l.text)
                : esc(l.text);
          // Karaoke wipe: a duplicate blue layer clipped by a moving
          // vertical edge (clip-path), so glyphs turn blue mid-character
          // as the edge passes. Updated per tick below without rebuilds.
          const sung =
            l.current && state.settings.highlight !== false && l.progress != null
              ? `<span class="sytktv-lyric-sung" aria-hidden="true">${body}</span>`
              : "";
          return `<div class="sytktv-lyric${l.current ? " current" : ""}" style="font-size:${px}px">${body}${sung}</div>`;
        })
        .join("");
    }
    applyProgressClip(windowLines.find((l) => l.current));
  }

  // Move the karaoke clip edge for the current entry (style write only,
  // no DOM rebuild). Called from renderLines and the rAF fast loop.
  function applyProgressClip(cur) {
    if (state.settings.highlight === false || !cur || cur.progress == null) return;
    const box = document.getElementById(OVERLAY_ID);
    const sungEl = box && box.querySelector(".sytktv-lyric.current .sytktv-lyric-sung");
    if (!sungEl) return;
    const pct = Math.round(Math.min(1, Math.max(0, cur.progress)) * 100);
    const clip = `inset(0 ${100 - pct}% 0 0)`;
    if (sungEl.style.clipPath !== clip) sungEl.style.clipPath = clip;
  }

  // Fast progress loop: the 100ms tick is too coarse for a smooth wipe
  // (10fps steps). rAF runs at display refresh while the tab is visible
  // and pauses automatically when hidden — and only recomputes the
  // pickLine window + clip style, no DOM rebuilds or metadata queries.
  function progressLoop() {
    try {
      if (state.lyrics && state.lyrics.synced && state.settings.enabled && !state.hidden && state.settings.highlight !== false) {
        const video = getVideoEl();
        if (video) {
          const effectivePos = Math.max(0, video.currentTime - effectiveOffsetMs() / 1000);
          const wl = globalThis.SYTKTVLyrics._internals.pickLine(
            state.lyrics,
            effectivePos,
            video.duration || null,
            state.settings.mode,
            state.settings.autoScroll
          );
          applyProgressClip(wl.find((l) => l.current));
        }
      }
    } catch (e) { /* never let the loop die */ }
    requestAnimationFrame(progressLoop);
  }

  // Wait until the DOM title stops changing (YouTube swaps it during SPA
  // navigation, sometimes original-script first and localized form after).
  async function waitForStableTitle(meta, maxMs = 2000) {
    let prev = meta.title || "";
    const t0 = Date.now();
    while (Date.now() - t0 < maxMs) {
      await new Promise((r) => setTimeout(r, 200));
      const cur = getMetadata();
      if (cur.title && cur.title === prev) return cur;
      prev = cur.title || prev;
    }
    return getMetadata();
  }

  async function loadForCurrentVideo(force) {
    const id = getVideoId();
    if (!id) return;
    let meta = getMetadata();
    if (id === state.videoId && !force) {
      // SPA race heal: the fetch for this video may have started before
      // YouTube swapped the title DOM, caching the previous video's
      // lyrics under this videoId. If the DOM title now differs from the
      // title the fetch used, refetch with fresh metadata — at most once
      // per video (titles can oscillate between original/localized forms,
      // and repeated heal refetches restart the whole slow pipeline).
      const stale = !state.metaHealed && !state.loading && meta.title && state.metaTitle && meta.title !== state.metaTitle;
      if (!stale) return;
      state.metaHealed = true;
    }
    if (state.loading && state.videoId === id) return;
    const isNewVideo = id !== state.videoId;
    if (isNewVideo) {
      state.hidden = false; // new video starts visible
      state.sourceOverride = ""; // per-video dropdown choice resets
      state.metaHealed = false;
      // Per-video offset resets on every new play (global offset setting
      // is untouched — it's a deliberate persistent preference).
      if (state.videoOffsets[id]) {
        delete state.videoOffsets[id];
        persistVideoOffsets();
      }
      ccRetry.attempts = 0;
      ccRetry.nextAt = 0;
    }
    state.videoId = id;
    // Same-video refetch (heal/dropdown): keep current lyrics on screen
    // until the new result lands instead of blanking for seconds.
    if (isNewVideo) state.lyrics = null;
    if (isNewVideo) state.loadDone = false;
    state.metaTitle = meta.title || null;
    state.lastSig = null;
    if (!state.settings.enabled) return;
    if (isNewVideo) {
      meta = await waitForStableTitle(meta);
      state.metaTitle = meta.title || null;
      if (state.videoId !== id) return; // navigated away while settling
    }
    state.loading = true;
    let result = null;
    const override = state.sourceOverride || "";
    const pref = override === "lrc" ? "lrc" : override.startsWith("cc:") ? "cc" : state.settings.source;
    try {
      result = await globalThis.SYTKTVLyrics.fetchLyrics(meta, pref, {
        parseEndpoint: state.settings.parseEndpoint || "",
        geminiApiKey: state.settings.geminiApiKey || "",
        ccLanguage: override.startsWith("cc:") ? override.slice(3) : "",
      });
    } catch (e) {
      result = null;
    }
    state.loading = false;
    if (state.videoId !== id) return; // navigated away mid-fetch
    state.lyrics = result;
    state.loadDone = true;
    refreshSourceOptions(id);
  }

  // Report transport changes (seek / pause / ended / video change) to the
  // SYTKTV Python app's loopback bridge so its autoplay timer + sync clock
  // stay correct when the user manipulates the YouTube UI directly instead
  // of the SYTKTV UI. Fire-and-forget: silently no-ops when the app isn't
  // running. text/plain keeps it a CORS "simple request" (no preflight).
  const posState = { videoId: null, lastPos: 0, lastAt: 0, lastPaused: null, endedSent: false };
  function reportPosition() {
    const video = getVideoEl();
    const id = getVideoId();
    if (!video || !id) return;
    const now = performance.now();
    const pos = video.currentTime || 0;
    const paused = !!video.paused;
    const ended = !!video.ended;
    let changed = false;
    if (id !== posState.videoId) {
      posState.videoId = id;
      posState.endedSent = false;
      changed = true;
    } else {
      const expected = posState.lastPos + (posState.lastPaused ? 0 : (now - posState.lastAt) / 1000);
      if (!paused && Math.abs(pos - expected) > 1.0) changed = true; // seek
      if (paused !== posState.lastPaused) changed = true;
      if (ended && !posState.endedSent) changed = true;
    }
    posState.lastPos = pos;
    posState.lastAt = now;
    posState.lastPaused = paused;
    if (ended) posState.endedSent = true;
    if (!changed) return;
    fetch("http://127.0.0.1:8765/sytktv/position", {
      method: "POST",
      headers: { "Content-Type": "text/plain" },
      body: JSON.stringify({ videoId: id, currentTime: pos, duration: video.duration || null, paused, ended }),
    }).catch(() => {});
  }

  // CC retry: timedtext needs the player's PO token, which only appears
  // after the player itself fetches captions (e.g. user toggles CC on,
  // sometimes only well after load). If the initial fetch found no lyrics,
  // re-check every ~2s (bounded) and retry the CC fetch once a token is
  // available. Track list is cached per video, so retries are cheap.
  const ccRetry = { attempts: 0, nextAt: 0, inflight: false };
  function maybeRetryCC() {
    if (!state.loadDone || state.lyrics || ccRetry.inflight) return;
    if (state.settings.source === "off" || state.settings.source === "lrclib") return;
    const now = Date.now();
    if (now < ccRetry.nextAt || ccRetry.attempts >= 15) return;
    ccRetry.nextAt = now + 2000;
    ccRetry.attempts++;
    const internals = globalThis.SYTKTVLyrics && globalThis.SYTKTVLyrics._internals;
    if (!internals || !internals.harvestPot || !internals.harvestPot()) return;
    const id = getVideoId();
    if (!id || id !== state.videoId) return;
    ccRetry.inflight = true;
    const meta = getMetadata();
    globalThis.SYTKTVLyrics.fetchLyrics(meta, "cc", {})
      .then((cc) => {
        if (cc && state.videoId === id) {
          state.lyrics = cc;
          state.lastSig = null;
        }
      })
      .catch(() => {})
      .finally(() => { ccRetry.inflight = false; });
  }

  function tick() {
    loadForCurrentVideo(false);
    renderLines();
    reportPosition();
    maybeRetryCC();
  }

  // The overlay is pointer-events:none (clicks pass through to the video),
  // so CSS :hover never fires over the text. Track the mouse against the
  // lyric text / controls rects instead and toggle a class.
  function updateHoverControls(e) {
    const box = document.getElementById(OVERLAY_ID);
    if (!box || box.style.display === "none") return;
    const linesEl = box.querySelector(".sytktv-lines");
    const controlsEl = box.querySelector(".sytktv-controls");
    if (!linesEl) return;
    const inRect = (r) => r && e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom;
    // Overlay is full-width now (for line wrapping); hover-show based on
    // the actual lyric line rects, not the whole strip.
    const lineRects = linesEl.querySelectorAll(".sytktv-lyric");
    let show = controlsEl && inRect(controlsEl.getBoundingClientRect());
    for (const lr of lineRects) {
      if (inRect(lr.getBoundingClientRect())) { show = true; break; }
    }
    box.classList.toggle("show-controls", !!show);
  }
  document.addEventListener("mousemove", updateHoverControls, { passive: true });
  document.addEventListener("pointerup", onOffsetPointerEnd);
  document.addEventListener("pointercancel", onOffsetPointerEnd);
  document.documentElement.addEventListener("mouseleave", () => {
    const box = document.getElementById(OVERLAY_ID);
    if (box) box.classList.remove("show-controls");
  });

  document.addEventListener("yt-navigate-finish", () => loadForCurrentVideo(true));
  setInterval(tick, 100);
  if (typeof requestAnimationFrame === "function") requestAnimationFrame(progressLoop);
  loadSettings().then(() => loadForCurrentVideo(true));

  globalThis.SYTKTVContent = {
    _internals: { loadForCurrentVideo, tick, getMetadata, getState: () => state, normalizeParseEndpoint, DEFAULT_PARSE_ENDPOINT },
  };
})();
