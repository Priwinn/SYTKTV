// SYTKTV Gemini shared helpers: API key handling, status results, language
// hints (matching the Python backend) and active-session cancellation.
(function (global) {
  "use strict";
  const S = global.__sytktvLyricsParts || (global.__sytktvLyricsParts = {});

  function sanitizeApiKey(k) {
    let v = String(k || "").trim();
    while (v.length >= 2 && ((v.startsWith('"') && v.endsWith('"')) || (v.startsWith("'") && v.endsWith("'")))) {
      v = v.slice(1, -1).trim();
    }
    return v;
  }

  function geminiKey(opts) {
    const raw = opts && opts.geminiApiKey;
    if (S.sanitizeApiKey) return S.sanitizeApiKey(raw);
    return sanitizeApiKey(raw);
  }

  function cleanError(err) {
    let msg = err && err.message ? String(err.message) : String(err || "unknown error");
    msg = msg.replace(/([?&]key=)[^&\s]+/g, "$1***");
    if (msg.length > 180) msg = msg.slice(0, 177) + "...";
    return msg;
  }

  function languageBaseCode(value) {
    const s = String(value || "").trim().toLowerCase();
    return s ? s.split("-")[0] : "";
  }

  // Matches backend/services/preprocess/asr/gemini.py:
  // - use meta.llmParsed.language when available, else script detection
  // - reduce to base language codes, dedup
  // - omit hints for English-only (let API auto-detect)
  // - otherwise append "en" so mixed-language songs (e.g. Korean/English)
  //   get both CJK and English hints.
  function languageHints(meta) {
    let prefs = [];
    const llm = meta && meta.llmParsed;
    if (llm && llm.language) {
      prefs = [llm.language];
    } else if (typeof S.detectSongLanguage === "function") {
      prefs = S.detectSongLanguage(
        String((meta && meta.title) || "") + " " + String((meta && meta.artist) || "")
      ) || [];
    }
    const bases = [];
    for (const p of prefs) {
      const b = languageBaseCode(p);
      if (b && !bases.includes(b)) bases.push(b);
    }
    if (!bases.length) return null;
    if (bases.length === 1 && bases[0] === "en") return null;
    if (!bases.includes("en")) bases.push("en");
    return bases;
  }

  function geminiStatusResult(text, source, extra) {
    const msg = String(text || "");
    return Object.assign({
      synced: true,
      lines: [[0, (msg.startsWith("♪") ? "" : "♪ ") + msg]],
      source: source || "gemini-download",
      status: true,
    }, extra || {});
  }

  // Singleton active-session guard so changing source/video stops downloads.
  let activeSession = null;
  let sessionSeq = 0;

  function stopGeminiAudio() {
    sessionSeq++;
    const cur = activeSession;
    activeSession = null;
    const wasActive = !!(cur && cur.active);
    if (cur && typeof cur.stopFn === "function") {
      try { cur.stopFn(); } catch (e) { /* ignore */ }
    }
    return wasActive;
  }

  function beginGeminiSession(stopFn) {
    stopGeminiAudio();
    const seq = sessionSeq;
    const session = { seq, active: true, stopFn };
    activeSession = session;
    return {
      isActive() {
        return activeSession === session && session.active && sessionSeq === seq;
      },
      finish() {
        session.active = false;
        if (activeSession === session) activeSession = null;
      },
    };
  }

  Object.assign(S, {
    sanitizeApiKey,
    geminiKey,
    geminiLanguageHints: languageHints,
    cleanError,
    geminiStatusResult,
    stopGeminiAudio,
    beginGeminiSession,
  });
})(globalThis);
