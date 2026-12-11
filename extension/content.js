// SYTKTV Lyrics content script: synced lyric overlay inside the YouTube
// player (so it survives fullscreen), clocked by the <video> element.
// Settings (enabled/layout/size/auto-scroll/offsets) live in
// chrome.storage.local and are edited from the extension popup.
(function () {
  "use strict";
  if (window.__sytktvLyricsLoaded) return;
  window.__sytktvLyricsLoaded = true;

  const STYLE_ID = "sytktv-lyrics-style";
  const DEFAULT_SETTINGS = { enabled: true, mode: 1, size: 1.0, autoScroll: true, globalOffsetMs: 0 };
  const state = {
    videoId: null,
    lyrics: null,
    loading: false,
    lastSig: null,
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

  async function loadSettings() {
    const res = await storageGet(["sytktvSettings", "sytktvVideoOffsets"]);
    if (res.sytktvSettings) state.settings = { ...DEFAULT_SETTINGS, ...res.sytktvSettings };
    if (res.sytktvVideoOffsets) state.videoOffsets = res.sytktvVideoOffsets;
    state.settingsLoaded = true;
    state.lastSig = null;
  }

  if (globalThis.chrome && globalThis.chrome.storage && globalThis.chrome.storage.onChanged) {
    globalThis.chrome.storage.onChanged.addListener((changes, area) => {
      if (area !== "local") return;
      if (changes.sytktvSettings || changes.sytktvVideoOffsets) {
        const wasEnabled = state.settings.enabled;
        loadSettings().then(() => {
          if (!wasEnabled && state.settings.enabled) loadForCurrentVideo(true);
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
      "#sytktv-lyrics-overlay{position:absolute;left:50%;transform:translateX(-50%);bottom:11%;width:min(88%,920px);text-align:center;pointer-events:none;z-index:70;font-family:Roboto,Arial,sans-serif}",
      ".sytktv-lyric{color:rgba(255,255,255,.72);line-height:1.35;text-shadow:0 2px 6px rgba(0,0,0,.95),0 0 14px rgba(0,0,0,.8);white-space:pre-line}",
      ".sytktv-lyric.current{color:#fff;font-weight:600}",
      ".sytktv-lyric-close{position:absolute;top:-34px;right:0;pointer-events:auto;background:rgba(0,0,0,.45);color:#fff;border:none;border-radius:50%;width:26px;height:26px;font-size:16px;line-height:1;cursor:pointer}",
      ".sytktv-lyric-close:hover{background:rgba(0,0,0,.75)}",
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

  function ensureOverlay() {
    ensureStyle();
    const player = playerElement();
    let box = document.getElementById("sytktv-lyrics-overlay");
    if (!box || box.parentElement !== player) {
      if (box) box.remove();
      box = document.createElement("div");
      box.id = "sytktv-lyrics-overlay";
      player.appendChild(box);
    }
    return box;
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

  function setEnabled(enabled) {
    state.settings.enabled = enabled;
    if (globalThis.chrome && globalThis.chrome.storage && globalThis.chrome.storage.local) {
      globalThis.chrome.storage.local.set({ sytktvSettings: state.settings });
    }
  }

  function renderLines() {
    const box = ensureOverlay();
    if (!state.settings.enabled) {
      box.style.display = "none";
      return;
    }
    box.style.display = "";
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
    const scale = state.settings.size || 1.0;
    box.innerHTML =
      '<button class="sytktv-lyric-close" title="Hide lyrics">×</button>' +
      windowLines
        .map((l) => {
          const px = Math.round((l.current ? 28 : 20) * scale);
          return `<div class="sytktv-lyric${l.current ? " current" : ""}" style="font-size:${px}px">${l.text.replace(/</g, "&lt;")}</div>`;
        })
        .join("");
    const closeBtn = box.querySelector(".sytktv-lyric-close");
    if (closeBtn) closeBtn.addEventListener("click", () => setEnabled(false));
  }

  async function loadForCurrentVideo(force) {
    const id = getVideoId();
    if (!id) return;
    if (id === state.videoId && !force) return;
    if (state.loading && state.videoId === id) return;
    state.videoId = id;
    state.lyrics = null;
    state.lastSig = null;
    if (!state.settings.enabled) return;
    state.loading = true;
    let result = null;
    try {
      result = await globalThis.SYTKTVLyrics.fetchLyrics(getMetadata());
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

  document.addEventListener("yt-navigate-finish", () => loadForCurrentVideo(true));
  setInterval(tick, 100);
  loadSettings().then(() => loadForCurrentVideo(true));
})();
