// SYTKTV Gemini download helpers: transcription word/line parsing, WAV/line
// formatting helpers, IndexedDB cache, and YouTube watch/player parsing.
(function (global) {
  "use strict";
  const S = global.__sytktvLyricsParts || (global.__sytktvLyricsParts = {});
  const CACHE_DB = "sytktv-gemini-cache";
  const CACHE_STORE = "download";
  // Bump when line-joining/parsing/diarization changes so stale cached lines
  // are ignored.
  const CACHE_VERSION = 4;

  function fmtTime(sec) {
    const s = Math.max(0, Math.floor(Number(sec) || 0));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return m + ":" + (r < 10 ? "0" : "") + r;
  }

  function parseOffset(v) {
    if (v === undefined || v === null) return null;
    if (typeof v === "number") return Number.isFinite(v) ? v : null;
    const text = String(v).trim();
    if (!text) return null;
    if (text.endsWith("s")) {
      const n = parseFloat(text.slice(0, -1));
      if (Number.isFinite(n)) return n;
    }
    const n = parseFloat(text);
    if (Number.isFinite(n) && /^[0-9.]+$/.test(text)) return n;
    const m = text.match(/^(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m)?(\d+(?:\.\d+)?)s?$/);
    if (m) {
      return (parseFloat(m[1] || 0) * 3600) + (parseFloat(m[2] || 0) * 60) + parseFloat(m[3] || 0);
    }
    return null;
  }

  function parseWords(data) {
    const words = [];
    const cand = (data.candidates || [])[0] || {};
    const parts = ((cand.content || {}).parts) || [];
    for (const part of parts) {
      const at = part.audioTranscription || {};
      const partSpeaker = String(
        at.speakerLabel || at.speaker_label || part.speakerLabel || part.speaker_label || ""
      ).trim();
      for (const item of at.words || []) {
        const text = String(item.word || item.text || "").trim();
        if (!text) continue;
        const start = parseOffset(item.startOffset !== undefined ? item.startOffset : item.start_offset);
        const end = parseOffset(item.endOffset !== undefined ? item.endOffset : item.end_offset);
        if (start === null || end === null) continue;
        const word = { text, start, end: end < start ? start : end };
        const speaker = String(
          item.speakerLabel || item.speaker_label || partSpeaker || ""
        ).trim();
        if (speaker) word.speaker = speaker;
        words.push(word);
      }
    }
    words.sort((a, b) => (a.start - b.start) || (a.end - b.end));
    return words;
  }

  function extractPlainText(data) {
    const cand = (data.candidates || [])[0] || {};
    const parts = ((cand.content || {}).parts) || [];
    const chunks = [];
    for (const part of parts) {
      const at = part.audioTranscription || {};
      const t = part.text || at.text || "";
      if (t) chunks.push(String(t));
    }
    return chunks.join("\n").trim();
  }

  // No-space scripts only (han + kana), matching the Python backend.
  // Hangul/Korean uses spaces between words and must never be de-spaced.
  function isNospaceChar(ch) {
    return /[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]/.test(ch);
  }

  function hasHangul(text) {
    return /[\uac00-\ud7af]/.test(text || "");
  }

  function joinWord(cur, word, lineHasHangul) {
    if (!cur) return word;
    const last = cur.slice(-1);
    const first = word.charAt(0);
    if (/^[,.;:!?%)}\]\u3002\uff0c\u3001\uff01\uff1f\uff1b\uff1a\u300d\u300f\u3011\uff09]/.test(word)) return cur + word;
    if (!lineHasHangul && !hasHangul(word) && isNospaceChar(last) && isNospaceChar(first)) {
      return cur + word;
    }
    return cur + " " + word;
  }

  function joinLineWords(lineWords) {
    const lineHasHangul = lineWords.some((w) => hasHangul(w.text));
    let out = "";
    for (const w of lineWords) out = joinWord(out, w.text, lineHasHangul);
    return out;
  }

  function wordsToLines(words, offsetSec) {
    const off = Number(offsetSec) || 0;
    const lines = [];
    let lineWords = [];
    let lineStart = 0;
    let lineEnd = 0;
    let lineChars = 0;
    let prevAudioEnd = null;

    function flush() {
      if (!lineWords.length) return;
      const clean = joinLineWords(lineWords).trim();
      if (clean) {
        const entry = [lineStart, clean, lineEnd, lineWords];
        const speaker = S.uniformSpeaker ? S.uniformSpeaker(lineWords) : "";
        if (speaker) entry[4] = { speaker: speaker };
        lines.push(entry);
      }
      lineWords = [];
      lineChars = 0;
      lineStart = 0;
      lineEnd = 0;
    }

    for (const w of words) {
      const wStart = w.start + off;
      const wEnd = w.end + off;
      const gap = prevAudioEnd === null ? 0 : w.start - prevAudioEnd;
      const wSpeaker = String(w.speaker || "").trim();
      if (lineWords.length) {
        const prevSpeaker = String(lineWords[lineWords.length - 1].speaker || "");
        if (gap >= 0.65 || (wEnd - lineStart) >= 8.0 || lineChars >= 52 ||
            lineWords.length >= 14 || wSpeaker !== prevSpeaker) {
          flush();
        }
      }
      if (!lineWords.length) lineStart = wStart;
      const word = { t: wStart, end: wEnd, text: w.text };
      if (wSpeaker) word.speaker = wSpeaker;
      lineWords.push(word);
      lineChars += w.text.length + 1;
      lineEnd = wEnd;
      prevAudioEnd = w.end;
      if (/[.!?\u3002\uff01\uff1f]$/.test(w.text) && joinLineWords(lineWords).length >= 18) flush();
    }
    flush();
    return lines;
  }

  // ---- IndexedDB cache per video id ----
  const memCache = new Map();
  let dbPromise = null;

  function openDb() {
    if (typeof global.indexedDB === "undefined") return Promise.resolve(null);
    if (dbPromise) return dbPromise;
    dbPromise = new Promise((resolve) => {
      try {
        const req = global.indexedDB.open(CACHE_DB, 1);
        req.onupgradeneeded = function () {
          const db = req.result;
          if (!db.objectStoreNames.contains(CACHE_STORE)) {
            db.createObjectStore(CACHE_STORE, { keyPath: "videoId" });
          }
        };
        req.onsuccess = function () { resolve(req.result); };
        req.onerror = function () { resolve(null); };
      } catch (e) { resolve(null); }
    });
    return dbPromise;
  }

  function cacheMatches(val, expectedCorrected) {
    if (!val || val.version !== CACHE_VERSION) return false;
    if (expectedCorrected === undefined) return true;
    return !!val.corrected === !!expectedCorrected;
  }

  async function cacheGet(videoId, expectedCorrected) {
    if (!videoId) return null;
    if (memCache.has(videoId)) {
      const mem = memCache.get(videoId);
      if (cacheMatches(mem, expectedCorrected)) return mem;
      memCache.delete(videoId);
    }
    try {
      const db = await openDb();
      if (!db) return null;
      const val = await new Promise((resolve) => {
        const tx = db.transaction(CACHE_STORE, "readonly");
        const req = tx.objectStore(CACHE_STORE).get(videoId);
        req.onsuccess = function () { resolve(req.result || null); };
        req.onerror = function () { resolve(null); };
      });
      if (cacheMatches(val, expectedCorrected)) {
        memCache.set(videoId, val);
        return val;
      }
      return null;
    } catch (e) { return null; }
  }

  async function cachePut(videoId, result, source) {
    if (!videoId || !result) return;
    const stored = {
      videoId,
      synced: result.synced,
      lines: result.lines,
      source: source || result.source || "gemini-download",
      corrected: !!result.corrected,
      version: CACHE_VERSION,
      savedAt: Date.now(),
    };
    memCache.set(videoId, stored);
    try {
      const db = await openDb();
      if (!db) return;
      await new Promise((resolve) => {
        const tx = db.transaction(CACHE_STORE, "readwrite");
        tx.objectStore(CACHE_STORE).put(stored);
        tx.oncomplete = function () { resolve(); };
        tx.onerror = function () { resolve(); };
      });
    } catch (e) { /* cache is best effort */ }
  }

  // ---- YouTube metadata / Innertube player ----
  function extractBalancedJson(html, openIdx) {
    if (openIdx < 0) return null;
    let depth = 0;
    let inStr = false;
    let esc = false;
    for (let j = openIdx; j < html.length; j++) {
      const c = html[j];
      if (inStr) {
        if (esc) esc = false;
        else if (c === "\\") esc = true;
        else if (c === '"') inStr = false;
        continue;
      }
      if (c === '"') inStr = true;
      else if (c === "{") depth++;
      else if (c === "}") {
        depth--;
        if (!depth) {
          try { return JSON.parse(html.slice(openIdx, j + 1)); } catch (e) { return null; }
        }
      }
    }
    return null;
  }

  function parseWatchConfig(html) {
    const text = String(html || "");
    const vm = text.match(/"VISITOR_DATA":"([^"]+)"/);
    const km = text.match(/"INNERTUBE_API_KEY":"([^"]+)"/);
    let initial = null;
    const marker = text.match(/ytInitialPlayerResponse\s*=\s*\{/);
    if (marker) {
      const brace = text.indexOf("{", marker.index);
      initial = extractBalancedJson(text, brace);
    }
    return {
      visitorData: vm ? vm[1] : "",
      apiKey: km ? km[1] : "",
      initialPlayerResponse: initial,
    };
  }

  function hasAudioUrl(data) {
    const sd = (data && data.streamingData) || {};
    const formats = (sd.adaptiveFormats || []).concat(sd.formats || []);
    return formats.some((f) => f && f.url && /^audio\//.test(String(f.mimeType || "")));
  }

  function pickAudioFormat(data) {
    const sd = (data && data.streamingData) || {};
    const formats = (sd.adaptiveFormats || []).concat(sd.formats || []);
    const audio = formats.filter((f) => f && f.url && /^audio\//.test(String(f.mimeType || "")));
    const m4a = audio.filter((f) => /^audio\/(mp4|m4a)/i.test(String(f.mimeType || "")));
    const pool = m4a.length ? m4a : audio;
    if (!pool.length) return null;
    pool.sort((a, b) => (Number(b.bitrate || b.averageBitrate || 0) - Number(a.bitrate || a.averageBitrate || 0)));
    const f = pool[0];
    const mime = String(f.mimeType || "audio/mp4").split(";")[0].trim();
    if (!/^audio\/(mp4|m4a)$/i.test(mime)) return null;
    return {
      url: f.url,
      mimeType: mime,
      contentLength: Number(f.contentLength) || 0,
      bitrate: Number(f.bitrate || f.averageBitrate || 0),
      itag: f.itag || null,
    };
  }

  Object.assign(S, {
    geminiFmtTime: fmtTime,
    geminiParseOffset: parseOffset,
    geminiParseWords: parseWords,
    geminiExtractPlainText: extractPlainText,
    geminiWordsToLines: wordsToLines,
    geminiCacheGet: cacheGet,
    geminiCachePut: cachePut,
    geminiParseWatchConfig: parseWatchConfig,
    geminiHasAudioUrl: hasAudioUrl,
    geminiPickAudioFormat: pickAudioFormat,
    geminiClearMemoryCache: () => memCache.clear(),
  });
})(globalThis);
