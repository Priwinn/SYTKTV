// SYTKTV Lyrics providers: source orchestration (auto race, LRCLIB, YouTube
// CC, LLM title parsing) and the line-window picker. Part modules loaded
// before this file (see manifest.json) register on __sytktvLyricsParts.
(function (global) {
  "use strict";
  const LYRIC_PARTS = ["lyrics_parse.js", "lyrics_lrclib.js", "lyrics_cc.js", "lyrics_llm.js"];

  // The extension loads the part scripts via manifest.json before this file.
  // When this file is evaluated standalone (VM-based unit tests), load the
  // sibling part files synchronously from the extension directory instead.
  function loadStandaloneParts(fileNames) {
    var req = null;
    try {
      if (typeof require === "function") req = require;
      else {
        var hostProcess = console.constructor.constructor("return typeof process !== 'undefined' ? process : null")();
        if (hostProcess && hostProcess.mainModule && hostProcess.mainModule.require) {
          req = hostProcess.mainModule.require.bind(hostProcess.mainModule);
        }
      }
    } catch (e) { req = null; }
    if (!req) throw new Error("SYTKTV parts not loaded and no standalone loader available");
    var fs = req("fs");
    var path = req("path");
    var proc = req("process");
    var dirs = [];
    function addAncestors(start) {
      if (!start) return;
      var cur = path.resolve(start);
      for (;;) {
        dirs.push(path.join(cur, "extension"));
        dirs.push(cur);
        var parent = path.dirname(cur);
        if (parent === cur) break;
        cur = parent;
      }
    }
    try { addAncestors(proc.cwd()); } catch (e) {}
    if (proc.mainModule && proc.mainModule.filename) {
      try {
        addAncestors(path.dirname(proc.mainModule.filename));
        var src = fs.readFileSync(proc.mainModule.filename, "utf8");
        var re = /["'`]([^"'`\r\n]*?)[\\/]+extension[\\/]+/g;
        var m;
        while ((m = re.exec(src))) {
          var raw = m[0].slice(1).replace(/\\\\/g, "/").replace(/\\/g, "/");
          var idx = raw.lastIndexOf("extension");
          if (idx >= 0) dirs.push(path.join(raw.slice(0, idx), "extension"));
        }
      } catch (e) {}
    }
    for (var i = 0; i < dirs.length; i++) {
      var dir = dirs[i];
      var ok = true;
      for (var j = 0; j < fileNames.length; j++) {
        if (!fs.existsSync(path.join(dir, fileNames[j]))) { ok = false; break; }
      }
      if (!ok || !fs.existsSync(path.join(dir, "manifest.json"))) continue;
      for (var k = 0; k < fileNames.length; k++) (0, eval)(fs.readFileSync(path.join(dir, fileNames[k]), "utf8"));
      return;
    }
    throw new Error("SYTKTV parts not found");
  }

  const P = global.__sytktvLyricsParts;
  if (!P || !P.parseLrc || !P.fetchLrclib || !P.fetchYouTubeCC || !P.fetchLlmParse) {
    loadStandaloneParts(LYRIC_PARTS);
  }
  const S = global.__sytktvLyricsParts;
  const { fetchYouTubeCC, fetchLlmParse, fetchLrclib, lineProgress } = S;

  async function fetchLyrics(meta, sourcePref, opts) {
    const pref = ["auto", "lrclib", "cc", "lrc", "off"].includes(sourcePref) ? sourcePref : "auto";
    if (pref === "off") return null;
    if (pref === "cc") return fetchYouTubeCC(meta, "any", opts && opts.ccLanguage);
    if (opts && (opts.parseEndpoint || opts.geminiApiKey) && !meta.llmParsed) {
      try {
        meta.llmParsed = await fetchLlmParse(meta, opts);
      } catch (e) { /* proxy unreachable — heuristics still apply */ }
    }
    if (pref === "lrclib") return fetchLrclib(meta);
    if (pref === "lrc") {
      // Explicit "LRC synced" dropdown choice: LRCLIB only, no CC.
      return fetchLrclib(meta);
    }
    if (pref === "auto") {
      // Race manual CC against LRCLIB: whichever produces an acceptable
      // result first wins (CC: any hit; LRCLIB: hit that isn't the
      // low-confidence fallback). The loser finishes in the background.
      // This caps the common-case latency at the faster source instead of
      // sum-of-failures. A low-confidence LRCLIB result is still held as
      // fallback behind ASR captions below.
      const ccP = fetchYouTubeCC(meta, "manual");
      const lrcP = fetchLrclib(meta);
      let lrcFallback = null;
      const winner = await new Promise((resolve) => {
        let settled = 0;
        const done = (v, isLrc) => {
          if (v && (!isLrc || !v.lowConfidence)) return resolve(v);
          if (isLrc && v) lrcFallback = v;
          if (++settled === 2) resolve(null);
        };
        ccP.then((v) => done(v, false)).catch(() => done(null, false));
        lrcP.then((v) => done(v, true)).catch(() => done(null, true));
      });
      if (winner) return winner;
      if (lrcFallback) {
        // Title-mismatched LRCLIB fallback is likely the wrong song — the
        // video's own ASR captions (right words) beat it.
        const ccAny = await fetchYouTubeCC(meta, "any");
        return ccAny || lrcFallback;
      }
      return fetchYouTubeCC(meta, "any");
    }
    return fetchLrclib(meta); // unreachable for known prefs; safe default
  }

  // Pick the window of lines to show (KM-style display modes):
  // mode 1 = current only, 2 = current+next, 3 = prev+current+next.
  // Synced: line whose timestamp <= pos. Unsynced: proportional to
  // position/duration (KM's plain-text auto-scroll), or static first
  // lines when autoScroll is off. Returns [{text, current}].
  function pickLine(lyrics, pos, duration, mode, autoScroll) {
    if (!lyrics || !lyrics.lines || !lyrics.lines.length) return [];
    const lines = lyrics.lines;
    let idx = 0;
    if (lyrics.synced) {
      idx = -1;
      for (let i = 0; i < lines.length; i++) {
        if (lines[i][0] <= pos) idx = i;
        else break;
      }
      // Lines with end times (CC events, lyricsfile): match YouTube's
      // display windows during long silences only — blank before the
      // first event and when the next line is >4s away (intro credits,
      // instrumental breaks); normal inter-line gaps hold the previous
      // line (karaoke standard, avoids flicker at every line end).
      // Sources without end times keep hold-until-next-line.
      if (idx < 0) {
        if (lines[0][2] != null) return [];
        idx = 0;
      } else if (lines[idx][2] != null && pos > lines[idx][2]) {
        const nextStart = idx + 1 < lines.length ? lines[idx + 1][0] : Infinity;
        if (nextStart - pos > 4.0) return [];
      }
    } else if (autoScroll !== false && duration && Number.isFinite(duration) && duration > 0 && pos != null) {
      idx = Math.min(lines.length - 1, Math.max(0, Math.floor((pos / duration) * lines.length)));
    }
    let start = idx;
    let end = idx + 1;
    if (mode >= 2) end = idx + 2;
    if (mode >= 3) start = Math.max(0, idx - 1);
    const out = [];
    for (let i = start; i < Math.min(end, lines.length); i++) {
      const entry = {
        text: lines[i][1],
        current: i === idx,
        start: lines[i][0],
        end: lines[i][2] != null ? lines[i][2] : null,
        words: lines[i][3] || null,
        progress: null,
      };
      if (entry.current && lyrics.synced) {
        entry.progress = lineProgress(lines[i], i + 1 < lines.length ? lines[i + 1][0] : null, pos);
      }
      out.push(entry);
    }
    return out;
  }

  global.SYTKTVLyrics = {
    fetchLyrics,
    _internals: {
      cleanTrackTitle: S.cleanTrackTitle,
      cleanArtist: S.cleanArtist,
      parseLrc: S.parseLrc,
      fetchLrclib,
      pickLine,
      titlesMismatch: S.titlesMismatch,
      normTitle: S.normTitle,
      titleMatchScore: S.titleMatchScore,
      titleCandidates: S.titleCandidates,
      artistCandidates: S.artistCandidates,
      candidatePairs: S.candidatePairs,
      lrclibPairs: S.lrclibPairs,
      fetchYouTubeCC,
      loadCaptionTracks: S.loadCaptionTracks,
      extractCaptionTracks: S.extractCaptionTracks,
      pickCaptionTrack: S.pickCaptionTrack,
      parseJson3: S.parseJson3,
      harvestPot: S.harvestPot,
      detectSongLanguage: S.detectSongLanguage,
      lyricsScript: S.lyricsScript,
      langMismatch: S.langMismatch,
      parseArtistTitle: S.parseArtistTitle,
      triggerCaptionLoad: S.triggerCaptionLoad,
      restoreCaptionState: S.restoreCaptionState,
      fetchLlmParse,
      llmParseCache: S.llmParseCache,
      sanitizeApiKey: S.sanitizeApiKey,
      parseEnhancedLrc: S.parseEnhancedLrc,
      parseLyricsLines: S.parseLyricsLines,
      parseLyricsFile: S.parseLyricsFile,
      lineProgress,
      lrclibToResult: S.lrclibToResult,
    },
  };
})(globalThis);
