// SYTKTV Lyrics popup: settings are stored in chrome.storage.local and
// applied live by the content script via storage.onChanged.
(function () {
  "use strict";
  const DEFAULTS = { enabled: true, mode: 1, size: 1.0, autoScroll: true, globalOffsetMs: 0, source: "auto" };
  let settings = { ...DEFAULTS };
  let videoOffsets = {};
  let videoId = null;

  const $ = (id) => document.getElementById(id);
  const els = {
    enabled: $("enabled"),
    mode: $("mode"),
    size: $("size"),
    autoscroll: $("autoscroll"),
    source: $("source"),
    offset: $("offset"),
    offsetVal: $("offsetVal"),
    resetOffset: $("resetOffset"),
    videoOffsetVal: $("videoOffsetVal"),
    videoLabel: $("videoLabel"),
    videoMinus: $("videoMinus"),
    videoPlus: $("videoPlus"),
    videoReset: $("videoReset"),
  };

  function fmtMs(ms) {
    return (ms > 0 ? "+" : "") + ms + " ms";
  }

  function clampOffset(ms) {
    return Math.max(-10000, Math.min(10000, Math.round(ms)));
  }

  function saveSettings() {
    chrome.storage.local.set({ sytktvSettings: settings });
  }

  function saveVideoOffsets() {
    chrome.storage.local.set({ sytktvVideoOffsets: videoOffsets });
  }

  function refreshVideoLabel() {
    const has = !!videoId;
    els.videoMinus.disabled = !has;
    els.videoPlus.disabled = !has;
    els.videoReset.disabled = !has;
    if (!has) {
      els.videoLabel.textContent = "No YouTube tab active";
      els.videoOffsetVal.textContent = "—";
      return;
    }
    els.videoLabel.textContent = "Video: " + videoId;
    els.videoOffsetVal.textContent = fmtMs(videoOffsets[videoId] || 0);
  }

  function parseVideoId(url) {
    try {
      const u = new URL(url);
      const v = u.searchParams.get("v");
      if (v) return v;
      const parts = u.pathname.split("/").filter(Boolean);
      if (parts[0] === "shorts" && parts[1]) return parts[1];
    } catch (e) { /* not a URL */ }
    return null;
  }

  async function init() {
    const res = await chrome.storage.local.get(["sytktvSettings", "sytktvVideoOffsets"]);
    if (res.sytktvSettings) settings = { ...DEFAULTS, ...res.sytktvSettings };
    if (res.sytktvVideoOffsets) videoOffsets = res.sytktvVideoOffsets;

    try {
      const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
      if (tabs && tabs[0] && tabs[0].url) videoId = parseVideoId(tabs[0].url);
    } catch (e) { /* activeTab not granted yet */ }

    els.enabled.checked = !!settings.enabled;
    els.mode.value = String(settings.mode || 1);
    els.size.value = String(settings.size || 1.0);
    els.autoscroll.checked = settings.autoScroll !== false;
    els.source.value = settings.source || "auto";
    els.offset.value = String(settings.globalOffsetMs || 0);
    els.offsetVal.textContent = fmtMs(settings.globalOffsetMs || 0);
    refreshVideoLabel();
  }

  els.enabled.addEventListener("change", () => { settings.enabled = els.enabled.checked; saveSettings(); });
  els.mode.addEventListener("change", () => { settings.mode = parseInt(els.mode.value, 10); saveSettings(); });
  els.size.addEventListener("change", () => { settings.size = parseFloat(els.size.value); saveSettings(); });
  els.autoscroll.addEventListener("change", () => { settings.autoScroll = els.autoscroll.checked; saveSettings(); });
  els.source.addEventListener("change", () => { settings.source = els.source.value; saveSettings(); });
  els.offset.addEventListener("input", () => {
    settings.globalOffsetMs = clampOffset(parseInt(els.offset.value, 10) || 0);
    els.offsetVal.textContent = fmtMs(settings.globalOffsetMs);
    saveSettings();
  });
  els.resetOffset.addEventListener("click", () => {
    settings.globalOffsetMs = 0;
    els.offset.value = "0";
    els.offsetVal.textContent = fmtMs(0);
    saveSettings();
  });

  function adjustVideo(delta) {
    if (!videoId) return;
    videoOffsets[videoId] = clampOffset((videoOffsets[videoId] || 0) + delta);
    saveVideoOffsets();
    refreshVideoLabel();
  }
  els.videoMinus.addEventListener("click", () => adjustVideo(-500));
  els.videoPlus.addEventListener("click", () => adjustVideo(500));
  els.videoReset.addEventListener("click", () => {
    if (!videoId) return;
    delete videoOffsets[videoId];
    saveVideoOffsets();
    refreshVideoLabel();
  });

  init();
})();
