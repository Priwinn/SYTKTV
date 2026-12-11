// SYTKTV Lyrics content script: synced lyric overlay inside the YouTube
// player (so it survives fullscreen), clocked by the <video> element.
(function () {
  "use strict";
  if (window.__sytktvLyricsLoaded) return;
  window.__sytktvLyricsLoaded = true;

  const STYLE_ID = "sytktv-lyrics-style";
  const state = { videoId: null, lyrics: null, loading: false, lastText: null };

  function ensureStyle() {
    if (document.getElementById(STYLE_ID)) return;
    const style = document.createElement("style");
    style.id = STYLE_ID;
    style.textContent = [
      "#sytktv-lyrics-overlay{position:absolute;left:50%;transform:translateX(-50%);bottom:11%;width:min(88%,920px);text-align:center;pointer-events:none;z-index:70;font-family:Roboto,Arial,sans-serif}",
      ".sytktv-lyric-current{color:#fff;font-size:28px;font-weight:600;line-height:1.35;text-shadow:0 2px 6px rgba(0,0,0,.95),0 0 14px rgba(0,0,0,.8);white-space:pre-line}",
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
      box.innerHTML = '<div class="sytktv-lyric-current"></div>';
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

  function currentLines() {
    const box = ensureOverlay();
    const curEl = box.querySelector(".sytktv-lyric-current");
    const lyrics = state.lyrics;
    if (!lyrics || !lyrics.lines || !lyrics.lines.length) return;
    const video = getVideoEl();
    const pos = video ? video.currentTime : 0;
    const duration = video && Number.isFinite(video.duration) ? video.duration : null;
    const cur = globalThis.SYTKTVLyrics._internals.pickLine(lyrics, pos, duration);
    if (cur !== state.lastText) {
      state.lastText = cur;
      curEl.textContent = cur;
    }
  }

  async function loadForCurrentVideo(force) {
    const id = getVideoId();
    if (!id) return;
    if (id === state.videoId && !force) return;
    if (state.loading && state.videoId === id) return;
    state.videoId = id;
    state.lyrics = null;
    state.lastText = null;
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
    currentLines();
  }

  document.addEventListener("yt-navigate-finish", () => loadForCurrentVideo(true));
  setInterval(tick, 100);
  loadForCurrentVideo(true);
})();
