// SYTKTV Lyrics content script state: settings/storage persistence, live
// storage sync, per-video offsets, and YouTube page metadata helpers.
(function () {
  "use strict";
  const C = globalThis.__sytktvContentParts || (globalThis.__sytktvContentParts = {});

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
            C.loadForCurrentVideo(true);
          }
        });
      }
    });
  }

  function effectiveOffsetMs() {
    const perVideo = state.videoId ? state.videoOffsets[state.videoId] || 0 : 0;
    return (state.settings.globalOffsetMs || 0) + perVideo;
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

  Object.assign(C, {
    STYLE_ID, OVERLAY_ID, PILL_ID, SIZE_STEPS,
    DEFAULT_PARSE_ENDPOINT, normalizeParseEndpoint, state,
    persistSettings, persistVideoOffsets, loadSettings, effectiveOffsetMs,
    getVideoId, getVideoEl, getMetadata,
  });
})();
