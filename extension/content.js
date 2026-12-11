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
  const DEFAULT_SETTINGS = { enabled: true, mode: 1, size: 1.0, autoScroll: true, globalOffsetMs: 0, source: "auto" };
  const SIZE_STEPS = [0.9, 1.0, 1.25, 1.6, 2.2];
  const state = {
    videoId: null,
    lyrics: null,
    loading: false,
    lastSig: null,
    hidden: false,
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
        loadSettings().then(() => {
          if ((!wasEnabled && state.settings.enabled) || wasSource !== state.settings.source) {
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
      "#sytktv-lyrics-overlay{position:absolute;left:50%;transform:translateX(-50%);bottom:11%;width:fit-content;max-width:88%;text-align:center;pointer-events:none;z-index:70;font-family:Roboto,Arial,sans-serif}",
      ".sytktv-lyric{color:rgba(255,255,255,.72);line-height:1.35;text-shadow:0 2px 6px rgba(0,0,0,.95),0 0 14px rgba(0,0,0,.8);white-space:pre-line}",
      ".sytktv-lyric.current{color:#fff;font-weight:600}",
      ".sytktv-controls{position:absolute;top:-40px;left:50%;transform:translateX(-50%);display:flex;gap:4px;align-items:center;opacity:0;transition:opacity .15s;pointer-events:none;white-space:nowrap}",
      "#sytktv-lyrics-overlay:hover .sytktv-controls, #sytktv-lyrics-overlay.show-controls .sytktv-controls{opacity:1}",
      ".sytktv-controls button{pointer-events:auto;background:rgba(0,0,0,.55);color:#fff;border:1px solid rgba(255,255,255,.25);border-radius:6px;padding:3px 8px;font-size:12px;cursor:pointer}",
      ".sytktv-controls button:hover{background:rgba(0,0,0,.85)}",
      ".sytktv-controls button.active{background:rgba(255,255,255,.85);color:#111}",
      ".sytktv-offset-val{color:#fff;font-size:12px;text-shadow:0 1px 4px #000;min-width:52px}",
      "#sytktv-lyrics-show{position:absolute;right:14px;bottom:11%;z-index:70;pointer-events:auto;background:rgba(0,0,0,.55);color:#fff;border:1px solid rgba(255,255,255,.3);border-radius:999px;padding:6px 14px;font-size:13px;cursor:pointer;font-family:Roboto,Arial,sans-serif}",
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
      const delta = action === "offsetUp" ? 250 : -250;
      const cur = state.videoOffsets[state.videoId] || 0;
      state.videoOffsets[state.videoId] = Math.max(-10000, Math.min(10000, cur + delta));
      persistVideoOffsets();
    } else if (action === "autoscroll") {
      state.settings.autoScroll = state.settings.autoScroll === false ? true : false;
      persistSettings();
    }
    state.lastSig = null;
  }

  const CONTROLS_HTML =
    '<div class="sytktv-controls">' +
    '<button data-action="hide" title="Hide lyrics (this video)">×</button>' +
    '<button data-action="mode" title="Lines shown">1 line</button>' +
    '<button data-action="sizeDown" title="Smaller">A−</button>' +
    '<button data-action="sizeUp" title="Larger">A+</button>' +
    '<button data-action="offsetDown" title="Lyrics earlier">−250ms</button>' +
    '<span class="sytktv-offset-val">0 ms</span>' +
    '<button data-action="offsetUp" title="Lyrics later">+250ms</button>' +
    '<button data-action="autoscroll" title="Auto-scroll plain lyrics">⇅</button>' +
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
      player.appendChild(box);
      state.lastSig = null; // fresh box must be repopulated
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

  function refreshControlLabels(box) {
    const modeBtn = box.querySelector('[data-action="mode"]');
    if (modeBtn) modeBtn.textContent = `${state.settings.mode} line${state.settings.mode > 1 ? "s" : ""}`;
    const autoBtn = box.querySelector('[data-action="autoscroll"]');
    if (autoBtn) autoBtn.classList.toggle("active", state.settings.autoScroll !== false);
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
    return {
      title,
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
    if (!lyrics || !lyrics.lines || !lyrics.lines.length) return;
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
      "|" + state.settings.mode + "|" + state.settings.size;
    if (sig === state.lastSig) return;
    state.lastSig = sig;
    const linesEl = box.querySelector(".sytktv-lines");
    if (!linesEl) return;
    const scale = state.settings.size || 1.0;
    linesEl.innerHTML = windowLines
      .map((l) => {
        const px = Math.round((l.current ? 28 : 20) * scale);
        return `<div class="sytktv-lyric${l.current ? " current" : ""}" style="font-size:${px}px">${l.text.replace(/</g, "&lt;")}</div>`;
      })
      .join("");
  }

  async function loadForCurrentVideo(force) {
    const id = getVideoId();
    if (!id) return;
    if (id === state.videoId && !force) return;
    if (state.loading && state.videoId === id) return;
    if (id !== state.videoId) state.hidden = false; // new video starts visible
    state.videoId = id;
    state.lyrics = null;
    state.lastSig = null;
    if (!state.settings.enabled) return;
    state.loading = true;
    let result = null;
    try {
      result = await globalThis.SYTKTVLyrics.fetchLyrics(getMetadata(), state.settings.source);
    } catch (e) {
      result = null;
    }
    state.loading = false;
    if (state.videoId !== id) return; // navigated away mid-fetch
    state.lyrics = result;
  }

  function tick() {
    loadForCurrentVideo(false);
    renderLines();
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
    const show = inRect(linesEl.getBoundingClientRect()) || (controlsEl && inRect(controlsEl.getBoundingClientRect()));
    box.classList.toggle("show-controls", !!show);
  }
  document.addEventListener("mousemove", updateHoverControls, { passive: true });
  document.documentElement.addEventListener("mouseleave", () => {
    const box = document.getElementById(OVERLAY_ID);
    if (box) box.classList.remove("show-controls");
  });

  document.addEventListener("yt-navigate-finish", () => loadForCurrentVideo(true));
  setInterval(tick, 100);
  loadSettings().then(() => loadForCurrentVideo(true));
})();
