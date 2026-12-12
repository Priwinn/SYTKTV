// SYTKTV Lyrics providers: Musixmatch (guest-token flow, as in Spicetify
// Lyrics Plus forks) with LRCLIB fallback. Mirrors backend/services/*.py.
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

  // Candidate generation for messy YouTube metadata. Music-video titles are
  // often "Artist【Song】Official MV" with the channel being a label, so the
  // cleaned title / channel-name artist pair misses on both providers.
  // Bracket contents (the real song title), the title with brackets removed,
  // and the title prefix (often the real artist) are tried as fallbacks.
  function bracketContents(title) {
    const segs = [];
    const re = /[\[【(（]([^\]】)）]+)[\]】)）]/g;
    let m;
    while ((m = re.exec(title || ""))) {
      const s = m[1].trim();
      if (s) segs.push(s);
    }
    return segs;
  }

  // Bracket segments that are metadata ([official], [original ver.], [HD])
  // are not titles — extracting them as a "core title" candidate produces
  // garbage broad searches whose results can false-match.
  const METADATA_SEGMENT_RES = [/\boriginal\b/, /\bver\.?\b/, /\bteaser\b/, /\btrailer\b/, /\bpreview\b/, /\boficial\b/, /\bvideoclip\b/];
  function isMetadataSegment(s) {
    const low = (s || "").toLowerCase();
    if (METADATA_SEGMENT_RES.some((re) => re.test(low))) return true;
    return AGGRESSIVE_RES.some((re) => { re.lastIndex = 0; return re.test(low); });
  }

  function titleCandidates(title) {
    const cleaned = cleanTrackTitle(title || "");
    const out = [];
    const push = (s) => {
      s = (s || "").trim();
      if (s && !out.includes(s)) out.push(s);
    };
    push(cleaned);
    // Bracket-core: only segments that look like titles (not metadata),
    // at least 2 chars.
    const core = bracketContents(cleaned).filter((s) => s.length >= 2 && !isMetadataSegment(s)).join(" ");
    push(core);
    // Head segment before the first bracket: often the real title in
    // "スパークル [original ver.] -..." style titles.
    push(cleaned.split(/[\[【(（]/)[0]);
    push(cleaned.replace(/[\[【(（][^\]】)）]*[\]】)）]/g, " ").replace(/\s+/g, " "));
    push((title || "").trim());
    return out.slice(0, 4);
  }

  function artistCandidates(meta) {
    const out = [];
    const push = (s) => {
      s = (s || "").trim();
      if (s && !out.includes(s)) out.push(s);
    };
    push(cleanArtist((meta.artist || "").split(",")[0]));
    const t = cleanTrackTitle(meta.title || "");
    const prefix = t.split(/[\[【(（]/)[0].split(/\s+-\s+/)[0].trim();
    if (prefix && prefix !== t) push(prefix);
    return out;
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

  // KM-style aggressive cleanup: strip metadata keywords anywhere in the
  // title, then punctuation -> spaces.
  const AGGRESSIVE_RES = [
    /\bofficial\s+(music\s+)?video\b/gi, /\bofficial\s+audio\b/gi, /\bofficial\b/gi,
    /\bmusic\s+video\b/gi, /\blyric\s+video\b/gi, /\bvisualizer\b/gi, /\blyrics?\b/gi,
    /\baudio\b/gi, /\bvideo\b/gi, /\blive\b/gi, /\bhd\b/gi, /\b4k\b/gi, /\b8k\b/gi,
    /\bperformance\b/gi, /\bacoustic\b/gi, /\bremix\b/gi, /\bremaster(ed)?\b/gi,
    /\bextended\b/gi, /\bexplicit\b/gi, /\bclean\b/gi, /\bradio\s+edit\b/gi,
    /\balbum\s+version\b/gi, /\bsingle\b/gi, /\bmv\b/gi,
    /\boficial\b/gi, /\bvideoclip\b/gi, /\ben\s+vivo\b/gi, /\bletra\b/gi,
  ];
  function aggressiveCleanTitle(title) {
    let t = title || "";
    for (const re of AGGRESSIVE_RES) t = t.replace(re, " ");
    t = t.replace(/[()[\]{}<>"'`~!@#$%^&*+=|\\/:;,._\-（）【】［］｛｝「」『』、。・：；？！]+/g, " ");
    return t.replace(/\s+/g, " ").trim();
  }

  // KM-style native-language variant: when the title contains non-Latin
  // script, drop Latin letters and bracketed segments (e.g.
  // "光良 Michael Wong【童话】" -> "童话").
  function hasNonEnglish(s) {
    return /[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\u0e00-\u0e7f\u0600-\u06ff\u0400-\u04ff\u0900-\u097f\u0980-\u09ff\u0a00-\u0a7f]/.test(s || "");
  }
  function nativeOnlyTitle(title) {
    if (!hasNonEnglish(title)) return "";
    let t = (title || "").replace(/[a-zA-Z]/g, "");
    // Keep bracket contents (they often hold the song title), drop the
    // bracket characters themselves.
    t = t.replace(/[\[【(（]/g, " ").replace(/[\]】)）]/g, " ");
    return t.replace(/\s+/g, " ").trim();
  }

  // LRCLIB pair shortlist (<=7), search-only (KM-style; /get exact-match
  // almost never hits YouTube titles): cleaned pair, bracket-core variants,
  // no-artist fallbacks, native-only and aggressive-clean variants. Kept
  // short + spaced out because LRCLIB rate-limits bursts (429).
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
    add(titles[0], a0);
    if (titles[1]) add(titles[1], a0);
    if (titles[1]) add(titles[1], "");
    add(titles[0], "");
    const native = nativeOnlyTitle(meta.title || "");
    if (native) add(native, a0);
    const aggressive = aggressiveCleanTitle(meta.title || "");
    if (aggressive && aggressive !== titles[0]) add(aggressive, a0);
    if (native) add(native, "");
    return pairs.slice(0, 7);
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

  // chrome.storage.local with in-memory fallback (also used under Node tests)
  const memoryStore = {};
  function storageGet(key) {
    return new Promise((resolve) => {
      if (global.chrome && global.chrome.storage && global.chrome.storage.local) {
        global.chrome.storage.local.get([key], (res) => resolve(res ? res[key] : undefined));
      } else {
        resolve(memoryStore[key]);
      }
    });
  }
  function storageSet(key, value) {
    memoryStore[key] = value;
    if (global.chrome && global.chrome.storage && global.chrome.storage.local) {
      global.chrome.storage.local.set({ [key]: value });
    }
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

  // ---- Musixmatch ----
  const MXM_TOKEN_URL = "https://apic-desktop.musixmatch.com/ws/1.1/token.get?app_id=web-desktop-app-v1.0";
  const MXM_MACRO_URL =
    "https://apic-desktop.musixmatch.com/ws/1.1/macro.subtitles.get?format=json" +
    "&namespace=lyrics_richsynched&subtitle_format=mxm&app_id=web-desktop-app-v1.0&";
  let mxmToken = null;
  let mxmLastMint = 0;
  let mxmFailures = 0;
  let mxmDisabledUntil = 0;

  async function mintToken(force) {
    if (mxmToken && !force) return mxmToken;
    if (!mxmToken) {
      const saved = await storageGet("mxmToken");
      if (saved && saved.token) {
        mxmToken = saved.token;
        mxmLastMint = saved.at || 0;
        if (!force) return mxmToken;
      }
    }
    try {
      const data = await fetchJson(MXM_TOKEN_URL);
      const token = data && data.message && data.message.body && data.message.body.user_token;
      if (token) {
        mxmToken = token;
        mxmLastMint = Date.now();
        storageSet("mxmToken", { token, at: mxmLastMint });
        return token;
      }
    } catch (e) { /* fall through */ }
    return mxmToken;
  }

  async function macroCall(title, artist, duration, token) {
    const params = new URLSearchParams({
      q_artist: artist,
      q_artists: artist,
      q_track: title,
      usertoken: token,
      part: "track_lyrics_translation_status",
    });
    if (duration) {
      params.set("q_duration", String(Math.round(duration)));
      params.set("f_subtitle_length", String(Math.floor(duration)));
    }
    try {
      return await fetchJson(MXM_MACRO_URL + params.toString());
    } catch (e) {
      return null;
    }
  }

  function parseMacro(data, expectedTitle) {
    const calls = (((data || {}).message || {}).body || {}).macro_calls || {};
    const matcher = (calls["matcher.track.get"] || {}).message || {};
    const code = matcher.header && matcher.header.status_code;
    if (code === 401) return { status: "unauthorized" };
    if (code !== 200) return { status: "miss" };
    const track = (matcher.body || {}).track || {};
    // Reject fuzzy mismatches. NOTE: tokenizing on [a-z0-9] yields an empty
    // set for pure-CJK titles, silently disabling this guard — compare
    // Unicode-normalized strings instead (see titlesMismatch).
    if (titlesMismatch(expectedTitle, track.track_name || "")) {
      return { status: "miss" };
    }
    const lyricsSys = ((calls["track.lyrics.get"] || {}).message || {}).body || {};
    if (track.restricted || (lyricsSys.lyrics || {}).restricted) return { status: "restricted" };
    if (track.instrumental) {
      return { status: "ok", result: { synced: true, lines: [[0, "♪ Instrumental ♪"]], source: "musixmatch" } };
    }
    if (track.has_subtitles) {
      const subList = (((calls["track.subtitles.get"] || {}).message || {}).body || {}).subtitle_list || [];
      if (subList.length) {
        const bodyText = (subList[0].subtitle || {}).subtitle_body || "";
        let lines = [];
        try {
          const raw = JSON.parse(bodyText);
          lines = raw.map((ln) => [parseFloat(ln.time.total), ln.text || "♪"]);
        } catch (e) {
          lines = parseLyricsLines(bodyText);
        }
        if (lines.length) return { status: "ok", result: { synced: true, lines, source: "musixmatch" } };
      }
    }
    if (track.has_lyrics || track.has_lyrics_crowd) {
      const bodyText = ((lyricsSys.lyrics || {}).lyrics_body || "").trim();
      if (bodyText) {
        const lines = bodyText.split("\n").filter((l) => l.trim()).map((l) => [null, l.trim()]);
        return { status: "ok", result: { synced: false, lines, source: "musixmatch" } };
      }
    }
    return { status: "miss" };
  }

  async function fetchMusixmatch(meta) {
    if (Date.now() < mxmDisabledUntil) return null;
    let token = await mintToken(false);
    if (!token) { recordMxmFailure(); return null; }
    const attempts = candidatePairs(meta, false).slice(0, 6);
    for (const [title, artist] of attempts) {
      let parsed = parseMacro(await macroCall(title, artist, meta.duration, token), title);
      if (parsed.status === "unauthorized") {
        token = await mintToken(true);
        if (!token) break;
        parsed = parseMacro(await macroCall(title, artist, meta.duration, token), title);
      }
      if (parsed.status === "ok") {
        mxmFailures = 0;
        return parsed.result;
      }
      if (parsed.status === "restricted") break;
    }
    recordMxmFailure();
    return null;
  }

  function recordMxmFailure() {
    mxmFailures += 1;
    if (mxmFailures >= 3) {
      mxmDisabledUntil = Date.now() + 5 * 60 * 1000;
      mxmFailures = 0;
    }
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
    let best = null;
    // Fallback rank: synced > title match > closest duration (duration
    // alone lets wrong short clips beat the correct full song on
    // trailers/edits whose length differs from the album cut).
    const keyOf = (x) => [x.res.synced ? 0 : 1, x.miss ? 1 : 0, x.diff == null ? 9999 : x.diff];
    const keyLess = (a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2];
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
            const wait = Math.min(15000, Math.max(1000, (e.retryAfterMs || 1000) * 1.3));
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
          miss: titlesMismatch(title, r.trackName || ""),
        });
      }
      const accept = ranked
        .filter((x) => x.res.synced && !x.miss && (x.diff == null || x.diff <= 10))
        .sort((a, b) => (a.diff == null ? 1e9 : a.diff) - (b.diff == null ? 1e9 : b.diff))[0];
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

  function harvestPot() {
    try {
      const entries = global.performance && performance.getEntriesByType ? performance.getEntriesByType("resource") : [];
      for (let i = entries.length - 1; i >= 0; i--) {
        const name = entries[i].name || "";
        if (name.includes("/api/timedtext") && name.includes("&pot=")) {
          const m = name.match(/[?&]pot=([^&]+)/);
          if (m) return decodeURIComponent(m[1]);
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

  async function fetchYouTubeCC(meta, mode) {
    if (!meta || !meta.videoId) return null;
    const tracks = await loadCaptionTracks(meta.videoId);
    const songPrefs = detectSongLanguage((meta.title || "") + " " + (meta.artist || ""));
    const track = pickCaptionTrack(tracks, songPrefs, mode || "any");
    if (!track || !track.baseUrl) return null;
    // Manual mode is first-priority, so it must match the detected song
    // language (when detected) — a wrong-language manual track must not
    // preempt Musixmatch/LRCLIB or the song-language ASR track.
    if ((mode || "any") === "manual" && songPrefs.length) {
      const bases = songPrefs.map(trackBase);
      if (!bases.includes(trackBase(track.languageCode))) return null;
    }
    const sep = track.baseUrl.includes("?") ? "&" : "?";
    // Retry budget: manual mode runs first in Auto, so keep its worst-case
    // wait short (~2.7s of delays) before falling through to providers;
    // any/ASR mode is already last resort and can wait longer for a token.
    const delays = (mode || "any") === "manual" ? [900, 1800] : [1500, 1500, 1500];
    for (let attempt = 0; attempt <= delays.length; attempt++) {
      const pot = harvestPot();
      let url = track.baseUrl + sep + "fmt=json3";
      if (pot) url += "&potc=1&pot=" + encodeURIComponent(pot) + "&xorb=2&xobt=3&xovt=3&cbr=Chrome&c=WEB&cplayer=UNIPLAYER";
      try {
        const resp = await fetch(url);
        if (resp.ok) {
          const lines = parseJson3(await resp.json());
          if (lines.length) return { synced: true, lines, source: "youtube-cc" };
        }
      } catch (e) { /* retry while waiting for a PO-token entry */ }
      if (attempt < delays.length) await new Promise((r) => setTimeout(r, delays[attempt]));
    }
    return null;
  }

  // Optional AI title parse (Google AI Studio/Gemini). Two transports:
  // direct (user's API key stored in extension settings -> Google API,
  // works without the SYTKTV app running) or via a proxy endpoint
  // (default: the SYTKTV app's local bridge, key stays in .env).
  // Returns {artist, title} or null; any failure silently falls back to
  // the heuristic candidates. The result is used as an extra candidate
  // pair, never trusted blindly — downstream validation applies.
  const LLM_PARSE_PROMPT = [
    "You extract the song artist and title from a YouTube music video.",
    "Reply with ONLY a JSON object, no other text:",
    '{"artist": "...", "title": "..."}',
    "Rules:",
    "- artist: the performing artist/band (not the record label/channel if that differs)",
    "- title: the song title only, without 'Official Video', 'MV', brackets, feat. credits, or album info",
    "- preserve the original language/script of the title",
    "- if you cannot tell, make your best guess from context",
  ].join("\n");

  function sanitizeApiKey(k) {
    let v = String(k || "").trim();
    while (v.length >= 2 && ((v.startsWith('"') && v.endsWith('"')) || (v.startsWith("'") && v.endsWith("'")))) {
      v = v.slice(1, -1).trim();
    }
    return v;
  }

  async function fetchLlmParse(meta, opts) {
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
      const result = { artist: String((parsed && parsed.artist) || "").trim(), title };
      console.info("[sytktv-llm] parsed:", result);
      return result;
    }

    if (apiKey) {
      const model = String((opts && opts.parseModel) || "").trim() || "gemma-4-26b-a4b-it";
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
    const pref = ["auto", "musixmatch", "lrclib", "cc", "off"].includes(sourcePref) ? sourcePref : "auto";
    if (pref === "off") return null;
    if (pref === "cc") return fetchYouTubeCC(meta, "any");
    if (opts && (opts.parseEndpoint || opts.geminiApiKey) && !meta.llmParsed) {
      try {
        meta.llmParsed = await fetchLlmParse(meta, opts);
      } catch (e) { /* proxy unreachable — heuristics still apply */ }
    }
    if (pref === "lrclib") return fetchLrclib(meta);
    if (pref === "auto") {
      // Manual CC first: captions belong to this exact video (perfect
      // sync), language detected from the title. ASR captions are last
      // resort (below Musixmatch/LRCLIB) — see bottom of this function.
      const cc = await fetchYouTubeCC(meta, "manual");
      if (cc) return cc;
    }
    let mxm = null;
    try {
      mxm = await fetchMusixmatch(meta);
    } catch (e) { /* fall through */ }
    if (mxm || pref === "musixmatch") return mxm;
    const lrc = await fetchLrclib(meta);
    if (lrc && !lrc.lowConfidence) return lrc;
    // Only auto falls through to here (other prefs returned above). A
    // title-mismatched LRCLIB fallback is likely the wrong song — the
    // video's own ASR captions (right words) beat it; otherwise ASR is
    // the last resort when nothing else matched.
    const ccAny = await fetchYouTubeCC(meta, "any");
    return ccAny || lrc;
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
      // CC events carry end times ([start, text, end]): match YouTube's
      // display windows — blank before the first event and during gaps
      // longer than 0.8s (short gaps hold, avoiding flicker). Sources
      // without end times (LRCLIB/Musixmatch) keep hold-until-next-line.
      if (idx < 0) {
        if (lines[0][2] != null) return [];
        idx = 0;
      } else if (lines[idx][2] != null && pos > lines[idx][2]) {
        const nextStart = idx + 1 < lines.length ? lines[idx + 1][0] : Infinity;
        if (nextStart - pos > 0.8) return [];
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
    _internals: { cleanTrackTitle, cleanArtist, parseLrc, fetchMusixmatch, fetchLrclib, pickLine, parseMacro, titlesMismatch, normTitle, bracketContents, titleCandidates, artistCandidates, candidatePairs, lrclibPairs, aggressiveCleanTitle, nativeOnlyTitle, hasNonEnglish, fetchYouTubeCC, extractCaptionTracks, pickCaptionTrack, parseJson3, harvestPot, detectSongLanguage, fetchLlmParse, sanitizeApiKey, parseEnhancedLrc, parseLyricsLines, parseLyricsFile, lineProgress, lrclibToResult },
  };
})(globalThis);
