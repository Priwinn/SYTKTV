// SYTKTV Lyrics providers: LRCLIB (search + lyricsfile/enhanced word sync)
// and YouTube CC, with optional LLM title parsing. Mirrors
// backend/services/lrclib.py.
(function (global) {
  "use strict";

  function cleanTrackTitle(title) {
    let t = title || "";
    // Leading quality/official tags, incl. fullwidth brackets (【HD】, （高清）)
    t = t.replace(/^\s*[\[【(（][^\]】)）]*(hd|4k|高清|官方|字幕)[^\]】)）]*[\]】)）]\s*/i, "");
    // Trailing bracketed clutter, ASCII or fullwidth (（官方MV）, [完整版])
    t = t.replace(/\s*[\(\[（【][^()\[\]（）【】]*(official|oficial|music video|videoclip|mv|lyrics?|letra|audio|visualizer|feat|ft\.?|with|en vivo|官方|高清|字幕|歌词|歌詞|完整版|音樂|音乐|視頻|视频)[^()\[\]（）【】]*[\)\]）】]\s*$/i, "");
    t = t.replace(/\s*-\s+(official|官方).*$/i, "");
    t = t.replace(/\s*-\s+(feat|with|prod)\..*$/i, "");
    t = t.replace(/\s*(official\s*(mv|music video)?|官方\s*(mv|音樂|音乐|視頻|视频)?|videoclip\s+oficial|oficial)\s*$/i, "");
    return t.trim() || title;
  }

  function cleanArtist(artist) {
    let a = artist || "";
    a = a.replace(/\s*-\s*topic\s*$/i, "");
    a = a.replace(/\s+(official|vevo)\s*$/i, "");
    a = a.replace(/\s*(official\s*)?(music|video)\s*$/i, "");
    a = a.replace(/\s*官方\s*$/, "");
    return a.trim() || artist;
  }

  // Unicode-aware title normalizer for match validation: NFKC-fold, drop
  // everything except letters/digits (all scripts). Spaceless titles
  // (Chinese/Japanese/Korean) become one comparable string.
  function normTitle(s) {
    return (s || "").normalize("NFKC").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");
  }

  // Query candidates: LLM-parsed pair first when available (see
  // candidatePairs/lrclibPairs); heuristic fallback is just the cleaned
  // title (+ raw) with the channel artist. No rule-based word filtering —
  // messy titles are the LLM's job.
  // Fast parse: split "Artist - Title" (and variants) on the first strong
  // separator. Returns {artist, title} or null. Used only to generate an
  // extra candidate pair — downstream validation decides.
  function parseArtistTitle(title) {
    const t = (title || "").trim();
    if (!t) return null;
    const seps = [/\s+-\s+/, /\s+–\s+/, /\s+—\s+/, /\s+·\s+/, /\s*\|\s*/, /\s+:\s+/];
    for (const sep of seps) {
      const parts = t.split(sep);
      if (parts.length >= 2) {
        const left = parts[0].trim();
        const right = parts.slice(1).join(" - ").trim();
        if (left.length >= 2 && right.length >= 2 && left !== t && right !== t) {
          return { artist: left, title: right };
        }
      }
    }
    return null;
  }

  function titleCandidates(title) {
    const cleaned = cleanTrackTitle(title || "");
    const out = [cleaned];
    const parsed = parseArtistTitle(cleaned);
    if (parsed && parsed.title !== cleaned) out.push(parsed.title);
    const raw = (title || "").trim();
    if (raw && raw !== cleaned) out.push(raw);
    return out;
  }

  function artistCandidates(meta) {
    const out = [];
    const a = cleanArtist((meta.artist || "").split(",")[0]);
    if (a) out.push(a);
    const parsed = parseArtistTitle(cleanTrackTitle(meta.title || ""));
    if (parsed && parsed.artist && !out.includes(parsed.artist)) out.push(parsed.artist);
    return out.length ? out : [""];
  }

  // Ordered (title, artist) pairs to try, best-first by diagonal priority.
  // An LLM-parsed pair (meta.llmParsed, from the user's own parse proxy)
  // goes first when present.
  function candidatePairs(meta, includeEmptyArtist) {
    const titles = titleCandidates(meta.title || "");
    const artists = artistCandidates(meta);
    if (includeEmptyArtist) artists.push("");
    const pairs = [];
    const seen = new Set();
    if (meta.llmParsed && meta.llmParsed.title) {
      const key = meta.llmParsed.title + "\u0000" + (meta.llmParsed.artist || "");
      seen.add(key);
      pairs.push([meta.llmParsed.title, meta.llmParsed.artist || ""]);
    }
    for (let sum = 0; sum <= titles.length + artists.length; sum++) {
      for (let ti = 0; ti < titles.length; ti++) {
        const ai = sum - ti;
        if (ai < 0 || ai >= artists.length) continue;
        const key = titles[ti] + "\u0000" + artists[ai];
        if (!seen.has(key)) {
          seen.add(key);
          pairs.push([titles[ti], artists[ai]]);
        }
      }
    }
    return pairs;
  }

  // LRCLIB pair shortlist (<=4), search-only: LLM pair (when present),
  // then cleaned title with/without artist, then raw title. Spaced out
  // because LRCLIB rate-limits bursts (429).
  function lrclibPairs(meta) {
    const titles = titleCandidates(meta.title || "");
    const artists = artistCandidates(meta);
    const a0 = artists[0] || "";
    const pairs = [];
    const seen = new Set();
    const add = (t, a) => {
      const k = t + "\u0000" + a;
      if (t && !seen.has(k)) {
        seen.add(k);
        pairs.push([t, a]);
      }
    };
    if (meta.llmParsed && meta.llmParsed.title) add(meta.llmParsed.title, meta.llmParsed.artist || a0);
    const parsed = parseArtistTitle(cleanTrackTitle(meta.title || ""));
    if (parsed) add(parsed.title, parsed.artist);
    add(titles[0], a0);
    if (titles[1]) add(titles[1], a0);
    add(titles[0], "");
    return pairs.slice(0, 4);
  }

  // Dominant script of lyric text (for language-consistency checks):
  // "ja" | "ko" | "zh" | null (latin/other — undeterminable).
  function lyricsScript(lines) {
    let kana = 0, hangul = 0, han = 0;
    const sample = (lines || []).slice(0, 30).map((l) => l[1] || "").join("");
    for (const ch of sample) {
      const c = ch.codePointAt(0);
      if ((c >= 0x3040 && c <= 0x30ff) || (c >= 0xff66 && c <= 0xff9d)) kana++;
      else if (c >= 0xac00 && c <= 0xd7a3) hangul++;
      else if ((c >= 0x3400 && c <= 0x9fff) || (c >= 0xf900 && c <= 0xfaff)) han++;
    }
    // Require >=3 chars of evidence: tiny samples (a lone kanji line)
    // shouldn't flip the verdict.
    if (kana >= 3 && kana >= hangul) return "ja";
    if (hangul >= 3) return "ko";
    if (han >= 3) return "zh";
    return null;
  }

  function langMismatch(detectedBase, lines) {
    if (!["ko", "ja", "zh"].includes(detectedBase)) return false;
    const sc = lyricsScript(lines);
    return !!sc && sc !== detectedBase;
  }

  // Graded similarity of a candidate track name to the ORIGINAL video
  // title (1 = containment either way, else char-set overlap ratio).
  // Used to tiebreak between acceptable candidates after the LLM pair
  // has done the querying.
  function titleMatchScore(expected, actual) {
    const q = normTitle(expected);
    const m = normTitle(actual);
    if (!q || !m) return 0;
    if (q.includes(m) || m.includes(q)) return 1;
    const qSet = new Set(q);
    const mSet = new Set(m);
    let inter = 0;
    for (const c of qSet) if (mSet.has(c)) inter++;
    return inter / Math.max(qSet.size, mSet.size);
  }

  function titlesMismatch(expected, actual) {
    const q = normTitle(expected);
    const m = normTitle(actual);
    if (!q || !m) return false;
    if (q.includes(m) || m.includes(q)) return false;
    // Short titles: character overlap is meaningless (a 2-3 char norm
    // "matches" almost anything sharing a letter) — require containment.
    if (Math.min(q.length, m.length) <= 3) return true;
    const qSet = new Set(q);
    const mSet = new Set(m);
    const inter = [...qSet].filter((c) => mSet.has(c)).length;
    return inter / Math.max(qSet.size, mSet.size) < 0.5;
  }

  // Enhanced LRC with inline word tags: [00:12.00]<00:12.00>word1 <00:12.50>word2
  // Returns lines [start, text, null, words] when any tags are present,
  // else null (caller falls back to plain parseLrc).
  function parseEnhancedLrc(text) {
    const lines = [];
    let sawWords = false;
    for (const raw of (text || "").split("\n")) {
      const m = raw.trim().match(/^\[(\d+):(\d+(?:\.\d+)?)\]\s*(.*)$/);
      if (!m) continue;
      const t = parseInt(m[1], 10) * 60 + parseFloat(m[2]);
      const rest = m[3] || "";
      const tagRe = /<(\d+):(\d+(?:\.\d+)?)>/g;
      const tags = [];
      let tm;
      while ((tm = tagRe.exec(rest))) tags.push({ at: tm.index, end: tagRe.lastIndex, t: parseInt(tm[1], 10) * 60 + parseFloat(tm[2]) });
      if (!tags.length) {
        lines.push([t, rest.trim()]);
        continue;
      }
      sawWords = true;
      const words = tags.map((tag, i) => ({
        t: tag.t,
        end: i + 1 < tags.length ? tags[i + 1].t : null,
        text: rest.slice(tag.end, i + 1 < tags.length ? tags[i + 1].at : rest.length),
      }));
      lines.push([t, rest.replace(/<[^>]+>/g, "").trim(), null, words]);
    }
    if (!sawWords) return null;
    for (let i = 0; i < lines.length; i++) {
      const w = lines[i][3];
      if (!w) continue;
      for (let j = 0; j < w.length; j++) {
        if (w[j].end == null) w[j].end = j + 1 < w.length ? w[j + 1].t : (i + 1 < lines.length ? lines[i + 1][0] : w[j].t + 1);
      }
    }
    return lines;
  }

  function parseLyricsLines(text) {
    return parseEnhancedLrc(text) || parseLrc(text);
  }

  // LRCLIB lyricsfile (YAML): lines with start_ms/end_ms and per-word
  // start_ms. Minimal indentation-based parser for that fixed schema;
  // returns lines [start, text, end, words] or null when unusable.
  function parseLyricsFile(text) {
    if (!text || !text.includes("lines:")) return null;
    const unq = (v) => {
      v = v.trim();
      if (v.startsWith("'") && v.endsWith("'") && v.length >= 2) return v.slice(1, -1).replace(/''/g, "'");
      if (v.startsWith('"') && v.endsWith('"')) {
        try { return JSON.parse(v); } catch (e) { return v.slice(1, -1); }
      }
      return v;
    };
    const lines = [];
    let cur = null;
    let inWords = false;
    for (const raw of text.split("\n")) {
      let m;
      if ((m = raw.match(/^- text:\s?(.*)$/))) {
        cur = [0, unq(m[1]), null, []];
        lines.push(cur);
        inWords = false;
      } else if (!cur) {
        continue;
      } else if ((m = raw.match(/^  - text:\s?(.*)$/))) {
        inWords = true;
        cur[3].push({ t: 0, end: null, text: unq(m[1]) });
      } else if (/^  words:\s*$/.test(raw)) {
        inWords = true;
      } else if (!inWords && (m = raw.match(/^  start_ms:\s*(\d+)/))) {
        cur[0] = Number(m[1]) / 1000;
      } else if (!inWords && (m = raw.match(/^  end_ms:\s*(\d+)/))) {
        cur[2] = Number(m[1]) / 1000;
      } else if (inWords && (m = raw.match(/^    start_ms:\s*(\d+)/))) {
        const w = cur[3][cur[3].length - 1];
        if (w) w.t = Number(m[1]) / 1000;
      }
    }
    if (!lines.length) return null;
    for (let i = 0; i < lines.length; i++) {
      const w = lines[i][3];
      for (let j = 0; j < w.length; j++) {
        if (w[j].end == null) w[j].end = j + 1 < w.length ? w[j + 1].t : (lines[i][2] != null ? lines[i][2] : (i + 1 < lines.length ? lines[i + 1][0] : w[j].t + 1));
      }
      if (!w.length) lines[i] = lines[i][2] != null ? [lines[i][0], lines[i][1], lines[i][2]] : [lines[i][0], lines[i][1]];
    }
    return lines;
  }

  // Karaoke progress fraction for a line (KM-style): word lines are
  // char-weighted (partial word counts by its time fraction), plain
  // synced lines are time-based between start and end/next start.
  function lineProgress(line, nextStart, pos) {
    if (!line || pos == null) return 0;
    const start = line[0];
    if (line[3] && line[3].length) {
      let total = 0;
      let sung = 0;
      for (const w of line[3]) {
        const len = w.text.length;
        total += len;
        if (pos >= w.end) sung += len;
        else if (pos >= w.t && w.end > w.t) sung += len * Math.min(1, (pos - w.t) / (w.end - w.t));
      }
      return total ? sung / total : 0;
    }
    const end = line[2] != null ? line[2] : (nextStart != null ? nextStart : start);
    if (end <= start) return pos >= start ? 1 : 0;
    return Math.min(1, Math.max(0, (pos - start) / (end - start)));
  }

  function parseLrc(text) {
    const lines = [];
    const re = /\[(\d+):(\d+(?:\.\d+)?)\]\s*(.*)/;
    for (const raw of (text || "").split("\n")) {
      const m = raw.trim().match(re);
      if (m) lines.push([parseInt(m[1], 10) * 60 + parseFloat(m[2]), m[3].trim()]);
    }
    return lines;
  }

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
    if (data.instrumental) return { synced: true, lines: [[0, "♪ Instrumental ♪"]], source: "lrclib" };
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
        .filter((x) => x.res.synced && !x.miss && (x.diff == null || x.diff <= 10))
        // Tiebreak on original-title similarity first, then duration.
        .sort((a, b) => (b.score - a.score) || ((a.diff == null ? 1e9 : a.diff) - (b.diff == null ? 1e9 : b.diff)))[0];
      if (accept) return accept.res;
      for (const x of ranked) {
        const key = keyOf(x);
        if (!best || keyLess(key, best.key) < 0) best = { res: x.res, key };
      }
    }
    if (!best) return null;
    // Fallback whose title never matched any query is probably the wrong
    // song — flag it so Auto can prefer the video's own ASR captions.
    return best.key[1] === 1 ? { ...best.res, lowConfidence: true } : best.res;
  }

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

  // Simplified-only / traditional-only hanzi markers for zh variant choice.
  const SIMP_ONLY = new Set("爱国话语说谁听见时这们个为来过还进远运边达选页风云龙书长门问间关开东车马鱼鸟鸡鸭饭馆体点经观现发后里当");
  const TRAD_ONLY = new Set("愛國話語說誰聽見時這們個為來過還進遠運邊達選頁風雲龍書長門問間關開東車馬魚鳥雞鴨飯館體點經觀現發後裡當");

  // Detect the song's language from its title (script-based; Latin-only
  // titles return [] and fall back to browser-language prefs). Returns
  // ordered BCP-47-ish candidate codes for caption-track matching.
  function detectSongLanguage(text) {
    const s = text || "";
    if (/[\u3040-\u30ff\uff66-\uff9d]/.test(s)) return ["ja"];
    if (/[\uac00-\ud7a3]/.test(s)) return ["ko"];
    if (/[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]/.test(s)) {
      let simp = 0, trad = 0;
      for (const ch of s) {
        if (SIMP_ONLY.has(ch)) simp++;
        else if (TRAD_ONLY.has(ch)) trad++;
      }
      return trad > simp ? ["zh-Hant", "zh-TW", "zh-HK", "zh"] : ["zh-Hans", "zh-CN", "zh", "zh-SG"];
    }
    if (/[\u1ea0-\u1ef9\u0102\u0103\u0110\u0111\u01a0\u01a1\u01af\u01b0\u00e2\u00ea\u00f4]/.test(s)) return ["vi"];
    if (/[\u0400-\u04ff]/.test(s)) return ["ru", "uk", "bg", "sr"];
    if (/[\u0370-\u03ff]/.test(s)) return ["el"];
    if (/[\u0e00-\u0e7f]/.test(s)) return ["th"];
    if (/[\u0590-\u05ff]/.test(s)) return ["he"];
    if (/[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff]/.test(s)) return ["ar", "fa", "ur"];
    if (/[\u0900-\u097f]/.test(s)) return ["hi"];
    if (/[\u0980-\u09ff]/.test(s)) return ["bn"];
    if (/[\u0b80-\u0bff]/.test(s)) return ["ta"];
    if (/[\u0c00-\u0c7f]/.test(s)) return ["te"];
    if (/[\u0d00-\u0d7f]/.test(s)) return ["ml"];
    if (/[\u1780-\u17ff]/.test(s)) return ["km"];
    if (/[\u0e80-\u0eff]/.test(s)) return ["lo"];
    if (/[\u1000-\u109f]/.test(s)) return ["my"];
    return [];
  }

  function trackBase(code) {
    return (code || "").toLowerCase().split("-")[0];
  }
  function trackFamily(code) {
    const c = (code || "").toLowerCase();
    if (c === "zh-hant" || c === "zh-tw" || c === "zh-hk" || c === "zh-mo") return "trad";
    if (c === "zh-hans" || c === "zh-cn" || c === "zh-sg") return "simp";
    return "";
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
      if (lines.length && lines[lines.length - 1][1] === text) continue;
      const start = Number(e.tStartMs || 0) / 1000;
      const durMs = Number(e.dDurationMs || 0);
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
      // Model chain: configured primary, then the known-good fallbacks
      // (free-tier capacity 503s are common on individual models).
      const primary = String((opts && opts.parseModel) || "").trim() || "gemini-3.5-flash-lite";
      const chain = [...new Set([primary, "gemini-3.5-flash-lite", "gemma-4-26b-a4b-it"])];
      for (const model of chain) {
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
    _internals: { cleanTrackTitle, cleanArtist, parseLrc, fetchLrclib, pickLine, titlesMismatch, normTitle, titleMatchScore, titleCandidates, artistCandidates, candidatePairs, lrclibPairs, fetchYouTubeCC, loadCaptionTracks, extractCaptionTracks, pickCaptionTrack, parseJson3, harvestPot, detectSongLanguage, lyricsScript, langMismatch, parseArtistTitle, triggerCaptionLoad, restoreCaptionState, fetchLlmParse, llmParseCache, sanitizeApiKey, parseEnhancedLrc, parseLyricsLines, parseLyricsFile, lineProgress, lrclibToResult },
  };
})(globalThis);
