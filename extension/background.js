// SYTKTV Lyrics background service worker: downloads YouTube audio streams
// on behalf of the content script (extension host permissions bypass CORS),
// and links the SYTKTV app to its song tab (background_link.js).
if (typeof importScripts === "function") importScripts("background_link.js");

(function () {
  "use strict";
  // Multiple of 3 so each chunk's base64 has no '=' padding (the content
  // script concatenates chunk base64 strings / decodes chunks independently).
  const CHUNK_BYTES = 999999;

  function bytesToBase64(bytes) {
    let binary = "";
    const step = 0x8000;
    for (let i = 0; i < bytes.length; i += step) {
      const sub = bytes.subarray(i, i + step);
      binary += String.fromCharCode.apply(null, sub);
    }
    return btoa(binary);
  }

  async function streamDownload(msg, port) {
    const url = String(msg.url || "");
    if (!url) throw new Error("missing audio URL");
    let start = 0;
    let total = Number(msg.contentLength) || 0;
    let disconnected = false;
    try {
      port.onDisconnect.addListener(() => { disconnected = true; });
    } catch (e) { /* ignore */ }

    while (!disconnected) {
      const end = total > 0 ? Math.min(total - 1, start + CHUNK_BYTES - 1) : start + CHUNK_BYTES - 1;
      const want = end - start + 1;
      const resp = await fetch(url, {
        method: "GET",
        headers: { Range: "bytes=" + start + "-" + end },
      });
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      const buf = new Uint8Array(await resp.arrayBuffer());
      if (!buf.length) break;
      if (resp.status === 200) {
        // Server ignored Range and returned the whole file.
        port.postMessage({ type: "chunk", data: bytesToBase64(buf) });
        break;
      }
      if (!total) {
        const cr = resp.headers.get("Content-Range") || "";
        const m = cr.match(/\/(\d+)\s*$/);
        if (m) total = parseInt(m[1], 10);
      }
      port.postMessage({ type: "chunk", data: bytesToBase64(buf) });
      start += buf.length;
      if (total > 0 && start >= total) break;
      if (total <= 0 && buf.length < want) break;
    }
    if (!disconnected) port.postMessage({ type: "done" });
  }

  if (typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.onConnect) {
    chrome.runtime.onConnect.addListener((port) => {
      if (!port || port.name !== "sytktv-audio") return;
      port.onMessage.addListener((msg) => {
        if (!msg || msg.type !== "download") return;
        streamDownload(msg, port).catch((err) => {
          try {
            port.postMessage({
              type: "error",
              error: String((err && err.message) || err || "download failed").slice(0, 220),
            });
          } catch (e) { /* port closed */ }
        });
      });
    });
  }
})();
