// SYTKTV Gemini LLM-corrected transcript text helpers: tokenization,
// alignment keys, fuzzy string similarity and dark-drift guards (port of
// backend/lyrics/asr_text.py and the string helpers in asr_alignment.py).
(function (global) {
  "use strict";
  const S = global.__sytktvLyricsParts || (global.__sytktvLyricsParts = {});

  function round3(v) {
    return Math.round(Number(v || 0) * 1000) / 1000;
  }

  function langBase(lang) {
    return String(lang || "").toLowerCase().split("-")[0];
  }

  function isAlnum(ch) {
    return /[\p{L}\p{N}]/u.test(ch || "");
  }

  function isCjkCh(ch) {
    const cp = (ch || "").codePointAt(0) || 0;
    return (
      (cp >= 0x3040 && cp <= 0x30ff) ||
      (cp >= 0x3400 && cp <= 0x9fff) ||
      (cp >= 0xf900 && cp <= 0xfaff) ||
      (cp >= 0x20000 && cp <= 0x2a6df)
    );
  }

  function isNoSpaceChar(ch) {
    const cp = (ch || "").codePointAt(0) || 0;
    return (
      (cp >= 0x3040 && cp <= 0x30ff) ||
      (cp >= 0x3400 && cp <= 0x9fff) ||
      (cp >= 0xf900 && cp <= 0xfaff)
    );
  }

  function tokenizeLine(text, base) {
    const s = String(text || "").normalize("NFKC").trim();
    if (!s) return [];
    if (base === "zh" || base === "ja") {
      const tokens = [];
      let buf = "";
      for (const ch of s) {
        if (/\s/.test(ch)) {
          if (buf) { tokens.push(buf); buf = ""; }
          continue;
        }
        if (isCjkCh(ch)) {
          if (buf) { tokens.push(buf); buf = ""; }
          tokens.push(ch);
        } else if (isAlnum(ch) || ch === "'" || ch === "\u2019") {
          buf += ch;
        }
      }
      if (buf) tokens.push(buf);
      return tokens;
    }
    return s.split(/\s+/).filter(Boolean);
  }

  function normToken(tok) {
    const s = String(tok || "").normalize("NFKC").toLowerCase();
    let out = "";
    for (const ch of s) if (isAlnum(ch)) out += ch;
    return out;
  }

  function alignKey(tok, base) {
    const s = String(tok || "");
    const hasHangul = /[\uac00-\ud7a3]/.test(s);
    if (hasHangul) {
      const decomposed = [...s.normalize("NFKC").toLowerCase()]
        .map((ch) => ch.normalize("NFD")).join("");
      let out = "";
      for (const ch of decomposed) {
        const cp = ch.codePointAt(0);
        if (isAlnum(ch) || (cp >= 0x1100 && cp <= 0x11ff)) out += ch;
      }
      if (out) return out;
    }
    return normToken(tok);
  }

  function alignKeys(tokens, base) {
    const cache = {};
    return (tokens || []).map((tok) => {
      if (tok in cache) return cache[tok];
      const key = alignKey(tok, base);
      cache[tok] = key;
      return key;
    });
  }

  function normScriptText(text) {
    const s = String(text || "").normalize("NFKC").toLowerCase();
    let out = "";
    for (const ch of s) if (isAlnum(ch)) out += ch;
    return out;
  }

  function hasStrayLatinInCjk(corrText, rawText, lrcNorm) {
    let cjkCount = 0;
    for (const ch of String(corrText || "")) {
      const cp = ch.codePointAt(0);
      if (isCjkCh(ch) || (cp >= 0xac00 && cp <= 0xd7a3)) cjkCount++;
    }
    if (cjkCount < 3) return false;
    const latinTokens = String(corrText || "").match(/[A-Za-z]+/g) || [];
    const rawLatin = new Set(
      (String(rawText || "").match(/[A-Za-z]+/g) || []).map((w) => w.toLowerCase())
    );
    for (const lt of latinTokens) {
      const low = lt.toLowerCase();
      if (lt.length === 1 && !rawLatin.has(low) && !String(lrcNorm || "").includes(low)) {
        return true;
      }
    }
    return false;
  }

  function sequenceRatio(a, b) {
    if (!a || !b) return 0;
    if (a === b) return 1;
    const m = a.length;
    const n = b.length;
    if (m * n > 200000) {
      // Long strings: cheap prefix/suffix overlap proxy.
      let same = 0;
      const lim = Math.min(m, n);
      for (let i = 0; i < lim; i++) if (a[i] === b[i]) same++;
      return (2 * same) / (m + n);
    }
    let prev = new Uint16Array(n + 1);
    let cur = new Uint16Array(n + 1);
    for (let i = 1; i <= m; i++) {
      for (let j = 1; j <= n; j++) {
        if (a.charCodeAt(i - 1) === b.charCodeAt(j - 1)) {
          cur[j] = prev[j - 1] + 1;
        } else {
          cur[j] = Math.max(prev[j], cur[j - 1]);
        }
      }
      const tmp = prev;
      prev = cur;
      cur = tmp;
      cur.fill(0);
    }
    return (2 * prev[n]) / (m + n);
  }

  function lineDriftRejected(corrText, poolWords, base, lrcNorm) {
    const rawText = (poolWords || []).map((w) => String((w && w.text) || "")).join(" ");
    if (hasStrayLatinInCjk(corrText, rawText, lrcNorm)) return true;
    const corrNorm = normScriptText(corrText);
    if (corrNorm && lrcNorm && lrcNorm.includes(corrNorm)) return false;
    const corrToks = tokenizeLine(corrText, base);
    const rawToks = (poolWords || []).map((w) => String((w && w.text) || ""));
    if (!corrToks.length || !rawToks.length) return false;
    const ck = alignKeys(corrToks, base).join("");
    const rk = alignKeys(rawToks, base).join("");
    if (!ck || !rk) return false;
    const sim = sequenceRatio(ck, rk);
    const ratio = ck.length / Math.max(1, rk.length);
    return sim < 0.15 && (ratio > 2.5 || ratio < 0.35);
  }

  function joinCjkWords(items, family) {
    const texts = (items || []).map((it) =>
      typeof it === "string" ? it : String((it && it.text) || "")
    );
    const parts = [];
    for (let i = 0; i < texts.length; i++) {
      if (i > 0) {
        const prev = texts[i - 1];
        const cur = texts[i];
        let sep = " ";
        if (family === "ja" || family === "zh") {
          if (prev && cur && isNoSpaceChar(prev[prev.length - 1]) && isNoSpaceChar(cur[0])) {
            sep = "";
          }
        }
        parts.push(sep);
      }
      parts.push(texts[i]);
    }
    return parts.join("");
  }

  function fuzzyAlignReplaceBlock(corrKeys, origKeys, i1, i2, j1, j2, mapping) {
    const nC = i2 - i1;
    const nO = j2 - j1;
    if (nC <= 0 || nO <= 0) return;
    if (nC === nO) {
      for (let k = 0; k < nC; k++) mapping[i1 + k] = [j1 + k, j1 + k];
      return;
    }
    if (nC * nO > 2500) return;

    const sim = (a, b) => sequenceRatio(a, b);
    const dp = Array.from({ length: nC + 1 }, () => new Float64Array(nO + 1));
    const bp = Array.from({ length: nC + 1 }, () => new Array(nO + 1).fill(null));
    for (let a = 1; a <= nC; a++) {
      dp[a][0] = dp[a - 1][0] - 0.05;
      bp[a][0] = ["skip_c", a - 1, 0];
    }
    for (let b = 1; b <= nO; b++) {
      dp[0][b] = dp[0][b - 1] - 0.05;
      bp[0][b] = ["skip_o", 0, b - 1];
    }
    for (let a = 1; a <= nC; a++) {
      const ck = corrKeys[i1 + a - 1];
      for (let b = 1; b <= nO; b++) {
        let best = dp[a - 1][b] - 0.05;
        let act = ["skip_c", a - 1, b];
        const candO = dp[a][b - 1] - 0.05;
        if (candO > best) {
          best = candO;
          act = ["skip_o", a, b - 1];
        }
        const s11 = sim(ck, origKeys[j1 + b - 1]);
        if (s11 >= 0.45) {
          const v = dp[a - 1][b - 1] + s11;
          if (v > best) {
            best = v;
            act = ["match", a - 1, b - 1, 1, 1];
          }
        }
        for (const ko of [2, 3]) {
          if (b >= ko) {
            const okJoin = origKeys.slice(j1 + b - ko, j1 + b).join("");
            const s1k = sim(ck, okJoin);
            if (s1k >= 0.65) {
              const v = dp[a - 1][b - ko] + s1k + 0.1;
              if (v > best) {
                best = v;
                act = ["match", a - 1, b - ko, 1, ko];
              }
            }
          }
        }
        for (const kc of [2, 3]) {
          if (a >= kc) {
            const ckJoin = corrKeys.slice(i1 + a - kc, i1 + a).join("");
            const sk1 = sim(ckJoin, origKeys[j1 + b - 1]);
            if (sk1 >= 0.65) {
              const v = dp[a - kc][b - 1] + sk1 + 0.1;
              if (v > best) {
                best = v;
                act = ["match", a - kc, b - 1, kc, 1];
              }
            }
          }
        }
        dp[a][b] = best;
        bp[a][b] = act;
      }
    }

    let a = nC;
    let b = nO;
    while (a > 0 || b > 0) {
      const act = bp[a][b];
      if (!act) break;
      const kind = act[0];
      if (kind === "match") {
        const [, pa, pb, kc, ko] = act;
        if (kc === 1) {
          mapping[i1 + pa] = [j1 + pb, j1 + pb + ko - 1];
        } else {
          for (let off = 0; off < kc; off++) {
            mapping[i1 + pa + off] = [j1 + pb, j1 + pb + ko - 1, off, kc];
          }
        }
        a = pa;
        b = pb;
      } else {
        a = act[1];
        b = act[2];
      }
    }
  }

  function lcsMatches(a, b) {
    const n = a.length;
    const m = b.length;
    const dp = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1));
    for (let i = n - 1; i >= 0; i--) {
      for (let j = m - 1; j >= 0; j--) {
        if (a[i] === b[j]) dp[i][j] = dp[i + 1][j + 1] + 1;
        else dp[i][j] = Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
    const matches = [];
    let i = 0;
    let j = 0;
    while (i < n && j < m) {
      if (a[i] === b[j]) {
        matches.push([i, j]);
        i++;
        j++;
      } else if (dp[i + 1][j] >= dp[i][j + 1]) {
        i++;
      } else {
        j++;
      }
    }
    return matches;
  }

  global.SYTKTVGeminiText = {
    round3, langBase, isAlnum, isCjkCh, isNoSpaceChar, tokenizeLine,
    normToken, alignKey, alignKeys, normScriptText, hasStrayLatinInCjk,
    sequenceRatio, lineDriftRejected, joinCjkWords, fuzzyAlignReplaceBlock,
    lcsMatches,
  };
  Object.assign(S, {
    geminiLangBase: langBase,
    geminiTokenizeLine: tokenizeLine,
    geminiAlignKeys: alignKeys,
    geminiJoinCjkWords: joinCjkWords,
  });
})(globalThis);
