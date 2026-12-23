// SYTKTV Gemini LLM-corrected transcript timestamp alignment: phonetic/fuzzy
// token alignment onto original ASR word timestamps with speaker inheritance
// (port of backend/lyrics/asr_alignment.py _align_tokens_to_words).
(function (global) {
  "use strict";
  const S = global.__sytktvLyricsParts || (global.__sytktvLyricsParts = {});
  const Speakers = global.SYTKTVSpeakers || {};
  const { speakerFromSpan, fillMissingSpeakers } = Speakers;
  const Text = global.SYTKTVGeminiText || {};
  const { round3, alignKeys, fuzzyAlignReplaceBlock, lcsMatches } = Text;

  function alignTokensToWords(tokens, origWords, base, options) {
    options = options || {};
    const duration = options.duration;
    const origList = origWords || [];
    if (!tokens || !tokens.length) {
      return { words: [], end: 0 };
    }
    const origTexts = origList.map((w) => String((w && w.text) || ""));
    const corrKeys = alignKeys(tokens, base);
    const origKeys = alignKeys(origTexts, base);

    const mapping = new Array(tokens.length).fill(null);
    const matches = lcsMatches(corrKeys, origKeys);
    let prevI = -1;
    let prevJ = -1;
    for (const [mi, mj] of matches) {
      if (mi - prevI > 1 && mj - prevJ > 1) {
        fuzzyAlignReplaceBlock(corrKeys, origKeys, prevI + 1, mi, prevJ + 1, mj, mapping);
      }
      mapping[mi] = [mj, mj];
      prevI = mi;
      prevJ = mj;
    }

    let lastOrigIdx = -1;
    for (const mItem of mapping) {
      if (mItem && mItem[1] < origList.length && mItem[1] > lastOrigIdx) {
        lastOrigIdx = mItem[1];
      }
    }

    const times = new Array(tokens.length).fill(null);
    for (let i = 0; i < mapping.length; i++) {
      const mItem = mapping[i];
      if (!mItem) continue;
      const oi0 = mItem[0];
      const oi1 = mItem[1];
      if (oi0 >= origList.length || oi1 >= origList.length) continue;
      let st = Number((origList[oi0] || {}).start);
      let en = Number((origList[oi1] || {}).end);
      if (!Number.isFinite(st) || !Number.isFinite(en)) continue;
      if (!Number.isFinite(en)) en = st;
      if (en < st) { const t = st; st = en; en = t; }
      if (mItem.length === 4) {
        const [, , off, kc] = mItem;
        const span = Math.max(0.02, en - st);
        const step = span / kc;
        times[i] = [st + off * step, st + (off + 1) * step];
      } else {
        times[i] = [st, en];
      }
    }

    let lineSpans = options.lineSpans;
    if (!lineSpans) {
      const ls = origList.length ? Number(origList[0].start) || 0 : 0;
      const le = origList.length ? Number(origList[origList.length - 1].end) || 0 : 0;
      lineSpans = [[0, tokens.length, ls, le]];
    }

    const prevTime = (idx, which) => {
      for (let k = idx - 1; k >= 0; k--) {
        if (times[k]) return times[k][which === "end" ? 1 : 0];
      }
      return null;
    };
    const nextTime = (idx, which) => {
      for (let k = idx; k < times.length; k++) {
        if (times[k]) return times[k][which === "start" ? 0 : 1];
      }
      return null;
    };

    const matchedDurs = [];
    const matchedLens = [];
    for (let idx = 0; idx < times.length; idx++) {
      const tp = times[idx];
      if (tp && tp[1] > tp[0]) {
        matchedDurs.push(tp[1] - tp[0]);
        matchedLens.push(Math.max(1, tokens[idx].length));
      }
    }
    let medDur = 0.3;
    let avgLen = 1.0;
    if (matchedDurs.length) {
      const sd = [...matchedDurs].sort((a, b) => a - b);
      medDur = sd[Math.floor(sd.length / 2)];
      avgLen = matchedLens.reduce((a, b) => a + b, 0) / matchedLens.length;
    }
    avgLen = Math.max(1.0, avgLen);
    const estDur = (k) => Math.max(0.06, medDur * Math.max(1, tokens[k].length) / avgLen);
    const segIdeal = (a, b) => {
      let sum = 0;
      for (let k = a; k < b; k++) sum += estDur(k);
      return sum;
    };
    const distribute = (segStart, segEnd, left, right) => {
      const weights = [];
      for (let k = segStart; k < segEnd; k++) weights.push(Math.max(1, tokens[k].length));
      let total = weights.reduce((a, b) => a + b, 0) || 1.0;
      const span = Math.max(0.01, right - left);
      let cur = left;
      for (let off = 0; off < segEnd - segStart; off++) {
        const d = span * weights[off] / total;
        times[segStart + off] = [cur, cur + d];
        cur += d;
      }
    };

    for (const span of lineSpans) {
      const a = span[0];
      const b = span[1];
      const ls = Number(span[2]);
      const le = Number(span[3]);
      const validWindow = le > ls;
      let hasAny = false;
      for (let k = a; k < b; k++) if (times[k]) { hasAny = true; break; }
      if (!hasAny) {
        const ideal = segIdeal(a, b);
        let left, right;
        if (validWindow) {
          left = ls; right = le;
        } else {
          left = prevTime(a, "end");
          right = nextTime(b, "start");
          if (left === null && right === null) {
            left = 0.0; right = Math.max(0.1, ideal);
          } else if (left === null) {
            left = Math.max(0.0, right - Math.max(0.1, ideal));
          } else if (right === null) {
            right = left + Math.max(0.1, ideal);
          }
        }
        distribute(a, b, left, right);
        continue;
      }
      let i = a;
      while (i < b) {
        if (times[i]) { i++; continue; }
        const segStart = i;
        while (i < b && !times[i]) i++;
        const segEnd = i;
        const kCount = segEnd - segStart;
        const ideal = segIdeal(segStart, segEnd);
        const prevI = segStart > a && times[segStart - 1] ? segStart - 1 : null;
        const nextI = segEnd < b && times[segEnd] ? segEnd : null;
        const prevEnd = prevI !== null ? times[prevI][1] : prevTime(segStart, "end");
        const nextStart = nextI !== null ? times[nextI][0] : nextTime(segEnd, "start");
        let gapL;
        if (prevEnd !== null) gapL = prevEnd;
        else if (validWindow) gapL = ls;
        else if (nextStart !== null) gapL = Math.max(0.0, nextStart - ideal);
        else gapL = 0.0;
        let gapR;
        if (nextStart !== null) gapR = nextStart;
        else if (validWindow && le > gapL) gapR = le;
        else gapR = gapL + ideal;
        const gap = Math.max(0.0, gapR - gapL);
        const minGap = Math.max(0.06 * kCount, 0.05);
        if (gap >= minGap) {
          const spanLen = Math.min(ideal, gap);
          let left, right;
          if (prevI === null && nextStart !== null) {
            left = gapR - spanLen; right = gapR;
          } else {
            left = gapL; right = gapL + spanLen;
          }
          distribute(segStart, segEnd, left, right);
          continue;
        }
        let borrowed = false;
        if (nextI !== null && times[nextI]) {
          const [ns, ne] = times[nextI];
          const dur = ne - ns;
          if (dur > 0.1) {
            const take = Math.min(ideal, Math.max(0.05 * kCount, dur * 0.5), Math.max(0.05, dur - 0.05));
            if (take > 0.02) {
              times[nextI] = [ns + take, ne];
              distribute(segStart, segEnd, ns, ns + take);
              borrowed = true;
            }
          }
        }
        if (!borrowed && prevI !== null && times[prevI]) {
          const [ps, pe] = times[prevI];
          const dur = pe - ps;
          if (dur > 0.1) {
            const take = Math.min(ideal, Math.max(0.05 * kCount, dur * 0.5), Math.max(0.05, dur - 0.05));
            if (take > 0.02) {
              times[prevI] = [ps, pe - take];
              distribute(segStart, segEnd, pe - take, pe);
              borrowed = true;
            }
          }
        }
        if (!borrowed) {
          let left, right;
          if (validWindow && prevI === null && nextI === null) {
            left = ls; right = le;
          } else if (nextStart !== null) {
            const spanLen = Math.max(minGap, ideal);
            if (nextStart > spanLen) {
              left = nextStart - spanLen; right = nextStart;
            } else {
              left = 0.0; right = Math.max(spanLen, 0.05 * kCount);
            }
          } else if (prevEnd !== null) {
            left = prevEnd; right = prevEnd + Math.max(minGap, ideal);
          } else if (validWindow) {
            left = ls; right = le;
          } else {
            left = 0.0; right = Math.max(0.1, ideal);
          }
          distribute(segStart, segEnd, left, right);
        }
      }
    }

    const speakers = new Array(tokens.length).fill("");
    for (let i = 0; i < mapping.length; i++) {
      const mItem = mapping[i];
      if (!mItem) continue;
      const sp = speakerFromSpan(origList, mItem[0], mItem[1]);
      if (sp) speakers[i] = sp;
    }
    fillMissingSpeakers(speakers, lineSpans, options.lineSpeakers || []);

    const words = [];
    let prevStart = 0.0;
    const dur = duration && Number(duration) > 0 ? Number(duration) : null;
    for (let i = 0; i < tokens.length; i++) {
      const tpair = times[i];
      if (!tpair) continue;
      let st = Number(tpair[0]);
      let en = Number(tpair[1]);
      st = Math.max(0.0, st, prevStart);
      if (dur !== null) st = Math.min(st, dur);
      if (!Number.isFinite(en) || en <= st) en = st + 0.05;
      if (dur !== null) {
        st = Math.min(st, Math.max(0.0, dur - 0.01));
        en = Math.min(Math.max(en, st + 0.01), dur);
      }
      prevStart = st;
      const word = { text: tokens[i], start: round3(st), end: round3(en) };
      if (speakers[i]) word.speaker = speakers[i];
      words.push(word);
    }
    if (options.returnOrigEnd) {
      return { words, end: lastOrigIdx + 1 };
    }
    return { words, end: 0 };
  }

  // Port of backend _asr_map_corrected_words: align all corrected lines onto
  // the ASR words at once, ignoring source_ids.
  function mapCorrectedWords(correctedLines, origWords, duration, language) {
    const base = Text.langBase(language);
    const known = Speakers.knownSpeakersFromWords(origWords);
    const dur = duration && Number(duration) > 0 ? Number(duration) : null;
    const clamp = (v) => {
      const n = Number(v) || 0;
      if (!Number.isFinite(n)) return 0;
      return dur === null ? n : Math.max(0, Math.min(dur, n));
    };
    const tokens = [];
    const lineSpans = [];
    const lineSpeakers = [];
    for (const line of correctedLines || []) {
      const toks = Text.tokenizeLine(String(line.text || "").trim(), base);
      if (!toks.length) continue;
      const a = tokens.length;
      tokens.push(...toks);
      lineSpans.push([a, tokens.length, clamp(line.start), clamp(line.end)]);
      lineSpeakers.push(Speakers.canonicalSpeaker(line.speaker, known));
    }
    return alignTokensToWords(tokens, origWords, base, { duration, lineSpans, lineSpeakers }).words;
  }

  Object.assign(S, {
    geminiAlignTokensToWords: alignTokensToWords,
    geminiMapCorrectedWords: mapCorrectedWords,
  });
  global.SYTKTVGeminiAlign = { alignTokensToWords };
})(globalThis);
