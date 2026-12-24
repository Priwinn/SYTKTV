// SYTKTV Lyrics LRCLIB provider: search API, word-sync lyricsfile parsing,
// rate-limit retry, and duration/title/language-aware candidate ranking.
(function (global) {
  "use strict";
  const S = global.__sytktvLyricsParts || (global.__sytktvLyricsParts = {});
  const {
    lrclibPairs, trackBase, detectSongLanguage, titlesMismatch, langMismatch,
    titleMatchScore, parseLyricsFile, parseLyricsLines,
  } = S;

  async function fetchJson(url, identifyClient) {
    const headers = { Accept: "application/json" };
    // LRCLIB rate-limits per client identity: ~45/min for generic/browser
    // clients vs ~90/min for identified ones. Browsers can't set UA, so
    // use the documented X-User-Agent alternative (LRCLIB requests only —
    // a custom header would trigger CORS preflight against other APIs).
    if (identifyClient) headers["X-User-Agent"] = "SYTKTV (https://github.com/Priwinn/SYTKTV)";
    const opts = { headers };
    try {
      if (typeof AbortSignal !== "undefined" && AbortSignal.timeout) opts.signal = AbortSignal.timeout(10000);
    } catch (e) { /* timeout unsupported */ }
    const resp = await fetch(url, opts);
    if (!resp.ok) {
      const err = new Error("HTTP " + resp.status);
      err.status = resp.status;
      err.retryAfterMs = 1000 * (Number(resp.headers && resp.headers.get("Retry-After")) || 0);
      throw err;
    }
    return resp.json();
  }

  // ---- LRCLIB ----
  function lrclibToResult(data) {
    if (!data) return null;
    if (data.instrumental) return { synced: true, lines: [[0, "♪ Instrumental ♪"]], source: "lrclib", instrumental: true };
    // Word-synced records carry timings in lyricsfile (syncedLyrics is
    // plain line LRC there); other records may embed <mm:ss.xx> word tags.
    if (data.hasWordSync && data.lyricsfile) {
      const wf = parseLyricsFile(data.lyricsfile);
      if (wf && wf.length) return { synced: true, lines: wf, source: "lrclib" };
    }
    const synced = parseLyricsLines(data.syncedLyrics || "");
    if (synced.length) return { synced: true, lines: synced, source: "lrclib" };
    const plain = (data.plainLyrics || "").trim();
    if (plain) {
      return { synced: false, lines: plain.split("\n").filter((l) => l.trim()).map((l) => [null, l.trim()]), source: "lrclib" };
    }
    return null;
  }

  async function fetchLrclib(meta) {
    const duration = meta.duration ? Math.round(meta.duration) : null;
    // Search-only (KM-style), trying (title, artist) candidate pairs in
    // priority order, spaced 350ms apart (LRCLIB guidance: sequential
    // requests with 200-500ms gaps) to stay under its burst rate limit
    // rate limit (429). Acceptance is duration-first: a synced result
    // whose duration is within 10s of the video (and whose title matches)
    // is accepted immediately; otherwise the best candidate seen so far
    // (synced -> closest duration -> title match) is kept as a fallback
    // while remaining pairs are tried.
    const pairs = lrclibPairs(meta);
    const songBase = trackBase(
      (meta.llmParsed && meta.llmParsed.language) || detectSongLanguage((meta.title || "") + " " + (meta.artist || ""))[0] || ""
    );
    let best = null;
    let bestInstrumental = null;
    // Fallback rank: synced > title/lang match > original-title score >
    // closest duration (duration alone lets wrong short clips beat the
    // correct full song on trailers/edits whose length differs).
    const keyOf = (x) => [x.res.synced ? 0 : 1, x.miss ? 1 : 0, -(x.score || 0), x.diff == null ? 9999 : x.diff];
    const keyLess = (a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2] || a[3] - b[3];
    for (let pi = 0; pi < pairs.length; pi++) {
      const [title, artist] = pairs[pi];
      if (pi > 0) await new Promise((r) => setTimeout(r, 350));
      const params = new URLSearchParams({ track_name: title, artist_name: artist });
      if (duration) params.set("duration", String(duration));
      let results;
      for (let attempt = 0; attempt < 2; attempt++) {
        try {
          results = await fetchJson(`https://lrclib.net/api/search?${params}`, true);
          break;
        } catch (e) {
          // Honor Retry-After (+30% jitter, capped) and retry this pair
          // once instead of hammering into a temporary ban.
          if (e.status === 429 && attempt === 0) {
            const wait = Math.min(6000, Math.max(1000, (e.retryAfterMs || 1000) * 1.3));
            await new Promise((r) => setTimeout(r, wait));
            continue;
          }
          results = null;
        }
      }
      if (!Array.isArray(results) || !results.length) continue;
      const ranked = [];
      for (const r of results) {
        const res = lrclibToResult(r);
        if (!res) continue;
        ranked.push({
          res,
          diff: duration && r.duration ? Math.abs(r.duration - duration) : null,
          // Wrong-language versions (e.g. Japanese release of a Korean
          // song) count as mismatches even when title/duration fit.
          // Validate against the ORIGINAL title (not the query variant):
          // the correct record's title should match what the user opened.
          miss: titlesMismatch(meta.title || "", r.trackName || "") || langMismatch(songBase, res.lines),
          score: titleMatchScore(meta.title || "", r.trackName || ""),
        });
      }
      const accept = ranked
        .filter((x) => x.res.synced && !x.res.instrumental && !x.miss && (x.diff == null || x.diff <= 10))
        // Tiebreak on original-title similarity first, then duration.
        .sort((a, b) => (b.score - a.score) || ((a.diff == null ? 1e9 : a.diff) - (b.diff == null ? 1e9 : b.diff)))[0];
      if (accept) return accept.res;
      for (const x of ranked) {
        const key = keyOf(x);
        const current = x.res.instrumental ? bestInstrumental : best;
        if (current && keyLess(key, current.key) >= 0) continue;
        if (x.res.instrumental) bestInstrumental = { res: x.res, key };
        else best = { res: x.res, key };
      }
    }
    // An "instrumental" record only beats real lyrics when it matches the
    // title and those lyrics do not.
    if (bestInstrumental && (!best || (best.key[1] === 1 && bestInstrumental.key[1] === 0))) {
      best = bestInstrumental;
    }
    if (!best) return null;
    // Fallback whose title never matched any query is probably the wrong
    // song — flag it so Auto can prefer the video's own ASR captions.
    return best.key[1] === 1 ? { ...best.res, lowConfidence: true } : best.res;
  }

  Object.assign(S, { fetchLrclib, lrclibToResult });
})(globalThis);
