// SYTKTV Lyrics text/parsing helpers: title cleaning and candidate pairs,
// script/language detection, title matching, and LRC/lyricsfile parsing.
(function (global) {
  "use strict";
  const S = global.__sytktvLyricsParts || (global.__sytktvLyricsParts = {});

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
      const m = t.match(sep);
      if (m) {
        const left = t.slice(0, m.index).trim();
        const right = t.slice(m.index + m[0].length).trim();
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

  const LRC_LEAD_RE = /^(?:\[\d+:\d+(?:\.\d+)?\]\s*)+/;
  const LRC_TIME_RE = /\[(\d+):(\d+(?:\.\d+)?)\]/g;
  const WORD_TAG_RE = /<(\d+):(\d+(?:\.\d+)?)>/g;

  // [time, firstTimeOfSourceLine, rest] rows sorted by time. A compressed
  // line ("[00:10.00][00:40.00]chorus") yields one row per timestamp;
  // [ti:]/[ar:]/[offset:] tags are skipped ([offset:] is not applied, here
  // or in the Python backend).
  function lrcRows(text) {
    const rows = [];
    for (const raw of (text || "").split(/\r?\n/)) {
      const line = raw.trim();
      const lead = line.match(LRC_LEAD_RE);
      if (!lead) continue;
      const times = Array.from(lead[0].matchAll(LRC_TIME_RE), (m) => parseInt(m[1], 10) * 60 + parseFloat(m[2]));
      const rest = line.slice(lead[0].length).trim();
      for (const t of times) rows.push([t, times[0], rest]);
    }
    return rows.sort((a, b) => a[0] - b[0]);
  }

  function isBlankRest(rest) {
    return !rest.replace(WORD_TAG_RE, "").trim();
  }

  // A blank timed line is an end marker (instrumental break): it gives the
  // line before it an end time and is not a line of its own.
  function endPrevious(lines, t) {
    const prev = lines[lines.length - 1];
    if (prev && prev[2] == null && t > prev[0]) prev[2] = t;
  }

  // Enhanced LRC with inline word tags: [00:12.00]<00:12.00>word1 <00:12.50>word2
  // Returns lines [start, text, end|null, words] when any tags are present,
  // else null (caller falls back to plain parseLrc).
  function parseEnhancedLrc(text) {
    const lines = [];
    let sawWords = false;
    for (const [t, first, rest] of lrcRows(text)) {
      const shift = t - first; // repeated (compressed) lines move their words too
      const tags = Array.from(rest.matchAll(WORD_TAG_RE), (m) => ({
        at: m.index, end: m.index + m[0].length, t: parseInt(m[1], 10) * 60 + parseFloat(m[2]) + shift,
      }));
      if (tags.length) sawWords = true;
      if (isBlankRest(rest)) {
        endPrevious(lines, t);
        continue;
      }
      if (!tags.length) {
        lines.push([t, rest]);
        continue;
      }
      const words = tags.map((tag, i) => ({
        t: tag.t,
        end: i + 1 < tags.length ? tags[i + 1].t : null,
        text: rest.slice(tag.end, i + 1 < tags.length ? tags[i + 1].at : rest.length),
      })).filter((w) => w.text.trim());
      lines.push([t, rest.replace(WORD_TAG_RE, "").trim(), null, words]);
    }
    if (!sawWords) return null;
    fillWordEnds(lines);
    return lines;
  }

  // Give each line's last word an end: the line end, else the next line's
  // start, else one second.
  function fillWordEnds(lines) {
    for (let i = 0; i < lines.length; i++) {
      const w = lines[i][3];
      if (!w) continue;
      const bound = lines[i][2] != null ? lines[i][2] : (i + 1 < lines.length ? lines[i + 1][0] : null);
      for (let j = 0; j < w.length; j++) {
        if (w[j].end == null) w[j].end = j + 1 < w.length ? w[j + 1].t : (bound != null ? bound : w[j].t + 1);
      }
    }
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
    const parsed = [];
    let cur = null;
    let inWords = false;
    for (const raw of text.split(/\r?\n/)) {
      let m;
      if ((m = raw.match(/^- text:\s?(.*)$/))) {
        cur = [0, unq(m[1]), null, []];
        parsed.push(cur);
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
    const lines = [];
    for (const line of parsed) {
      line[1] = line[1].trim();
      line[3] = line[3].filter((w) => w.text.trim());
      if (line[1] || line[3].length) lines.push(line);
      else endPrevious(lines, line[0]);
    }
    if (!lines.length) return null;
    fillWordEnds(lines);
    return lines.map((line) => {
      if (line[3].length) return line;
      return line[2] != null ? [line[0], line[1], line[2]] : [line[0], line[1]];
    });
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
    for (const [t, , rest] of lrcRows(text)) {
      if (isBlankRest(rest)) endPrevious(lines, t);
      else lines.push([t, rest]);
    }
    return lines;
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

  Object.assign(S, {
    cleanTrackTitle, cleanArtist, normTitle, parseArtistTitle,
    titleCandidates, artistCandidates, candidatePairs, lrclibPairs,
    lyricsScript, langMismatch, titleMatchScore, titlesMismatch,
    parseEnhancedLrc, parseLyricsLines, parseLyricsFile, lineProgress, parseLrc,
    detectSongLanguage, trackBase, trackFamily,
  });
})(globalThis);
