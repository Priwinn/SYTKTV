// Run tests/fixtures/lyrics_parity against the extension; the same files run
// against the Python code in tests/test_lyrics_parity.py.
// Run: node tests/lyrics_parity.test.js <extension-dir> <fixtures-dir|--constants>
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const util = require("util");

const ext = path.resolve(process.argv[2]);
// The Python adapters pin the machine language to ""; do the same here.
Object.defineProperty(globalThis, "navigator", { value: { language: "" }, configurable: true });
const manifest = JSON.parse(fs.readFileSync(path.join(ext, "manifest.json"), "utf8"));
const allScripts = manifest.content_scripts[0].js;
for (const file of allScripts.slice(0, allScripts.indexOf("romanization.js") + 1)) {
  vm.runInThisContext(fs.readFileSync(path.join(ext, file), "utf8"), { filename: file });
}
const S = globalThis.__sytktvLyricsParts;

const r = (v) => Math.round(Number(v) * 1000) / 1000;
const words = (list) => (list && list.length
  ? list.map((w) => [r(w.t !== undefined ? w.t : w.start), r(w.end), w.text.trim()])
  : null);

// Overlay tuples [start, text, end?, words?]; lines without an end run to the
// next line (the last one to its last word, else six seconds).
function timed(lines) {
  return lines.map((line, i) => {
    const w = line[3] && line[3].length ? line[3] : null;
    let end = line[2];
    if (end == null) end = i + 1 < lines.length ? lines[i + 1][0] : (w ? w[w.length - 1].end : line[0] + 6);
    return [r(line[0]), r(end), line[1], words(w)];
  });
}

const grouped = (lines) => lines.map((l) => [r(l.start), r(l.end), l.text, l.speaker || "", l.words.length]);

async function lrclib({ meta, records }) {
  const realFetch = globalThis.fetch;
  const realTimeout = globalThis.setTimeout;
  globalThis.fetch = async () => ({ ok: true, json: async () => records });
  globalThis.setTimeout = (fn) => realTimeout(fn, 0);
  try {
    const out = await S.fetchLrclib(meta);
    if (!out) return null;
    return {
      first: out.lines[0][1],
      low: !!out.lowConfidence,
      synced: out.synced,
      wordSync: out.lines.some((l) => l[3] && l[3].length),
    };
  } finally {
    globalThis.fetch = realFetch;
    globalThis.setTimeout = realTimeout;
  }
}

const ADAPTERS = {
  lrc: (d) => timed(S.parseLyricsLines(d.text)),
  lyricsfile: (d) => timed(S.parseLyricsFile(d.text)),
  // A caption line with one segment has no word list: the line is the word.
  json3: (d) => S.parseJson3(d).map((l) => [r(l[0]), r(l[2]), l[1], words(l[3]) || [[r(l[0]), r(l[2]), l[1]]]]),
  clean_title: (d) => S.cleanTrackTitle(d.title),
  clean_artist: (d) => S.cleanArtist(d.artist),
  norm_title: (d) => S.normTitle(d.title),
  artist_title: (d) => {
    const p = S.parseArtistTitle(d.title);
    return p ? [p.artist, p.title] : [];
  },
  lrclib_pairs: (d) => S.lrclibPairs({ title: d.title, artist: d.artist, llmParsed: d.llm }),
  title_match: (d) => ({
    score: r(S.titleMatchScore(d.expected, d.actual)),
    mismatch: S.titlesMismatch(d.expected, d.actual),
  }),
  detect_language: (d) => S.detectSongLanguage(d.text),
  lyrics_script: (d) => S.lyricsScript(d.lines.map((t) => [0, t])),
  lang_mismatch: (d) => S.langMismatch(d.base, d.lines.map((t) => [0, t])),
  lrclib,
  caption: (d) => {
    const pick = S.pickCaptionTrack(d.tracks, d.prefs, d.mode);
    return pick ? [pick.languageCode, pick.kind || "manual"] : null;
  },
  pregroup: (d) => grouped(S.geminiPregroupWords(d.words)),
  group_raw: (d) => grouped(S.geminiGroupWords(d.words)),
  mapping: (d) => {
    const out = S.geminiMapCorrectedLines(d.corrected, S.geminiPregroupWords(d.words),
      d.words, d.duration, d.language, {});
    return { words: words(out.words), lines: grouped(out.lines) };
  },
  pinyin: (d) => globalThis.SYTKTVRomaji.annotate(d.text).match(/<rt[^>]*>([^<]*)<\/rt>/)[1],
  speaker_themes: (d) => Object.fromEntries(
    Object.entries(S.buildSpeakerThemes(d.lines)).map(([label, theme]) => [label, theme.highlight])),
};

function constants() {
  return {
    correctionPrompt: S.geminiBuildCorrectionPrompt({
      title: "T {x}", artist: "아이유", language: "ko", duration: "200.5",
      audioInstruction: "listen", referenceBlock: "ref\n", inputJson: "[{}]",
    }),
    correctionSchema: S.geminiCorrectionSchema,
    parsePrompt: S.llmParsePrompt,
    correctionModels: S.geminiCorrectionModels,
    referenceModels: S.geminiReferenceModels,
    parseModels: S.llmParseModels,
    // The model is private to the download part: read it from the source.
    transcribeModel: fs.readFileSync(path.join(ext, "lyrics_gemini_download.js"), "utf8")
      .match(/const MODEL = "([^"]+)"/)[1],
  };
}

(async () => {
  if (process.argv[3] === "--constants") {
    process.stdout.write(JSON.stringify(constants()));
    return;
  }
  const dir = path.resolve(process.argv[3]);
  let failures = 0;
  let count = 0;
  for (const file of fs.readdirSync(dir).filter((f) => f.endsWith(".json")).sort()) {
    for (const c of JSON.parse(fs.readFileSync(path.join(dir, file), "utf8"))) {
      count++;
      let actual;
      try {
        actual = JSON.parse(JSON.stringify(await ADAPTERS[c.kind](c.input)));
      } catch (e) {
        actual = "threw " + (e && e.stack);
      }
      if (!util.isDeepStrictEqual(actual, c.expected)) {
        failures++;
        console.error("FAIL", file, c.name, "\n  got:", JSON.stringify(actual), "\n  exp:", JSON.stringify(c.expected));
      }
    }
  }
  console.log(failures ? "FAILURES: " + failures : "ALL PASSED (" + count + " cases)");
  process.exitCode = failures ? 1 : 0;
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
