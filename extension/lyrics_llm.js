// SYTKTV Lyrics optional LLM title parser: Gemini direct API + custom proxy
// transports, with per-video parse caching and silent failure fallback.
(function (global) {
  "use strict";
  const S = global.__sytktvLyricsParts || (global.__sytktvLyricsParts = {});

  // Optional AI title parse (Google AI Studio/Gemini). Two transports:
  // direct (user's API key stored in extension settings -> Google API,
  // works without the SYTKTV app running) or via a custom proxy endpoint
  // (fallback when no direct key is set).
  // Returns {artist, title} or null; any failure silently falls back to
  // the heuristic candidates. The result is used as an extra candidate
  // pair, never trusted blindly — downstream validation applies.
  const LLM_PARSE_PROMPT = [
    "You extract the song artist and title from a YouTube music video.",
    "Reply with ONLY a JSON object, no other text:",
    '{"artist": "...", "title": "...", "language": "..."}',
    "Rules:",
    "- artist: the performing artist/band (not the record label/channel if that differs)",
    "- title: the song title only, without 'Official Video', 'MV', brackets, feat. credits, or album info",
    "- preserve the original language/script of the title",
    "- if both the original script and a romanization/transliteration of the artist or song title are present (e.g. hangul plus latin, kana/kanji plus romaji), keep ONLY the original script version and drop the romanized one",
    "- language: ISO 639-1 code of the language actually sung in the song (e.g. \"ko\", \"en\", \"ja\", \"zh\", \"es\") — judge by the song itself, not the title script (an English title can be a Korean song)",
    "- use your own knowledge of the song and artist (discography, well-known songs) to decide artist, title, and language when the metadata alone is ambiguous — do not rely only on the provided title/description text",
    "- if you cannot tell, make your best guess from context",
  ].join("\n");

  // Title/language detection chain; same as backend.lyrics.parse.
  const LLM_PARSE_MODELS = ["gemini-3.5-flash-lite", "gemini-3.8-flash"];

  function sanitizeApiKey(k) {
    let v = String(k || "").trim();
    while (v.length >= 2 && ((v.startsWith('"') && v.endsWith('"')) || (v.startsWith("'") && v.endsWith("'")))) {
      v = v.slice(1, -1).trim();
    }
    return v;
  }

  // Successful parses are cached per video+title: loadForCurrentVideo can
  // refetch (navigate-finish + stale-title heal), and re-asking the LLM
  // would waste quota and can flip artist/title forms between calls.
  const llmParseCache = new Map();
  function llmCacheKey(meta) {
    // Keyed by videoId only: YouTube swaps the DOM title between original
    // and localized/romanized forms during navigation, which otherwise
    // causes a second LLM call for the same video.
    return meta.videoId || (meta.title || "");
  }

  async function fetchLlmParse(meta, opts) {
    if (opts && opts.geminiServices === false) return null;
    const cacheKey = llmCacheKey(meta);
    if (llmParseCache.has(cacheKey)) {
      console.info("[sytktv-llm] using cached parse for", meta.title || "");
      return llmParseCache.get(cacheKey);
    }
    const apiKey = sanitizeApiKey(opts && opts.geminiApiKey);
    const endpoint = ((opts && opts.parseEndpoint) || "").trim();
    const duration = meta.duration || null;
    const prompt =
      LLM_PARSE_PROMPT +
      "\n\nVideo title: " + String(meta.title || "").slice(0, 300) +
      "\nChannel: " + String(meta.artist || "").slice(0, 200) +
      "\nDescription: " + String(meta.description || "").slice(0, 1500) +
      "\nDuration seconds: " + (duration || "unknown");

    async function attempt(url, bodyObj, direct) {
      const safeUrl = url.replace(/([?&]key=)[^&]+/, "$1***");
      const fetchOpts = {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(bodyObj),
      };
      try {
        if (typeof AbortSignal !== "undefined" && AbortSignal.timeout) fetchOpts.signal = AbortSignal.timeout(8000);
      } catch (e) { /* timeout unsupported */ }
      console.info("[sytktv-llm] requesting parse", { url: safeUrl, direct, title: meta.title || "" });
      let resp;
      try {
        resp = await fetch(url, fetchOpts);
      } catch (e) {
        console.warn("[sytktv-llm] parse request failed:", e && e.message);
        return null;
      }
      if (!resp.ok) {
        let bodyText = "";
        try { bodyText = await resp.text(); } catch (e) { /* ignore */ }
        console.warn("[sytktv-llm] parse failed with HTTP", resp.status, safeUrl, bodyText.slice(0, 300));
        return null;
      }
      const data = await resp.json();
      let parsed = null;
      if (direct) {
        const parts = (((data.candidates || [])[0] || {}).content || {}).parts || [];
        const text = parts.filter((p) => !p.thought).map((p) => p.text || "").join("");
        const m = text.match(/\{[\s\S]*\}/);
        if (m) {
          try { parsed = JSON.parse(m[0]); } catch (e) { parsed = null; }
        }
      } else {
        parsed = data;
      }
      const title = String((parsed && parsed.title) || "").trim();
      if (!title) {
        console.warn("[sytktv-llm] parse reply missing title:", parsed);
        return null;
      }
      const langRaw = String((parsed && parsed.language) || "").trim().toLowerCase();
      const result = {
        artist: String((parsed && parsed.artist) || "").trim(),
        title,
        language: /^[a-z]{2,3}(-[a-z0-9]+)?$/.test(langRaw) ? langRaw : "",
      };
      console.info("[sytktv-llm] parsed:", result);
      if (llmParseCache.size >= 50) llmParseCache.delete(llmParseCache.keys().next().value);
      llmParseCache.set(cacheKey, result);
      return result;
    }

    if (apiKey) {
      for (const model of LLM_PARSE_MODELS) {
        const direct = await attempt(
          "https://generativelanguage.googleapis.com/v1beta/models/" +
            encodeURIComponent(model) +
            ":generateContent?key=" + encodeURIComponent(apiKey),
          {
            contents: [{ parts: [{ text: prompt }] }],
            generationConfig: { temperature: 0, maxOutputTokens: 1024 },
          },
          true
        );
        if (direct) return direct;
        console.info("[sytktv-llm] model failed, trying next:", model);
      }
      console.info("[sytktv-llm] direct parse failed, falling back to endpoint");
    }
    if (endpoint && endpoint !== "off") {
      return attempt(endpoint.endsWith("/parse") ? endpoint : endpoint.replace(/\/+$/, "") + "/parse", {
        videoId: meta.videoId || null,
        rawTitle: meta.title || "",
        description: (meta.description || "").slice(0, 1500),
        channelName: meta.artist || "",
        duration,
      }, false);
    }
    console.info("[sytktv-llm] no parse endpoint/key configured, skipping");
    return null;
  }

  Object.assign(S, {
    fetchLlmParse, llmParseCache, sanitizeApiKey,
    llmParsePrompt: LLM_PARSE_PROMPT, llmParseModels: LLM_PARSE_MODELS,
  });
})(globalThis);
