// SYTKTV Gemini LLM-corrected transcript line mapping: ASR word pregrouping,
// corrected line mapping onto timestamps preserving speakers/genders, drift
// fallback and overlong line splitting (port of backend asr_line_mapping.py
// and _pregroup_asr_words).
(function (global) {
  "use strict";
  const S = global.__sytktvLyricsParts || (global.__sytktvLyricsParts = {});
  const Speakers = global.SYTKTVSpeakers || {};
  const {
    wordSpeaker, lineSpeaker, uniformSpeaker, canonicalSpeaker,
    knownSpeakersFromWords, cleanSpeaker, cleanSpeakerGender,
  } = Speakers;
  const Text = global.SYTKTVGeminiText || {};
  const {
    round3, langBase, tokenizeLine, normScriptText, lineDriftRejected,
    joinCjkWords,
  } = Text;
  const alignTokensToWords = S.geminiAlignTokensToWords;

  function splitOverlongLineWords(lineWords, base) {
    if (!lineWords || !lineWords.length) return [];
    const fam = base === "ja" || base === "zh" ? base : null;
    let maxChars, maxDur, minToks;
    if (base === "zh") {
      maxChars = 8; maxDur = 6.8; minToks = 2;
    } else if (base === "ja") {
      maxChars = 16; maxDur = 6.8; minToks = 2;
    } else if (base === "ko") {
      maxChars = 32; maxDur = 6.8; minToks = 2;
    } else {
      maxChars = 46; maxDur = 6.8; minToks = 2;
    }

    const pauseGroups = [];
    let cur = [lineWords[0]];
    for (let i = 1; i < lineWords.length; i++) {
      const w = lineWords[i];
      const speakerChanged = wordSpeaker(w) !== wordSpeaker(cur[cur.length - 1]);
      if (Number(w.start) - Number(cur[cur.length - 1].end) > 0.65 || speakerChanged) {
        pauseGroups.push(cur);
        cur = [w];
      } else {
        cur.push(w);
      }
    }
    if (cur.length) pauseGroups.push(cur);

    function splitRec(seg) {
      const joined = joinCjkWords(seg, fam);
      const dur = Number(seg[seg.length - 1].end) - Number(seg[0].start);
      if ((joined.length <= maxChars && dur <= maxDur) || seg.length < minToks * 2) {
        return [seg];
      }
      const lengths = seg.map((w) => String(w.text || "").length);
      const totalLen = Math.max(1, lengths.reduce((a, b) => a + b, 0));
      let bestK = null;
      let bestScore = -1e9;
      let prefix = lengths[0];
      for (let k = minToks; k <= seg.length - minToks; k++) {
        const gap = Math.max(0, Number(seg[k].start) - Number(seg[k - 1].end));
        const prevT = String(seg[k - 1].text || "").trim();
        const nextT = String(seg[k].text || "").trim();
        let score = gap * 8.0;
        if (prevT && ".,!?;:、，。！？…".includes(prevT[prevT.length - 1])) score += 4.0;
        if (
          base !== "zh" && base !== "ja" &&
          prevT && /[a-zA-Z]/.test(prevT) &&
          nextT && /\p{Lu}/u.test(nextT[0]) &&
          k >= 2
        ) {
          score += 3.0;
        }
        const rightLen = totalLen - prefix;
        score -= (Math.abs(prefix - rightLen) / totalLen) * 2.5;
        if (score > bestScore) {
          bestScore = score;
          bestK = k;
        }
        prefix += lengths[k];
      }
      if (bestK === null) return [seg];
      return splitRec(seg.slice(0, bestK)).concat(splitRec(seg.slice(bestK)));
    }

    const out = [];
    for (const grp of pauseGroups) {
      for (const part of splitRec(grp)) out.push(part);
    }
    return out;
  }

  const SENTENCE_END_RE = /[.!?。！？…]["'”’)\]]*$/;

  function familyForText(text) {
    if (/[\u3040-\u30ff\uff66-\uff9d]/.test(text)) return "ja";
    if (/[\uac00-\ud7a3]/.test(text)) return "ko";
    if (/[\u3400-\u9fff\uf900-\ufaff]/.test(text)) return "zh";
    return null;
  }

  function copyWord(w) {
    const out = {
      text: w.text,
      start: Number(w.start),
      end: Number(w.end),
    };
    const sp = wordSpeaker(w);
    if (sp) out.speaker = sp;
    return out;
  }

  function roundWordTime(w) {
    w.start = round3(w.start);
    w.end = round3(w.end);
    return w;
  }

  // Port of backend _pregroup_asr_words; with {raw: true} of _words_to_lines
  // (display lines from uncorrected ASR: every sentence end breaks, Chinese
  // lines cap at 8 characters, no ids).
  function pregroupAsrWords(words, opts) {
    const raw = !!(opts && opts.raw);
    const grouped = [];
    let cur = [];
    const list = words || [];
    for (let idx = 0; idx < list.length; idx++) {
      const w = list[idx];
      if (cur.length) {
        const gap = Number(w.start) - Number(cur[cur.length - 1].end);
        const dur = Number(w.end) - Number(cur[0].start);
        const chars = cur.reduce((sum, x) => sum + String(x.text || "").length + 1, 0);
        const speakerChanged = wordSpeaker(cur[cur.length - 1]) !== wordSpeaker(w);
        const text = raw ? cur.map((x) => String(x.text || "")).join("") : "";
        const hanOnly = /[\u3400-\u9fff\uf900-\ufaff]/.test(text) &&
          !/[\u3040-\u30ff\uff66-\uff9d\uac00-\ud7a3]/.test(text);
        const overLimit = hanOnly ? text.length > 8 : chars > 48;
        if (gap > 0.7 || dur > 6.5 || overLimit || speakerChanged) {
          grouped.push(cur);
          cur = [];
        }
      }
      cur.push(w);
      const nxt = idx + 1 < list.length ? list[idx + 1] : null;
      const nxtGap = nxt ? Number(nxt.start) - Number(w.end) : 999.0;
      const wText = String(w.text || "").trim();
      if (SENTENCE_END_RE.test(wText)) {
        const nxtText = nxt ? String(nxt.text || "").trim() : "";
        const chars = cur.reduce((sum, x) => sum + String(x.text || "").length + 1, 0);
        const looksStrayPeriod = (
          !raw && nxt &&
          nxtGap < 0.25 &&
          wText.endsWith(".") &&
          chars < 28 &&
          !(nxtText.slice(0, 1) === nxtText.slice(0, 1).toUpperCase() &&
            nxtText.slice(0, 1) !== nxtText.slice(0, 1).toLowerCase())
        );
        if (!looksStrayPeriod) {
          grouped.push(cur);
          cur = [];
        }
      }
    }
    if (cur.length) grouped.push(cur);

    const lines = [];
    for (let li = 0; li < grouped.length; li++) {
      const line = grouped[li];
      let start = Number(line[0].start);
      let end = Number(line[line.length - 1].end);
      if (li + 1 < grouped.length) {
        const nxt = Number(grouped[li + 1][0].start);
        if (nxt > end) end = Math.min(end + 0.5, nxt);
      } else {
        end = end + 0.5;
      }
      const allText = line.map((w) => String(w.text || "")).join("");
      const fam = familyForText(allText);
      const wordsOut = line.map((w) => roundWordTime(copyWord(w)));
      const entry = {
        start: start,
        end: Math.max(end, start + 0.5),
        text: joinCjkWords(line, fam),
        words: wordsOut,
      };
      const lineSp = uniformSpeaker(wordsOut);
      if (lineSp) entry.speaker = lineSp;
      if (!raw) entry.id = li;
      lines.push(entry);
    }
    return lines;
  }

  function buildStructuredLine(lineWords, base, nextStart) {
    const fam = base === "ja" || base === "zh" ? base : null;
    const start = Number(lineWords[0].start);
    let end = Number(lineWords[lineWords.length - 1].end);
    if (nextStart !== null && nextStart !== undefined) {
      if (nextStart > end) end = Math.min(end + 0.5, nextStart);
    } else {
      end = end + 0.5;
    }
    const wordsOut = lineWords.map((w) => {
      const wd = {
        text: w.text,
        start: Number(w.start),
        end: Number(w.end),
      };
      const sp = wordSpeaker(w);
      if (sp) wd.speaker = sp;
      return wd;
    });
    const entry = {
      start: round3(start),
      end: round3(Math.max(end, start + 0.5)),
      text: joinCjkWords(lineWords, fam),
      words: wordsOut,
    };
    const lineSp = uniformSpeaker(wordsOut);
    if (lineSp) entry.speaker = lineSp;
    return entry;
  }

  function mapCorrectedLines(correctedLines, inputLines, origWords, duration, language, opts) {
    opts = opts || {};
    const base = langBase(language);
    const nIn = (inputLines || []).length;
    const known = knownSpeakersFromWords(origWords || []);
    for (const il of inputLines || []) {
      const sp = cleanSpeaker(lineSpeaker(il));
      if (sp && !known.includes(sp)) known.push(sp);
    }
    const genders = {};
    for (const label of Object.keys(opts.speakerGenders || {})) {
      const canonical = canonicalSpeaker(label, known);
      const normalized = cleanSpeakerGender(opts.speakerGenders[label]);
      if (canonical && normalized) genders[canonical] = normalized;
    }
    const attachGenders = (lines) => {
      for (const line of lines || []) {
        if (!line) continue;
        const sp = cleanSpeaker(line.speaker);
        if (sp && genders[sp]) line.speaker_gender = genders[sp];
      }
      return lines;
    };

    const corrItem = (cl, text) => {
      const item = {
        text: text,
        start: cl.start,
        end: cl.end,
      };
      const sp = cleanSpeaker(cl.speaker);
      if (sp) item.speaker = sp;
      return item;
    };

    // Without usable source_ids, align all corrected text globally.
    const alignGlobally = () => {
      const words = S.geminiMapCorrectedWords(correctedLines, origWords, duration, language);
      return { words, lines: attachGenders(pregroupAsrWords(words, { raw: true })) };
    };
    const hasIds = correctedLines.length > 0 &&
      correctedLines.every((line) => Array.isArray(line.source_ids));
    if (!hasIds || nIn === 0) return alignGlobally();

    const lrcNorm = normScriptText(opts.lrcText || "");
    const groups = [];
    for (const cl of correctedLines) {
      const sids = [...new Set((cl.source_ids || [])
        .filter((i) => Number.isInteger(i) && i >= 0 && i < nIn)
        .map((i) => Number(i)))].sort((a, b) => a - b);
      const text = String(cl.text || "").trim();
      if (!text) continue;
      if (!sids.length) {
        groups.push({ sids: [], items: [corrItem(cl, text)] });
        continue;
      }
      if (groups.length) {
        let lastAnchored = null;
        for (let gi = groups.length - 1; gi >= 0; gi--) {
          if (groups[gi].sids.length) { lastAnchored = groups[gi]; break; }
        }
        if (lastAnchored) {
          const prevMax = Math.max(...lastAnchored.sids);
          const curMin = Math.min(...sids);
          const overlaps = sids.some((id) => lastAnchored.sids.includes(id));
          if (overlaps || (curMin < prevMax && prevMax - curMin <= 2)) {
            if (groups[groups.length - 1] === lastAnchored) {
              lastAnchored.sids = [...new Set(lastAnchored.sids.concat(sids))].sort((a, b) => a - b);
              lastAnchored.items.push(corrItem(cl, text));
              continue;
            }
          }
          if (curMin < prevMax) return alignGlobally(); // non-monotonic ids
        }
      }
      groups.push({ sids: sids, items: [corrItem(cl, text)] });
    }
    if (!groups.length) return { words: [], lines: [] };

    const flatOrig = [];
    const lineRanges = [];
    for (const il of inputLines) {
      const lw = il.words || [];
      const a = flatOrig.length;
      for (const w of lw) flatOrig.push(w);
      lineRanges.push([a, flatOrig.length]);
    }
    let origCursor = 0;
    const perLineWords = [];

    for (let gi = 0; gi < groups.length; gi++) {
      const grp = groups[gi];
      if (grp.sids.length) {
        const sLo = grp.sids[0];
        const sHi = grp.sids[grp.sids.length - 1];
        const rawLo = lineRanges[sLo][0];
        const rawHi = lineRanges[sHi][1];
        const prevLo = lineRanges[Math.max(0, sLo - 1)][0];
        let poolStart = sLo > 0 ? Math.max(origCursor, prevLo) : origCursor;
        if (poolStart >= rawHi) poolStart = rawLo;
        const lookaheadHi = sHi + 1 < nIn
          ? Math.min(flatOrig.length, rawHi + 3, lineRanges[sHi + 1][1])
          : rawHi;
        const poolWords = flatOrig.slice(poolStart, lookaheadHi);
        if (!poolWords.length) continue;
        const combinedText = grp.items.map((it) => it.text).join(" ");
        if (lineDriftRejected(combinedText, poolWords, base, lrcNorm)) {
          for (const sid of grp.sids) {
            const [a, b] = lineRanges[sid];
            const rw = flatOrig.slice(Math.max(origCursor, a), b);
            if (rw.length) perLineWords.push(rw);
          }
          origCursor = Math.max(origCursor, rawHi);
          continue;
        }
        const grpToks = [];
        const grpSpans = [];
        const grpLineSpeakers = [];
        const lsPool = Number(poolWords[0].start);
        const endAnchorIdx = Math.max(poolStart, Math.min(lookaheadHi - 1, rawHi - 1));
        const lePool = Number(flatOrig[endAnchorIdx].end);
        const srcSpeakers = [];
        for (const sid of grp.sids) {
          const sp = lineSpeaker(inputLines[sid]);
          if (sp && !srcSpeakers.includes(sp)) srcSpeakers.push(sp);
        }
        const srcFallback = srcSpeakers.length === 1 ? srcSpeakers[0] : "";
        for (const it of grp.items) {
          const toks = tokenizeLine(it.text, base);
          if (!toks.length) continue;
          const a = grpToks.length;
          for (const tok of toks) grpToks.push(tok);
          grpSpans.push([a, grpToks.length, lsPool, lePool]);
          const itemSp = canonicalSpeaker(it.speaker, known);
          grpLineSpeakers.push(itemSp || srcFallback || "");
        }
        if (!grpToks.length) continue;
        const aligned = alignTokensToWords(grpToks, poolWords, base, {
          duration: duration,
          lineSpans: grpSpans,
          returnOrigEnd: true,
          lineSpeakers: grpLineSpeakers,
        });
        const mapped = aligned.words;
        if (aligned.end > 0) origCursor = Math.max(origCursor, poolStart + aligned.end);
        for (const span of grpSpans) {
          const lw = mapped.slice(span[0], span[1]);
          if (lw.length) {
            for (const part of splitOverlongLineWords(lw, base)) perLineWords.push(part);
          }
        }
      } else {
        let prevEnd = perLineWords.length
          ? Number(perLineWords[perLineWords.length - 1][perLineWords[perLineWords.length - 1].length - 1].end)
          : 0.0;
        let prevSpeaker = perLineWords.length && perLineWords[perLineWords.length - 1].length
          ? wordSpeaker(perLineWords[perLineWords.length - 1][perLineWords[perLineWords.length - 1].length - 1])
          : "";
        let nextStart = null;
        let nextSpeaker = "";
        for (let ng = gi + 1; ng < groups.length; ng++) {
          if (!groups[ng].sids.length) continue;
          const nw = (inputLines[groups[ng].sids[0]] || {}).words || [];
          if (nw.length) {
            nextStart = Number(nw[0].start);
            for (const sid of groups[ng].sids) {
              nextSpeaker = lineSpeaker(inputLines[sid]);
              if (nextSpeaker) break;
            }
            break;
          }
        }
        if (duration && Number(duration) > 0) {
          const durF = Number(duration);
          nextStart = nextStart === null ? durF : Math.min(durF, nextStart);
        }
        for (const it of grp.items) {
          const toks = tokenizeLine(it.text, base);
          if (!toks.length) continue;
          let restoredSp = canonicalSpeaker(it.speaker, known);
          if (!restoredSp) restoredSp = prevSpeaker || nextSpeaker;
          let ls, le;
          ls = Number(it.start || prevEnd);
          le = Number(it.end || (ls + Math.max(0.5, 0.25 * toks.length)));
          if (!Number.isFinite(ls)) ls = prevEnd;
          if (!Number.isFinite(le) || le <= ls) le = ls + Math.max(0.4, 0.2 * toks.length);
          ls = Math.max(prevEnd, ls);
          if (nextStart !== null) le = Math.min(le, nextStart);
          if (le <= ls + 0.05) continue;
          const weights = toks.map((t) => Math.max(1, t.length));
          const tot = weights.reduce((a, b) => a + b, 0) || 1.0;
          const span = le - ls;
          let curT = ls;
          const lw = [];
          for (let off = 0; off < toks.length; off++) {
            const d = span * weights[off] / tot;
            const word = {
              text: toks[off],
              start: round3(curT),
              end: round3(curT + d),
            };
            if (restoredSp) word.speaker = restoredSp;
            lw.push(word);
            curT += d;
          }
          prevEnd = le;
          if (restoredSp) prevSpeaker = restoredSp;
          for (const part of splitOverlongLineWords(lw, base)) perLineWords.push(part);
        }
      }
    }

    const flatWords = [];
    const finalLineWords = [];
    let prevSt = 0.0;
    const dur = duration && Number(duration) > 0 ? Number(duration) : null;
    for (const lw of perLineWords) {
      const cleaned = [];
      for (const w of lw) {
        let st = Math.max(0.0, Number(w.start) || 0, prevSt);
        let en = Number(w.end);
        if (dur !== null) st = Math.min(st, Math.max(0.0, dur - 0.01));
        if (!Number.isFinite(en) || en <= st) en = st + 0.05;
        if (dur !== null) en = Math.min(Math.max(en, st + 0.01), dur);
        prevSt = st;
        const nw = { text: w.text, start: round3(st), end: round3(en) };
        const sp = wordSpeaker(w);
        if (sp) nw.speaker = sp;
        cleaned.push(nw);
        flatWords.push(nw);
      }
      if (cleaned.length) finalLineWords.push(cleaned);
    }

    const outLines = [];
    for (let i = 0; i < finalLineWords.length; i++) {
      const nxt = i + 1 < finalLineWords.length ? Number(finalLineWords[i + 1][0].start) : null;
      outLines.push(buildStructuredLine(finalLineWords[i], base, nxt));
    }
    return { words: flatWords, lines: attachGenders(outLines) };
  }

  function structuredLinesToTuples(lines) {
    return (lines || []).map((line) => {
      const words = (line.words || []).map((w) => {
        const out = {
          t: Number(w.start),
          end: Number(w.end),
          text: String(w.text || ""),
        };
        const sp = wordSpeaker(w);
        if (sp) out.speaker = sp;
        return out;
      });
      const tuple = [Number(line.start), String(line.text || ""), Number(line.end), words];
      const meta = {};
      const sp = cleanSpeaker(line.speaker);
      if (sp) meta.speaker = sp;
      const gender = cleanSpeakerGender(line.speaker_gender);
      if (gender) meta.speaker_gender = gender;
      if (Object.keys(meta).length) tuple[4] = meta;
      return tuple;
    });
  }

  Object.assign(S, {
    geminiPregroupWords: pregroupAsrWords,
    geminiGroupWords: (words) => pregroupAsrWords(words, { raw: true }),
    geminiMapCorrectedLines: mapCorrectedLines,
    geminiStructuredLinesToTuples: structuredLinesToTuples,
    geminiSplitOverlongLineWords: splitOverlongLineWords,
  });
})(globalThis);
