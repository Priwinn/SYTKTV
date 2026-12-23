// SYTKTV Lyrics YouTube closed-captions provider: caption track discovery,
// track selection, PO-token harvest, timedtext fetch/retry, and JSON3 parsing.
(function (global) {
  "use strict";
  const S = global.__sytktvLyricsParts || (global.__sytktvLyricsParts = {});
  const { detectSongLanguage, trackBase, trackFamily } = S;

  // ---- YouTube closed captions ----
  // Caption tracks ride the player response (captionTracks[].baseUrl).
  // timedtext now requires the player's PO token ("pot") — a bare baseUrl
  // fetch returns an empty body. The token is harvested from Performance
  // resource entries populated by the player's own caption request; the
  // fetch is retried briefly while waiting for one to appear.
  function extractCaptionTracks(text) {
    const marker = '"captionTracks":';
    const start = (text || "").indexOf(marker);
    if (start < 0) return [];
    const open = text.indexOf("[", start + marker.length);
    if (open < 0) return [];
    let depth = 0;
    let inStr = false;
    let esc = false;
    for (let j = open; j < text.length; j++) {
      const c = text[j];
      if (inStr) {
        if (esc) esc = false;
        else if (c === "\\") esc = true;
        else if (c === '"') inStr = false;
        continue;
      }
      if (c === '"') inStr = true;
      else if (c === "[") depth++;
      else if (c === "]") {
        depth--;
        if (!depth) {
          try { return JSON.parse(text.slice(open, j + 1)); } catch (e) { return []; }
        }
      }
    }
    return [];
  }


  // mode "manual": only non-ASR tracks are considered (the caller applies
  // a song-language gate). mode "any": ASR tracks allowed as last resort,
  // with a small bonus keeping manual tracks ahead at equal language score.
  function pickCaptionTrack(tracks, songPrefs, mode) {
    if (!tracks || !tracks.length) return null;
    const prefs = [...(songPrefs || [])];
    try {
      const lang = ((global.navigator && global.navigator.language) || "").split("-")[0].toLowerCase();
      if (lang && !prefs.some((p) => trackBase(p) === lang)) prefs.push(lang);
    } catch (e) { /* no navigator (tests) */ }
    for (const l of ["en", "zh", "ja", "ko"]) if (!prefs.some((p) => trackBase(p) === l)) prefs.push(l);
    const pool = mode === "manual" ? tracks.filter((t) => t.kind !== "asr") : tracks;
    if (!pool.length) return null;
    // Score: exact code (3) > same zh family simp/trad (2) > same base (1),
    // weighted by preference order; manual tracks get a small bonus.
    let best = null;
    let bestScore = -1;
    for (const t of pool) {
      const code = (t.languageCode || "").toLowerCase();
      let score = t.kind !== "asr" ? 5 : 0;
      for (let i = 0; i < prefs.length; i++) {
        const p = prefs[i].toLowerCase();
        let s = 0;
        if (code === p) s = 3;
        else if (trackBase(code) === trackBase(p)) s = trackFamily(code) && trackFamily(code) === trackFamily(p) ? 2 : 1;
        if (s) score = Math.max(score, (prefs.length - i) * 10 + s + (t.kind !== "asr" ? 5 : 0));
      }
      if (score > bestScore) {
        bestScore = score;
        best = t;
      }
    }
    return best || pool[0];
  }

  // The player only mints a PO token after it fetches captions itself.
  // If CC is off, briefly toggle it on (which triggers that fetch), then
  // restore the prior state once our own fetch is done. Returns true if
  // this call turned captions on.
  function subtitlesButton() {
    try {
      return document.querySelector(".ytp-subtitles-button");
    } catch (e) {
      return null;
    }
  }
  function triggerCaptionLoad() {
    const btn = subtitlesButton();
    if (!btn) {
      console.warn("[sytktv-cc] subtitles button not found, cannot auto-toggle CC");
      return false;
    }
    if (btn.getAttribute("aria-pressed") === "true") {
      console.info("[sytktv-cc] CC already on (aria-pressed=true)");
      return false;
    }
    btn.click();
    return true;
  }
  function restoreCaptionState(triggered) {
    if (!triggered) return;
    const btn = subtitlesButton();
    if (btn && btn.getAttribute("aria-pressed") === "true") btn.click();
  }

  // PO tokens are harvested live via PerformanceObserver: the resource
  // timing buffer holds only ~150 entries by default and YouTube evicts
  // the timedtext entry long before we poll it.
  let harvestedPotValue = null;
  let potObserverStarted = false;
  function startPotObserver() {
    if (potObserverStarted) return;
    potObserverStarted = true;
    try {
      if (typeof performance !== "undefined" && performance.setResourceTimingBufferSize) {
        performance.setResourceTimingBufferSize(1000);
      }
      if (typeof PerformanceObserver !== "undefined") {
        new PerformanceObserver((list) => {
          for (const e of list.getEntries()) {
            if (e.name && e.name.includes("/api/timedtext")) {
              const m = e.name.match(/[?&]pot=([^&]+)/);
              if (m) harvestedPotValue = decodeURIComponent(m[1]);
            }
          }
        }).observe({ entryTypes: ["resource"] });
      }
    } catch (e) { /* fall back to entry scans */ }
  }

  function harvestPot() {
    startPotObserver();
    if (harvestedPotValue) return harvestedPotValue;
    try {
      const entries = global.performance && performance.getEntriesByType ? performance.getEntriesByType("resource") : [];
      for (let i = entries.length - 1; i >= 0; i--) {
        const name = entries[i].name || "";
        if (name.includes("/api/timedtext") && name.includes("&pot=")) {
          const m = name.match(/[?&]pot=([^&]+)/);
          if (m) {
            harvestedPotValue = decodeURIComponent(m[1]);
            return harvestedPotValue;
          }
        }
      }
    } catch (e) { /* fall through */ }
    return null;
  }

  function parseJson3(json) {
    const lines = [];
    for (const e of (json && json.events) || []) {
      const segs = e.segs || [];
      const text = segs.map((s) => s.utf8 || "").join("").replace(/[\n\r]+/g, " ").replace(/\s+/g, " ").trim();
      if (!text) continue;
      const start = Number(e.tStartMs || 0) / 1000;
      const durMs = Number(e.dDurationMs || 0);
      // The same text while the previous line is still up is a re-sent
      // event; once that line has ended it is a lyric sung again.
      const prev = lines[lines.length - 1];
      if (prev && prev[1] === text) {
        const prevEnd = prev[2] != null ? prev[2] : (prev[3] ? prev[3][prev[3].length - 1].end : prev[0] + 1);
        if (start < prevEnd - 0.05) {
          const end = start + durMs / 1000;
          if (end > prevEnd) prev[2] = end;
          continue;
        }
      }
      // Third element = event end (seconds), CC only: lets pickLine match
      // YouTube's display windows (blank between events) instead of
      // holding the last line until the next one starts.
      const line = durMs > 0 ? [start, text, start + durMs / 1000] : [start, text];
      // Per-segment timings (tOffsetMs) give word-level karaoke data.
      const words = [];
      for (const s of segs) {
        const wt = (s.utf8 || "").replace(/[\n\r]+/g, " ");
        if (!wt.trim()) continue;
        const off = Number(s.tOffsetMs || 0) / 1000;
        const sdur = Number(s.dDurationMs || 0) / 1000;
        words.push({ t: start + off, end: sdur > 0 ? start + off + sdur : null, text: wt });
      }
      if (words.length > 1) {
        words.forEach((w, i) => {
          if (w.end == null) w.end = i + 1 < words.length ? words[i + 1].t : (durMs > 0 ? start + durMs / 1000 : w.t + 1);
        });
        while (line.length < 3) line.push(null);
        line[3] = words;
      }
      lines.push(line);
    }
    return lines;
  }

  // Per-video caption-track cache (manual + ASR attempts share one fetch).
  let ccTracksCache = null;
  // Successful CC results cached per video+mode so heal-refetches and
  // retries don't refetch timedtext.
  const ccResultCache = new Map();
  async function loadCaptionTracks(videoId) {
    if (ccTracksCache && ccTracksCache.videoId === videoId) return ccTracksCache.tracks;
    let tracks = [];
    try {
      const html = await (await fetch(`https://www.youtube.com/watch?v=${encodeURIComponent(videoId)}`)).text();
      tracks = extractCaptionTracks(html);
    } catch (e) {
      tracks = [];
    }
    ccTracksCache = { videoId, tracks };
    return tracks;
  }

  async function fetchYouTubeCC(meta, mode, forceLang) {
    if (!meta || !meta.videoId) return null;
    const resultCacheKey = meta.videoId + "|" + (mode || "any") + "|" + (forceLang || "");
    if (ccResultCache.has(resultCacheKey)) return ccResultCache.get(resultCacheKey);
    const tracks = await loadCaptionTracks(meta.videoId);
    const songPrefs =
      meta.llmParsed && meta.llmParsed.language
        ? [meta.llmParsed.language]
        : detectSongLanguage((meta.title || "") + " " + (meta.artist || ""));
    // Explicit user track choice (hover-bar dropdown) bypasses prefs+gate.
    let track = null;
    if (forceLang) {
      const matches = tracks.filter((t) => t.languageCode === forceLang);
      track = matches.find((t) => t.kind !== "asr") || matches[0] || null;
    } else {
      track = pickCaptionTrack(tracks, songPrefs, mode || "any");
    }
    if (!track || !track.baseUrl) return null;
    // Manual mode is first-priority, so it must match the detected song
    // language (when detected) — a wrong-language manual track must not
    // preempt LRCLIB or the song-language ASR track.
    if ((mode || "any") === "manual" && songPrefs.length) {
      const bases = songPrefs.map(trackBase);
      if (!bases.includes(trackBase(track.languageCode))) return null;
    }
    const sep = track.baseUrl.includes("?") ? "&" : "?";
    console.info("[sytktv-cc] track picked:", track.languageCode, "kind:", track.kind || "manual", "mode:", mode || "any");
    // No PO token yet (player hasn't fetched captions — typically CC off):
    // toggle CC on to make the player fetch (minting a token), then
    // restore the off state after our fetch settles.
    const triggeredCc = !harvestPot() ? triggerCaptionLoad() : false;
    if (triggeredCc) console.info("[sytktv-cc] toggled CC on to trigger caption load");
    // Retry budget: manual mode runs first in Auto, so keep its worst-case
    // wait short before falling through to providers — but when we just
    // toggled CC on, give the player more time to actually fetch captions
    // (and mint the token) before restoring the off state.
    const delays =
      (mode || "any") === "manual"
        ? triggeredCc
          ? [1200, 2000, 3000]
          : [900, 1800]
        : [1500, 1500, 1500];
    for (let attempt = 0; attempt <= delays.length; attempt++) {
      const pot = harvestPot();
      console.info("[sytktv-cc] attempt", attempt, "pot:", pot ? "present" : "none");
      let url = track.baseUrl + sep + "fmt=json3";
      if (pot) url += "&potc=1&pot=" + encodeURIComponent(pot) + "&xorb=2&xobt=3&xovt=3&cbr=Chrome&c=WEB&cplayer=UNIPLAYER";
      try {
        const resp = await fetch(url);
        if (resp.ok) {
          const lines = parseJson3(await resp.json());
          if (lines.length) {
            console.info("[sytktv-cc] fetched", lines.length, "lines");
            restoreCaptionState(triggeredCc);
            const result = { synced: true, lines, source: "youtube-cc" };
            if (ccResultCache.size >= 20) ccResultCache.delete(ccResultCache.keys().next().value);
            ccResultCache.set(resultCacheKey, result);
            return result;
          }
        }
      } catch (e) { /* retry while waiting for a PO-token entry */ }
      // We toggled CC on ourselves but no token appeared by attempt 1:
      // the player isn't fetching captions this way — bail early rather
      // than burning the full retry budget.
      if (triggeredCc && attempt >= 1 && !harvestPot()) {
        console.warn("[sytktv-cc] auto-toggle produced no PO token, giving up early");
        break;
      }
      if (attempt < delays.length) await new Promise((r) => setTimeout(r, delays[attempt]));
    }
    console.warn("[sytktv-cc] timedtext fetch failed after", delays.length + 1, "attempts (pot:", harvestPot() ? "present" : "none", ")");
    restoreCaptionState(triggeredCc);
    return null;
  }

  Object.assign(S, {
    fetchYouTubeCC, loadCaptionTracks, extractCaptionTracks, pickCaptionTrack,
    parseJson3, harvestPot, triggerCaptionLoad, restoreCaptionState,
  });
})(globalThis);
