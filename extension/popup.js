// SYTKTV Lyrics popup: settings are stored in chrome.storage.local and
// applied live by the content script via storage.onChanged.
(function () {
  "use strict";
  const DEFAULTS = { enabled: false, mode: 1, size: 1.0, autoScroll: true, globalOffsetMs: 0, source: "auto", highlight: true, parseEndpoint: "", geminiApiKey: "", geminiCorrect: true, geminiServices: false };
  let settings = { ...DEFAULTS };
  let videoOffsets = {};
  let videoId = null;

  const $ = (id) => document.getElementById(id);
  const els = {
    enabled: $("enabled"),
    geminiServices: $("geminiServices"),
    mode: $("mode"),
    size: $("size"),
    autoscroll: $("autoscroll"),
    highlight: $("highlight"),
    source: $("source"),
    parseEndpoint: $("parseEndpoint"),
    geminiKey: $("geminiKey"),
    geminiCorrect: $("geminiCorrect"),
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
    // No limits: offsets can grow/shrink without bound via hold-repeat.
    return Math.round(ms);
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

  function normalizeSource(v) {
    if (v === "gemini-full") return "gemini-download";
    if (v === "gemini-live") return "auto";
    return v;
  }

  async function init() {
    const res = await chrome.storage.local.get(["sytktvSettings", "sytktvVideoOffsets"]);
    if (res.sytktvSettings) {
      const stored = res.sytktvSettings;
      const legacy = !Object.prototype.hasOwnProperty.call(stored, "geminiServices");
      settings = { ...DEFAULTS, ...stored };
      if (legacy) {
        // One-time migration to the disabled-by-default start state.
        settings.enabled = false;
        settings.geminiServices = false;
        chrome.storage.local.set({ sytktvSettings: settings });
      }
    }
    settings.source = normalizeSource(settings.source || "auto");
    if (res.sytktvVideoOffsets) videoOffsets = res.sytktvVideoOffsets;

    try {
      const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
      if (tabs && tabs[0] && tabs[0].url) videoId = parseVideoId(tabs[0].url);
    } catch (e) { /* activeTab not granted yet */ }

    els.enabled.checked = !!settings.enabled;
    els.geminiServices.checked = settings.geminiServices === true;
    els.mode.value = String(settings.mode || 1);
    els.size.value = String(settings.size || 1.0);
    els.autoscroll.checked = settings.autoScroll !== false;
    els.highlight.checked = settings.highlight !== false;
    els.source.value = settings.source || "auto";
    els.parseEndpoint.value = settings.parseEndpoint || "";
    els.geminiKey.value = settings.geminiApiKey || "";
    els.geminiCorrect.checked = settings.geminiCorrect !== false;
    els.offset.value = String(settings.globalOffsetMs || 0);
    els.offsetVal.textContent = fmtMs(settings.globalOffsetMs || 0);
    refreshVideoLabel();
  }

  els.enabled.addEventListener("change", () => { settings.enabled = els.enabled.checked; saveSettings(); });
  els.geminiServices.addEventListener("change", () => {
    settings.geminiServices = els.geminiServices.checked;
    // Starting services also lights up the overlay if it was still off.
    if (settings.geminiServices && !settings.enabled) {
      settings.enabled = true;
      els.enabled.checked = true;
    }
    saveSettings();
  });
  els.mode.addEventListener("change", () => { settings.mode = parseInt(els.mode.value, 10); saveSettings(); });
  els.size.addEventListener("change", () => { settings.size = parseFloat(els.size.value); saveSettings(); });
  els.autoscroll.addEventListener("change", () => { settings.autoScroll = els.autoscroll.checked; saveSettings(); });
  els.highlight.addEventListener("change", () => { settings.highlight = els.highlight.checked; saveSettings(); });
  els.source.addEventListener("change", () => { settings.source = els.source.value; saveSettings(); });
  els.parseEndpoint.addEventListener("change", () => { settings.parseEndpoint = els.parseEndpoint.value.trim(); saveSettings(); });
  els.geminiKey.addEventListener("change", () => { settings.geminiApiKey = els.geminiKey.value.trim(); saveSettings(); });
  els.geminiCorrect.addEventListener("change", () => { settings.geminiCorrect = els.geminiCorrect.checked; saveSettings(); });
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
  // Hold-to-repeat for the per-video offset buttons (click still works
  // for keyboard activation via detail===0).
  function bindHold(btn, fn) {
    let timer = null;
    let lastPointerAt = 0;
    btn.addEventListener("pointerdown", () => {
      lastPointerAt = Date.now();
      fn();
      clearInterval(timer);
      timer = setInterval(fn, 150);
    });
    const stop = () => { clearInterval(timer); timer = null; lastPointerAt = Date.now(); };
    btn.addEventListener("pointerup", stop);
    btn.addEventListener("pointercancel", stop);
    btn.addEventListener("pointerleave", stop);
    btn.addEventListener("click", (e) => { if (e.detail === 0) fn(); else if (Date.now() - lastPointerAt >= 600) fn(); });
  }
  bindHold(els.videoMinus, () => adjustVideo(-500));
  bindHold(els.videoPlus, () => adjustVideo(500));
  els.videoReset.addEventListener("click", () => {
    if (!videoId) return;
    delete videoOffsets[videoId];
    saveVideoOffsets();
    refreshVideoLabel();
  });

  init();
})();
