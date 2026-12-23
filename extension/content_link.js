// SYTKTV app link (content script): reports the video's transport state and
// carries out the app's commands relayed by the service worker. Independent
// of the lyrics code, and active with lyrics switched off.
(function () {
  "use strict";
  if (window.__sytktvLinkLoaded) return;
  window.__sytktvLinkLoaded = true;

  const FILL_CLASS = "sytktv-fill";
  const START_MS = 6000;
  // When this document was loaded. Not performance.timeOrigin, which lags the
  // wall clock by however long the computer has slept since Chrome started.
  const LOADED_AT = Date.now() - performance.now();
  let port = null;
  let helloId = null; // video id last announced on this port
  let fillWanted = false;

  function videoId() {
    if (location.pathname !== "/watch") return "";
    return new URLSearchParams(location.search).get("v") || "";
  }

  function videoEl() {
    return document.querySelector("video.html5-main-video") || document.querySelector("video");
  }

  function adShowing() {
    return !!document.querySelector("#movie_player.ad-showing");
  }

  function errorShowing() {
    if (document.querySelector("#movie_player.ytp-error, ytd-watch-flexy[player-unavailable]")) return true;
    const el = document.querySelector("ytd-player-error-message-renderer, yt-playability-error-supported-renderers");
    return !!(el && el.offsetParent);
  }

  // --- service worker port ---------------------------------------------------
  function connect() {
    if (port || !globalThis.chrome || !chrome.runtime || !chrome.runtime.id) return;
    try {
      port = chrome.runtime.connect({ name: "sytktv-tab" });
    } catch (e) {
      port = null; // the extension was reloaded
      return;
    }
    helloId = null;
    port.onMessage.addListener(onMessage);
    port.onDisconnect.addListener(() => {
      port = null;
      if (!chrome.runtime.id) { // extension reloaded or removed
        fillWanted = false;
        applyFill();
      }
      setTimeout(() => { connect(); tick(); }, 1000);
    });
  }

  function send(message) {
    if (!port) return false;
    try {
      port.postMessage(message);
      return true;
    } catch (e) {
      return false;
    }
  }

  async function onMessage(msg) {
    if (!msg) return;
    if (msg.type === "present") {
      fillWanted = !!msg.on;
      applyFill();
    } else if (msg.type === "control") {
      const reply = msg.action === "start" ? await start() : await setPaused(msg.action);
      send({ type: "reply", id: msg.id, ...reply });
    }
  }

  // --- commands ----------------------------------------------------------------
  // Make sure the song plays; browsers may refuse autoplay without a gesture.
  async function start() {
    const deadline = Date.now() + START_MS;
    for (;;) {
      if (errorShowing()) return { ok: true, failed: true };
      const video = videoEl();
      if (video && adShowing()) return { ok: true };
      if (video && video.readyState >= 2) {
        if (!video.paused) return { ok: true };
        try {
          await video.play();
          return { ok: true };
        } catch (e) {
          if (e && e.name === "NotAllowedError") return { ok: true, blocked: true };
        }
      }
      if (Date.now() >= deadline) return { ok: true };
      await new Promise((r) => setTimeout(r, 200));
    }
  }

  async function setPaused(action) {
    const video = videoEl();
    if (!video) return { ok: false };
    const pause = action === "pause" || (action === "toggle" && !video.paused);
    try {
      if (pause) video.pause();
      else await video.play();
    } catch (e) {
      return { ok: false };
    }
    return { ok: true, paused: !!video.paused };
  }

  // --- fill the window with the video ------------------------------------------
  const FILL_CSS = [
    "html.sytktv-fill,html.sytktv-fill body{overflow:hidden!important}",
    "html.sytktv-fill body{visibility:hidden!important;background:#000!important}",
    // Ancestors with these would trap the fixed player inside their box.
    "html.sytktv-fill *:has(#movie_player){transform:none!important;filter:none!important;contain:none!important;will-change:auto!important;z-index:auto!important}",
    "html.sytktv-fill #movie_player{visibility:visible!important;position:fixed!important;left:0!important;top:0!important;width:100vw!important;height:100vh!important;max-width:none!important;max-height:none!important;z-index:2147483647!important;background:#000!important}",
    "html.sytktv-fill #movie_player .html5-video-container{width:100%!important;height:100%!important}",
    "html.sytktv-fill #movie_player video.html5-main-video{width:100%!important;height:100%!important;left:0!important;top:0!important;object-fit:contain!important}",
  ].join("\n");

  function applyFill() {
    const root = document.documentElement;
    const on = fillWanted && !!videoId();
    if (on === root.classList.contains(FILL_CLASS)) return;
    if (on && !document.getElementById("sytktv-fill-style")) {
      const style = document.createElement("style");
      style.id = "sytktv-fill-style";
      style.textContent = FILL_CSS;
      root.appendChild(style);
    }
    root.classList.toggle(FILL_CLASS, on);
    if (on) window.scrollTo(0, 0);
    // YouTube sizes its video and controls from script.
    const resize = () => window.dispatchEvent(new Event("resize"));
    resize();
    setTimeout(resize, 500);
  }

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || document.fullscreenElement) return;
    if (!document.documentElement.classList.contains(FILL_CLASS)) return;
    fillWanted = false;
    applyFill();
    send({ type: "escape" });
  }, true);

  // --- reports -------------------------------------------------------------------
  const last = { videoId: null, pos: 0, at: 0, paused: null, endedSent: false, errors: 0, failedSent: false };

  function report(body) {
    if (send({ type: "position", report: body })) return;
    fetch("http://127.0.0.1:8765/sytktv/position", {
      method: "POST",
      headers: { "Content-Type": "text/plain" },
      body: JSON.stringify(body),
    }).catch(() => {});
  }

  function checkTransport(id) {
    const video = videoEl();
    if (!video) return;
    if (adShowing()) {
      last.paused = null; // the ad's clock says nothing about the song
      return;
    }
    const now = performance.now();
    const pos = video.currentTime || 0;
    const paused = !!video.paused;
    const ended = !!video.ended;
    let changed = false;
    if (id !== last.videoId) {
      last.videoId = id;
      // The element may still hold the previous video's ended state.
      last.endedSent = ended;
      last.errors = 0;
      last.failedSent = false;
      changed = !ended;
    } else {
      if (!ended) last.endedSent = false; // replay or seek back
      if (last.paused !== null) {
        const expected = last.pos + (last.paused ? 0 : (now - last.at) / 1000);
        if (!paused && Math.abs(pos - expected) > 1.0) changed = true; // seek
      }
      if (paused !== last.paused) changed = true;
      if (ended) changed = !last.endedSent;
    }
    last.pos = pos;
    last.at = now;
    last.paused = paused;
    if (ended) last.endedSent = true;
    if (changed) report({ videoId: id, currentTime: pos, duration: video.duration || null, paused, ended });
  }

  function checkError(id) {
    last.errors = errorShowing() ? last.errors + 1 : 0;
    // Twice in a row: YouTube flashes the error screen while navigating.
    if (last.errors < 2 || last.failedSent) return;
    last.failedSent = true;
    report({ videoId: id, currentTime: 0, duration: null, paused: true, ended: false, failed: true });
  }

  function announce() {
    const id = videoId();
    if (!port || id === helloId) return;
    if (send({ type: "hello", videoId: id, loadedAt: LOADED_AT })) helloId = id;
  }

  function tick() {
    announce();
    applyFill();
    const id = videoId();
    if (id) checkTransport(id);
  }

  // Media events are not slowed down in hidden tabs the way timers are.
  for (const type of ["play", "pause", "seeked", "ended"]) {
    document.addEventListener(type, (e) => {
      const id = videoId();
      if (id && e.target === videoEl()) checkTransport(id);
    }, true);
  }
  document.addEventListener("yt-navigate-finish", tick);
  window.addEventListener("pageshow", () => { connect(); tick(); });
  setInterval(tick, 250);
  setInterval(() => { const id = videoId(); if (id) checkError(id); }, 1000);
  connect();
  tick();
})();
