// SYTKTV Lyrics content script controls: overlay buttons, offset hold-repeat,
// source dropdown population, control labels, and hover control visibility.
(function () {
  "use strict";
  const C = globalThis.__sytktvContentParts || (globalThis.__sytktvContentParts = {});
  const {
    state, SIZE_STEPS, OVERLAY_ID, persistSettings, persistVideoOffsets,
    effectiveOffsetMs,
  } = C;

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
  // immediately, then repeats every 150ms until release. Offsets are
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

  function onSourceChange(e) {
    const sel = e.target && e.target.closest ? e.target.closest("[data-action-source]") : null;
    if (!sel) return;
    state.sourceOverride = sel.value || "";
    console.info("[sytktv-lyrics] source override for this video:", state.sourceOverride || "(auto)");
    C.loadForCurrentVideo(true);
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
    let opts =
      '<option value="">Auto</option>' +
      '<option value="lrc">LRC synced</option>' +
      '<option value="gemini-download">Gemini download</option>';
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

  Object.assign(C, {
    onControlsClick, onOffsetPointerDown, onOffsetPointerEnd, onSourceChange,
    refreshSourceOptions, refreshControlLabels, updateHoverControls,
  });
})();
