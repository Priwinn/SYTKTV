// SYTKTV Gemini download source: fetches the full audio of the current video
// from YouTube at selection time (Innertube player call + background stream
// download), sends it to gemini-transcribe-1 with word timestamps, builds
// synced lyric lines and caches results per video.
(function (global) {
  "use strict";
  const S = global.__sytktvLyricsParts || (global.__sytktvLyricsParts = {});
  const SOURCE = "gemini-download";
  const MODEL = "gemini-transcribe-1";
  const API_PREFIX =
    "https://generativelanguage.googleapis.com/v1beta/models/" + MODEL + ":generateContent?key=";
  const MAX_INLINE_B64 = 19000000;

  function notice(text) {
    return S.geminiStatusResult("Gemini download: " + text, SOURCE);
  }

  function youtubeOrigin() {
    try {
      const o = global.location && global.location.origin;
      if (o && /^https?:\/\//.test(o)) return o;
    } catch (e) { /* fallback */ }
    return "https://www.youtube.com";
  }

  const INNERTUBE_CLIENTS = [
    {
      name: "VISIONOS",
      number: 101,
      client: {
        clientName: "VISIONOS",
        clientVersion: "1.02",
        deviceMake: "Apple",
        deviceModel: "RealityDevice17,1",
        userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 15_7_3) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Safari/605.1.15",
        osName: "visionOS",
        osVersion: "26.5.23O471",
        hl: "en",
        gl: "US",
      },
    },
    {
      name: "IOS",
      number: 5,
      client: {
        clientName: "IOS",
        clientVersion: "20.10.4",
        deviceMake: "Apple",
        deviceModel: "iPhone16,2",
        osName: "iOS",
        hl: "en",
        gl: "US",
      },
    },
  ];

  async function fetchPlayerResponse(videoId, cfg, signal) {
    let lastErr = "no downloadable audio stream";
    const origin = youtubeOrigin();
    for (const spec of INNERTUBE_CLIENTS) {
      const client = Object.assign({}, spec.client);
      if (cfg.visitorData) client.visitorData = cfg.visitorData;
      const url = origin + "/youtubei/v1/player?prettyPrint=false" +
        (cfg.apiKey ? "&key=" + encodeURIComponent(cfg.apiKey) : "");
      try {
        const resp = await fetch(url, {
          method: "POST",
          credentials: "include",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            context: { client },
            videoId,
            contentCheckOk: true,
            racyCheckOk: true,
          }),
          signal,
        });
        if (!resp.ok) {
          lastErr = "player HTTP " + resp.status;
          continue;
        }
        const data = await resp.json();
        const ps = data.playabilityStatus || {};
        if (ps.status === "OK" && S.geminiHasAudioUrl(data)) return data;
        lastErr = ps.reason || ps.status || "no audio stream";
      } catch (e) {
        if (e && e.name === "AbortError") throw e;
        lastErr = S.cleanError(e);
      }
    }
    if (cfg.initialPlayerResponse && S.geminiHasAudioUrl(cfg.initialPlayerResponse)) {
      return cfg.initialPlayerResponse;
    }
    throw new Error(lastErr);
  }

  function downloadAudioViaBridge(url, contentLength, signal, onPort) {
    return new Promise((resolve, reject) => {
      const chromeApi = global.chrome;
      if (!chromeApi || !chromeApi.runtime || typeof chromeApi.runtime.connect !== "function") {
        reject(new Error("background downloader unavailable"));
        return;
      }
      let port;
      try {
        port = chromeApi.runtime.connect({ name: "sytktv-audio" });
      } catch (e) {
        reject(e);
        return;
      }
      if (typeof onPort === "function") {
        try { onPort(port); } catch (e) { /* ignore */ }
      }
      const parts = [];
      let settled = false;
      function finish(err, value) {
        if (settled) return;
        settled = true;
        try { port.disconnect(); } catch (e) { /* ignore */ }
        if (err) reject(err);
        else resolve(value);
      }
      function joinChunks(chunks) {
        // Decode each base64 chunk independently so padding in any chunk
        // cannot corrupt the combined base64 stream, then re-encode once.
        try {
          const arrays = [];
          let total = 0;
          for (const b64 of chunks) {
            const bin = atob(b64);
            const arr = new Uint8Array(bin.length);
            for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
            arrays.push(arr);
            total += arr.length;
          }
          let binary = "";
          const step = 0x8000;
          for (const arr of arrays) {
            for (let i = 0; i < arr.length; i += step) {
              binary += String.fromCharCode.apply(null, arr.subarray(i, i + step));
            }
          }
          return btoa(binary);
        } catch (e) {
          // Fallback for environments without atob/btoa.
          return chunks.join("");
        }
      }
      if (signal) {
        if (signal.aborted) { finish(new Error("aborted")); return; }
        signal.addEventListener("abort", () => finish(new Error("aborted")), { once: true });
      }
      port.onMessage.addListener((msg) => {
        if (!msg || settled) return;
        if (msg.type === "chunk" && msg.data) {
          parts.push(msg.data);
        } else if (msg.type === "done") {
          finish(null, joinChunks(parts));
        } else if (msg.type === "error") {
          finish(new Error(msg.error || "download failed"));
        }
      });
      port.onDisconnect.addListener(() => {
        if (settled) return;
        const le = chromeApi.runtime.lastError;
        finish(new Error((le && le.message) ? le.message : "download connection closed"));
      });
      try {
        port.postMessage({
          type: "download",
          url,
          contentLength: Number(contentLength) || 0,
        });
      } catch (e) {
        finish(e);
      }
    });
  }

  async function transcribeAudioBase64(base64, mimeType, key, signal, languageCodes) {
    const transcriptionCfg = { wordTimestamp: true, diarization: true };
    if (languageCodes && languageCodes.length) {
      transcriptionCfg.languageCodes = languageCodes.slice();
    }
    const body = JSON.stringify({
      contents: [{
        parts: [{ inlineData: { mimeType: mimeType || "audio/mp4", data: base64 } }],
      }],
      generationConfig: {
        audioTranscriptionConfig: transcriptionCfg,
      },
    });
    let resp;
    try {
      resp = await fetch(API_PREFIX + encodeURIComponent(key), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body,
        signal,
      });
    } catch (e) {
      if (e && e.name === "AbortError") throw e;
      throw new Error("network error");
    }
    if (!resp.ok) {
      let detail = "";
      try {
        const raw = await resp.text();
        try {
          const parsed = JSON.parse(raw);
          detail = (parsed && parsed.error && parsed.error.message) || raw;
        } catch (e) {
          detail = raw;
        }
      } catch (e) { /* ignore */ }
      throw new Error("HTTP " + resp.status + (detail ? ": " + String(detail).slice(0, 160) : ""));
    }
    const data = await resp.json();
    const words = S.geminiParseWords(data);
    if (words.length) {
      return {
        synced: true,
        lines: S.geminiWordsToLines(words, 0),
        source: SOURCE,
        words: true,
        diarized: true,
        rawWords: words,
      };
    }
    const plain = S.geminiExtractPlainText(data);
    if (!plain) throw new Error("no transcription returned");
    const plainLines = plain.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
    if (!plainLines.length) throw new Error("empty transcription");
    return {
      synced: false,
      lines: plainLines.map((l) => [null, l]),
      source: SOURCE,
      words: false,
    };
  }

  async function fetchGeminiDownload(meta, opts) {
    opts = opts || {};
    const videoId = (meta && meta.videoId) || "";
    const correct = opts.geminiCorrect !== false;
    // Cache corrected and uncorrected variants separately so toggling the
    // LLM correction setting doesn't reuse the other variant's lyrics.
    const cacheKey = videoId ? videoId + (correct ? "|corrected" : "|raw") : "";
    if (videoId) {
      const cached = await S.geminiCacheGet(cacheKey);
      if (cached && Array.isArray(cached.lines) && cached.lines.length) {
        return {
          synced: cached.synced !== false,
          lines: cached.lines,
          source: SOURCE,
          cached: true,
          corrected: !!cached.corrected,
        };
      }
    }
    if (opts.geminiServices === false) {
      return notice("Gemini services are off \u2014 enable Gemini services in the popup");
    }
    const key = S.geminiKey(opts);
    if (!key) return notice("set Google API key in the extension popup");
    if (!videoId) return notice("video id not found");

    let stopped = false;
    let abortCtrl = null;
    let activePort = null;

    function publish(text) {
      if (!controller.isActive() || stopped) return;
      if (typeof opts.onUpdate === "function") {
        try { opts.onUpdate(notice(text)); } catch (e) { /* ignore */ }
      }
    }

    function stopLocal() {
      if (stopped) return;
      stopped = true;
      const p = activePort;
      activePort = null;
      try { if (abortCtrl) abortCtrl.abort(); } catch (e) { /* ignore */ }
      try { if (p) p.disconnect(); } catch (e) { /* ignore */ }
    }

    function fail(text) {
      if (stopped) return;
      const wasActive = controller.isActive();
      stopLocal();
      if (wasActive && typeof opts.onUpdate === "function") {
        try { opts.onUpdate(notice(text)); } catch (e) { /* ignore */ }
      }
      controller.finish();
    }

    const controller = S.beginGeminiSession(stopLocal);

    async function run() {
      try {
        abortCtrl = typeof AbortController !== "undefined" ? new AbortController() : null;
        const signal = abortCtrl ? abortCtrl.signal : undefined;
        const origin = youtubeOrigin();
        let cfg = { visitorData: "", apiKey: "", initialPlayerResponse: null };
        try {
          const watchResp = await fetch(
            origin + "/watch?v=" + encodeURIComponent(videoId),
            { credentials: "include", signal }
          );
          if (watchResp.ok) {
            const html = await watchResp.text();
            cfg = S.geminiParseWatchConfig(html);
          }
        } catch (e) {
          if (e && e.name === "AbortError") throw e;
          /* continue with player call + empty config */
        }
        if (!controller.isActive() || stopped) return;
        publish("fetching audio info…");
        const player = await fetchPlayerResponse(videoId, cfg, signal);
        if (!controller.isActive() || stopped) return;
        const fmt = S.geminiPickAudioFormat(player);
        if (!fmt) throw new Error("no MP4/AAC audio stream available");
        const dur = Number((player.videoDetails && player.videoDetails.lengthSeconds) || 0);
        publish("downloading audio" + (dur > 0 ? " (" + S.geminiFmtTime(dur) + ")" : "") + "…");
        if (!global.chrome || !global.chrome.runtime || typeof global.chrome.runtime.connect !== "function") {
          throw new Error("background downloader unavailable");
        }
        const b64 = await downloadAudioViaBridge(
          fmt.url, fmt.contentLength, signal, (port) => { activePort = port; }
        );
        activePort = null;
        if (!controller.isActive() || stopped) return;
        if (!b64) throw new Error("empty audio download");
        if (b64.length > MAX_INLINE_B64) throw new Error("audio too large for inline transcription");
        publish("transcribing with Gemini…");
        const langHints = typeof S.geminiLanguageHints === "function" ? S.geminiLanguageHints(meta) : null;
        const transcribed = await transcribeAudioBase64(b64, fmt.mimeType, key, signal, langHints);
        if (!controller.isActive() || stopped) return;
        const rawWords = Array.isArray(transcribed.rawWords) ? transcribed.rawWords : null;
        delete transcribed.rawWords;
        let finalResult = transcribed;
        if (rawWords && rawWords.length && correct &&
            typeof S.correctGeminiWords === "function") {
          publish("correcting lyrics…");
          try {
            const corrected = await S.correctGeminiWords(meta, rawWords, {
              apiKey: key,
              signal: signal,
              duration: (meta && meta.duration) || dur || null,
              audioBase64: b64,
              audioMimeType: fmt.mimeType,
            });
            if (!controller.isActive() || stopped) return;
            if (corrected && Array.isArray(corrected.lines) && corrected.lines.length) {
              finalResult = {
                synced: true,
                lines: corrected.lines,
                source: SOURCE,
                words: true,
                diarized: true,
                corrected: true,
              };
            }
          } catch (e) {
            if (e && e.name === "AbortError") throw e;
            console.warn("[sytktv-gemini] LLM correction failed, using raw transcript:", S.cleanError(e));
          }
        }
        if (!controller.isActive() || stopped) return;
        if (videoId) await S.geminiCachePut(cacheKey, finalResult, SOURCE);
        if (!controller.isActive() || stopped) return;
        if (typeof opts.onUpdate === "function") {
          try { opts.onUpdate(finalResult); } catch (e) { /* ignore */ }
        }
        controller.finish();
      } catch (e) {
        if (!controller.isActive() || stopped) return;
        if (e && e.name === "AbortError") return;
        fail("failed: " + S.cleanError(e));
      }
    }

    run();
    return notice("fetching audio info…");
  }

  Object.assign(S, {
    fetchGeminiDownload,
    geminiDownloadWordsToLines: (words, off) => S.geminiWordsToLines(words, off),
    geminiDownloadParseWords: (data) => S.geminiParseWords(data),
    geminiDownloadParseOffset: (v) => S.geminiParseOffset(v),
    geminiDownloadParseWatchConfig: (html) => S.geminiParseWatchConfig(html),
    geminiDownloadPickAudioFormat: (data) => S.geminiPickAudioFormat(data),
    geminiDownloadClearMemoryCache: () => S.geminiClearMemoryCache(),
    geminiTranscribeAudioBase64: transcribeAudioBase64,
  });

  if (global.SYTKTVLyrics && typeof global.SYTKTVLyrics === "object") {
    global.SYTKTVLyrics.fetchGeminiDownload = fetchGeminiDownload;
  }
})(globalThis);
