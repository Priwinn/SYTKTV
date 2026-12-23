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

  const C = globalThis.__sytktvContentParts;
  const {
    state, OVERLAY_ID, DEFAULT_PARSE_ENDPOINT, normalizeParseEndpoint,
    loadSettings, persistVideoOffsets, getVideoId, getVideoEl, getMetadata,
    refreshSourceOptions, renderLines, progressLoop, updateHoverControls,
    onOffsetPointerEnd,
  } = C;

  function stopGeminiSource() {
    try {
      const L = globalThis.SYTKTVLyrics;
      if (L && typeof L.stopGeminiAudio === "function") return !!L.stopGeminiAudio();
    } catch (e) { /* ignore */ }
    return false;
  }
  let loadSeq = 0;

  // Finish every in-flight extension service (Gemini download/transcribe/
  // correction) and invalidate any pending lyrics load result.
  function stopServices() {
    const stoppedGemini = stopGeminiSource();
    loadSeq++;
    state.loading = false;
    if (stoppedGemini && state.lyrics && state.lyrics.status) {
      state.lyrics = {
        synced: true,
        lines: [[0, "\u266a Gemini services stopped"]],
        source: "gemini-download",
        status: true,
      };
    }
    state.lastSig = null;
    return stoppedGemini;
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
    stopGeminiSource();
    const seq = ++loadSeq;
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
    let streamed = null;
    const override = state.sourceOverride || "";
    const pref = override === "lrc" ? "lrc"
      : override === "gemini-download" ? override
      : override.startsWith("cc:") ? "cc" : state.settings.source;
    const onUpdate = (updated) => {
      if (seq !== loadSeq || state.videoId !== id) return;
      streamed = updated;
      state.lyrics = updated;
      state.lastSig = null;
      state.loadDone = true;
    };
    try {
      result = await globalThis.SYTKTVLyrics.fetchLyrics(meta, pref, {
        parseEndpoint: state.settings.parseEndpoint || "",
        geminiApiKey: state.settings.geminiApiKey || "",
        geminiCorrect: state.settings.geminiCorrect !== false,
        geminiServices: state.settings.geminiServices === true,
        ccLanguage: override.startsWith("cc:") ? override.slice(3) : "",
        onUpdate,
        video: getVideoEl(),
      });
    } catch (e) {
      result = null;
    }
    state.loading = false;
    if (seq !== loadSeq || state.videoId !== id) return; // navigated away mid-fetch
    state.lyrics = streamed || result;
    state.loadDone = true;
    refreshSourceOptions(id);
  }

  C.loadForCurrentVideo = loadForCurrentVideo;
  C.stopServices = stopServices;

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
    const activeSrc = state.sourceOverride || state.settings.source;
    if (["off", "lrclib", "gemini-download"].includes(activeSrc)) return;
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
    if (!state.settings.enabled) {
      // Extension starts disabled: no fetching, bridge reporting, or retries
      // until the user turns it on (and services are started explicitly).
      renderLines();
      return;
    }
    loadForCurrentVideo(false);
    renderLines();
    reportPosition();
    maybeRetryCC();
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
