// SYTKTV Lyrics diarization helpers: speaker-label normalization, gender
// guesses, speaker palettes and overlap detection shared by the Gemini
// correction pipeline and the overlay renderer.
(function (global) {
  "use strict";
  const S = global.__sytktvLyricsParts || (global.__sytktvLyricsParts = {});

  const MALE_ALIASES = new Set([
    "male", "m", "man", "boy", "masculine", "male voice",
    "\u7537", "\u7537\u6027", "masculino", "masculin", "m\u00e4nnlich",
  ]);
  const FEMALE_ALIASES = new Set([
    "female", "f", "woman", "girl", "feminine", "female voice",
    "\u5973", "\u5973\u6027", "femenino", "f\u00e9minin", "weiblich",
  ]);

  // Distinct high-contrast themes mirroring src/backend/lyrics/render/speakers.py.
  // Index 0 blue (male-default / primary 1), 1 red (female-default / primary 2).
  const PALETTE = [
    ["#E8F4FF", "#5AA9FF", "#0B4C8C"],
    ["#FFE8E8", "#FF5252", "#7A1010"],
    ["#E9FFEF", "#55D97A", "#0F6B36"],
    ["#FFF5D9", "#FFC857", "#805400"],
    ["#F2EBFF", "#B38BFF", "#4B288C"],
    ["#E6FFFB", "#3ADBCB", "#0B6B60"],
    ["#FFF0E0", "#FF9F43", "#8A4500"],
    ["#F4FFE0", "#A6DB3F", "#4A6B00"],
  ];

  function hexRgba(hex, alpha) {
    const value = String(hex || "").replace(/^#/, "");
    if (!/^[0-9a-fA-F]{6}$/.test(value)) return "rgba(0,0,0," + alpha + ")";
    const r = parseInt(value.slice(0, 2), 16);
    const g = parseInt(value.slice(2, 4), 16);
    const b = parseInt(value.slice(4, 6), 16);
    return "rgba(" + r + "," + g + "," + b + "," + alpha + ")";
  }

  function makeTheme(base, highlight, border) {
    return {
      base: base,
      highlight: highlight,
      border: border,
      glow: hexRgba(highlight, 0.65),
    };
  }

  const THEMES = PALETTE.map(([base, highlight, border]) => makeTheme(base, highlight, border));

  function cleanSpeaker(value) {
    if (value === undefined || value === null) return "";
    return String(value).trim();
  }

  function cleanSpeakerGender(value) {
    const text = cleanSpeaker(value).toLowerCase();
    if (!text) return "";
    if (MALE_ALIASES.has(text)) return "male";
    if (FEMALE_ALIASES.has(text)) return "female";
    return "";
  }

  function wordSpeaker(item) {
    if (!item || typeof item !== "object") return "";
    return cleanSpeaker(item.speaker);
  }

  function lineWords(line) {
    if (!line) return [];
    if (Array.isArray(line)) return Array.isArray(line[3]) ? line[3] : [];
    return Array.isArray(line.words) ? line.words : [];
  }

  function lineText(line) {
    if (!line) return "";
    if (Array.isArray(line)) return String(line[1] || "");
    return String(line.text || "");
  }

  // Backend diarization.line_speaker: line-level label, else the first
  // labelled word (not uniform-only — mixed lines still get a base theme).
  function lineSpeaker(line) {
    if (!line) return "";
    let label = "";
    if (Array.isArray(line)) {
      const meta = line[4];
      label = meta && typeof meta === "object" ? cleanSpeaker(meta.speaker) : "";
    } else {
      label = cleanSpeaker(line.speaker);
    }
    if (label) return label;
    for (const word of lineWords(line)) {
      label = wordSpeaker(word);
      if (label) return label;
    }
    return "";
  }

  function lineSpeakerGender(line) {
    if (!line) return "";
    if (Array.isArray(line)) {
      const meta = line[4];
      return meta && typeof meta === "object" ? cleanSpeakerGender(meta.speaker_gender) : "";
    }
    return cleanSpeakerGender(line.speaker_gender);
  }

  function uniformSpeaker(items) {
    const labels = [];
    for (const item of items || []) {
      const label = wordSpeaker(item);
      if (label && !labels.includes(label)) labels.push(label);
    }
    return labels.length === 1 ? labels[0] : "";
  }

  function collectSpeakers(lines) {
    const labels = [];
    for (const line of lines || []) {
      if (!line) continue;
      const candidates = [];
      if (Array.isArray(line)) {
        const meta = line[4];
        if (meta && typeof meta === "object") candidates.push(meta.speaker);
      } else {
        candidates.push(line.speaker);
      }
      for (const w of lineWords(line)) {
        if (w && typeof w === "object") candidates.push(w.speaker);
      }
      for (const candidate of candidates) {
        const label = cleanSpeaker(candidate);
        if (label && !labels.includes(label)) labels.push(label);
      }
    }
    return labels;
  }

  function collectSpeakerGenders(lines) {
    const genders = {};
    for (const line of lines || []) {
      if (!line) continue;
      const words = lineWords(line);
      let explicitSpeaker = "";
      if (Array.isArray(line)) {
        const meta = line[4];
        explicitSpeaker = meta && typeof meta === "object" ? cleanSpeaker(meta.speaker) : "";
      } else {
        explicitSpeaker = cleanSpeaker(line.speaker);
      }
      const lineLabel = explicitSpeaker || uniformSpeaker(words);
      const lineGender = lineSpeakerGender(line);
      if (lineLabel && lineGender && !genders[lineLabel]) genders[lineLabel] = lineGender;
      for (const word of words) {
        if (!word || typeof word !== "object") continue;
        const label = wordSpeaker(word);
        const gender = cleanSpeakerGender(word.speaker_gender);
        if (label && gender && !genders[label]) genders[label] = gender;
      }
    }
    return genders;
  }

  function knownSpeakersFromWords(words) {
    const labels = [];
    for (const word of words || []) {
      const label = wordSpeaker(word);
      if (label && !labels.includes(label)) labels.push(label);
    }
    return labels;
  }

  function canonicalSpeaker(value, known) {
    const label = cleanSpeaker(value);
    if (!label) return "";
    const knownList = Array.from(known || []);
    if (knownList.includes(label)) return label;
    const low = label.toLowerCase();
    for (const candidate of knownList) {
      const clean = cleanSpeaker(candidate);
      if (clean && clean.toLowerCase() === low) return clean;
    }
    return "";
  }

  function speakerFromSpan(origWords, startIdx, endIdx) {
    if (!origWords || startIdx === undefined || startIdx === null) return "";
    const lo = Math.max(0, Math.floor(Number(startIdx) || 0));
    const hi = Math.min(
      origWords.length - 1,
      endIdx === undefined || endIdx === null ? lo : Math.floor(Number(endIdx) || 0)
    );
    if (hi < lo) return "";
    const counts = {};
    const first = {};
    for (let idx = lo; idx <= hi; idx++) {
      const label = wordSpeaker(origWords[idx]);
      if (!label) continue;
      counts[label] = (counts[label] || 0) + 1;
      if (!(label in first)) first[label] = idx;
    }
    const labels = Object.keys(counts);
    if (!labels.length) return "";
    let best = labels[0];
    for (const label of labels) {
      if (counts[label] > counts[best] ||
          (counts[label] === counts[best] && first[label] < first[best])) {
        best = label;
      }
    }
    return best;
  }

  // Fill empty speaker slots in-place from line fallbacks then nearest
  // labelled neighbour inside the same line span, then globally.
  function fillMissingSpeakers(speakers, lineSpans, lineSpeakers) {
    const n = speakers.length;
    const spans = Array.from(lineSpans || []);
    const fallbacks = Array.from(lineSpeakers || []);
    for (let li = 0; li < spans.length; li++) {
      if (li >= fallbacks.length) break;
      const span = spans[li];
      const fallback = cleanSpeaker(fallbacks[li]);
      if (!fallback) continue;
      const a = Math.max(0, Math.floor(Number(span[0]) || 0));
      const b = Math.min(n, Math.floor(Number(span[1]) || 0));
      for (let idx = a; idx < b; idx++) {
        if (!speakers[idx]) speakers[idx] = fallback;
      }
    }
    for (const span of spans) {
      const a = Math.max(0, Math.floor(Number(span[0]) || 0));
      const b = Math.min(n, Math.floor(Number(span[1]) || 0));
      let last = "";
      for (let idx = a; idx < b; idx++) {
        if (speakers[idx]) last = speakers[idx];
        else if (last) speakers[idx] = last;
      }
      let nxt = "";
      for (let idx = b - 1; idx >= a; idx--) {
        if (speakers[idx]) nxt = speakers[idx];
        else if (nxt) speakers[idx] = nxt;
      }
    }
    let last = "";
    for (let idx = 0; idx < n; idx++) {
      if (speakers[idx]) last = speakers[idx];
      else if (last) speakers[idx] = last;
    }
    let nxt = "";
    for (let idx = n - 1; idx >= 0; idx--) {
      if (speakers[idx]) nxt = speakers[idx];
      else if (nxt) speakers[idx] = nxt;
    }
    return speakers;
  }

  function speakerUsage(lines) {
    const stats = {};
    for (const line of lines || []) {
      if (!line) continue;
      const label = lineSpeaker(line);
      if (!label) continue;
      let text = lineText(line);
      if (!text.trim()) {
        text = lineWords(line).map((w) => String((w && w.text) || "")).join(" ");
      }
      const chars = text.replace(/\s+/g, "").length;
      const cur = stats[label] || [0, 0];
      stats[label] = [cur[0] + 1, cur[1] + chars];
    }
    return stats;
  }

  function rankSpeakerLabels(labels, usage) {
    const rank = (label) => {
      const [lineCount, charCount] = usage[label] || [0, 0];
      const match = String(label).match(/(\d+)\s*$/);
      const num = match ? parseInt(match[1], 10) : 1e9;
      return [-lineCount, -charCount, num, String(label).toLowerCase()];
    };
    return [...labels].sort((a, b) => {
      const ka = rank(a);
      const kb = rank(b);
      for (let i = 0; i < ka.length; i++) {
        if (ka[i] < kb[i]) return -1;
        if (ka[i] > kb[i]) return 1;
      }
      return 0;
    });
  }

  // Map speaker labels to gender-aware palettes. Male guesses get blue,
  // female guesses red; main speakers by lyric usage receive the primary
  // blue/red roles first; extra speakers use the remaining palette colours.
  function buildSpeakerThemes(lines) {
    const labels = collectSpeakers(lines);
    if (!labels.length) return {};
    const genderMap = collectSpeakerGenders(lines);
    const genderFor = (label) => {
      if (genderMap[label]) return genderMap[label];
      const low = label.toLowerCase();
      for (const name of Object.keys(genderMap)) {
        if (name.toLowerCase() === low) return genderMap[name];
      }
      return "";
    };
    const ranked = rankSpeakerLabels(labels, speakerUsage(lines));
    const assigned = {};
    let remaining = [...ranked];
    const males = ranked.filter((label) => genderFor(label) === "male");
    const females = ranked.filter((label) => genderFor(label) === "female");
    if (males.length) {
      assigned[males[0]] = 0;
      remaining = remaining.filter((label) => label !== males[0]);
    }
    if (females.length && remaining.includes(females[0])) {
      assigned[females[0]] = 1;
      remaining = remaining.filter((label) => label !== females[0]);
    }
    const used = new Set(Object.values(assigned));
    if (!used.has(0) && remaining.length) {
      assigned[remaining.shift()] = 0;
      used.add(0);
    }
    if (!used.has(1) && remaining.length) {
      assigned[remaining.shift()] = 1;
      used.add(1);
    }
    let extraIdx = 2;
    for (const label of remaining) {
      assigned[label] = extraIdx % THEMES.length;
      extraIdx++;
    }
    const themes = {};
    for (const label of Object.keys(assigned)) themes[label] = THEMES[assigned[label]];
    return themes;
  }

  function speakerTheme(themes, label) {
    if (!themes) return null;
    const key = cleanSpeaker(label);
    if (!key) return null;
    if (themes[key]) return themes[key];
    const low = key.toLowerCase();
    for (const name of Object.keys(themes)) {
      if (name.toLowerCase() === low) return themes[name];
    }
    return null;
  }

  function speakerAtTime(line, t, fallback) {
    const words = lineWords(line);
    let bestSpeaker = "";
    let bestDist = null;
    let firstSpeaker = "";
    for (const word of words) {
      const label = wordSpeaker(word);
      if (!label) continue;
      if (!firstSpeaker) firstSpeaker = label;
      const start = Number(word.t !== undefined ? word.t : word.start);
      const end = Number(word.end);
      if (!Number.isFinite(start) || !Number.isFinite(end)) continue;
      if (start <= t && t <= end) return label;
      const dist = t < start ? start - t : t - end;
      if (bestDist === null || dist < bestDist) {
        bestDist = dist;
        bestSpeaker = label;
      }
    }
    return bestSpeaker || cleanSpeaker(fallback) || lineSpeaker(line) || firstSpeaker;
  }

  function lineStart(line) {
    if (!line) return 0;
    const value = Array.isArray(line) ? line[0] : line.start;
    const num = Number(value);
    return Number.isFinite(num) ? num : 0;
  }

  function lineEnd(line) {
    if (!line) return null;
    const value = Array.isArray(line) ? line[2] : line.end;
    if (value === undefined || value === null) return null;
    const num = Number(value);
    return Number.isFinite(num) ? num : null;
  }

  function lineOwnEnd(line, nextStart) {
    const start = lineStart(line);
    let end = lineEnd(line);
    if (end === null) end = 0;
    let lastWordEnd = null;
    for (const word of lineWords(line)) {
      if (!word || typeof word !== "object") continue;
      const wordEnd = Number(word.end);
      if (!Number.isFinite(wordEnd)) continue;
      if (lastWordEnd === null || wordEnd > lastWordEnd) lastWordEnd = wordEnd;
    }
    if (lastWordEnd !== null) {
      if (end > lastWordEnd + 4.0) end = lastWordEnd + 4.0;
      end = Math.max(end, lastWordEnd);
    } else if (!(end > start) && nextStart !== null && nextStart !== undefined) {
      const next = Number(nextStart);
      if (Number.isFinite(next)) end = next;
    }
    return Math.max(end, start + 0.5);
  }

  // Mirror of backend overlap_cluster_layout's cluster detection: returns
  // each line's natural display end and a cluster id per line (-1 when the
  // line does not overlap any other line).
  function overlapInfo(lines, eps) {
    const threshold = eps === undefined ? 0.02 : eps;
    const n = (lines || []).length;
    const starts = lines.map(lineStart);
    const ownEnds = lines.map((line, idx) =>
      lineOwnEnd(line, idx + 1 < n ? starts[idx + 1] : null)
    );
    const clusterOf = new Array(n).fill(-1);
    let clusterId = 0;
    let i = 0;
    while (i < n) {
      let maxEnd = ownEnds[i];
      let j = i;
      while (j + 1 < n) {
        const nxtStart = starts[j + 1];
        if (nxtStart < maxEnd - threshold) {
          j++;
          if (ownEnds[j] > maxEnd) maxEnd = ownEnds[j];
        } else {
          break;
        }
      }
      if (j > i) {
        for (let k = i; k <= j; k++) clusterOf[k] = clusterId;
        clusterId++;
      }
      i = j + 1;
    }
    return { ownEnds, clusterOf };
  }

  global.SYTKTVSpeakers = {
    cleanSpeaker,
    cleanSpeakerGender,
    wordSpeaker,
    lineWords,
    lineText,
    lineSpeaker,
    lineSpeakerGender,
    uniformSpeaker,
    collectSpeakers,
    collectSpeakerGenders,
    knownSpeakersFromWords,
    canonicalSpeaker,
    speakerFromSpan,
    fillMissingSpeakers,
    buildSpeakerThemes,
    speakerTheme,
    speakerAtTime,
    lineStart,
    lineEnd,
    lineOwnEnd,
    overlapInfo,
  };

  Object.assign(S, {
    cleanSpeaker,
    cleanSpeakerGender,
    wordSpeaker,
    lineSpeaker,
    uniformSpeaker,
    knownSpeakersFromWords,
    canonicalSpeaker,
    speakerFromSpan,
    fillMissingSpeakers,
    buildSpeakerThemes,
    speakerTheme,
    lineOwnEnd,
    overlapInfo,
  });
})(globalThis);
