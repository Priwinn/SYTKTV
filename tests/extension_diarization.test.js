// Node-based unit tests for the browser extension's Gemini diarization,
// LLM correction mapping and speaker-aware lyric picking/rendering helpers.
// Run: node tests/extension_diarization.test.js <path-to-extension-dir>
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ext = path.resolve(process.argv[2] || path.join(__dirname, "..", "extension"));
const manifest = JSON.parse(fs.readFileSync(path.join(ext, "manifest.json"), "utf8"));
const allScripts = manifest.content_scripts[0].js;
const scripts = allScripts.slice(0, allScripts.indexOf("lyrics.js") + 1);
for (const file of scripts) {
  vm.runInThisContext(fs.readFileSync(path.join(ext, file), "utf8"), { filename: file });
}
const S = globalThis.__sytktvLyricsParts;
const SP = globalThis.SYTKTVSpeakers;

let failures = 0;
function eq(actual, expected, msg) {
  const a = JSON.stringify(actual);
  const e = JSON.stringify(expected);
  if (a !== e) {
    console.error("FAIL", msg, "\n  got:", a, "\n  exp:", e);
    failures++;
  } else {
    console.log("ok", msg);
  }
}
function ok(value, msg) { eq(!!value, true, msg); }

function testParseAndWordsToLines() {
  const data = {
    candidates: [{ content: { parts: [
      { text: "Hello world", audioTranscription: { speakerLabel: "spk:0", words: [
        { word: "Hello", startOffset: "1.0s", endOffset: "1.5s" },
        { word: "world", startOffset: "1.5s", endOffset: "2.0s" },
      ] } },
      { text: "Hi", audioTranscription: { speakerLabel: "spk:1", words: [
        { word: "Hi", startOffset: "0.5s", endOffset: "0.8s" },
      ] } },
    ] } }],
  };
  eq(S.geminiParseWords(data), [
    { text: "Hi", start: 0.5, end: 0.8, speaker: "spk:1" },
    { text: "Hello", start: 1.0, end: 1.5, speaker: "spk:0" },
    { text: "world", start: 1.5, end: 2.0, speaker: "spk:0" },
  ], "parseWords keeps part speaker labels");
  const override = { candidates: [{ content: { parts: [{ audioTranscription: {
    speakerLabel: "spk:0",
    words: [
      { word: "A", startOffset: "0s", endOffset: "0.5s", speakerLabel: "spk:2" },
      { word: "B", startOffset: "0.5s", endOffset: "1s" },
    ],
  } }] } }] };
  eq(S.geminiParseWords(override).map((w) => w.speaker), ["spk:2", "spk:0"],
    "word speakerLabel overrides part speaker");

  const parsed = S.geminiParseWords(data);
  const lines = S.geminiWordsToLines(parsed, 0);
  eq(lines.length, 2, "wordsToLines splits on speaker change");
  eq(lines.map((l) => l[1]), ["Hi", "Hello world"], "wordsToLines texts");
  eq(lines.map((l) => l[4] && l[4].speaker), ["spk:1", "spk:0"],
    "wordsToLines line speaker metadata");
  eq(lines[1][3].map((w) => w.speaker), ["spk:0", "spk:0"],
    "wordsToLines word speakers");
}

function testPregroupAndMapping() {
  const words = [
    { text: "Hello", start: 0.0, end: 0.4, speaker: "spk:0" },
    { text: "world", start: 0.4, end: 0.8, speaker: "spk:0" },
    { text: "Hi", start: 0.9, end: 1.2, speaker: "spk:1" },
    { text: "there", start: 1.2, end: 1.5, speaker: "spk:1" },
  ];
  eq(S.geminiPregroupWords(words).map((l) => l.speaker), ["spk:0", "spk:1"],
    "pregroup splits on speaker change");

  const raw = [
    { text: "helo", start: 0.0, end: 0.5, speaker: "spk:0" },
    { text: "world", start: 0.5, end: 1.0, speaker: "spk:0" },
    { text: "good", start: 1.2, end: 1.6, speaker: "spk:1" },
    { text: "night", start: 1.6, end: 2.0, speaker: "spk:1" },
  ];
  const inputLines = S.geminiPregroupWords(raw);
  const corrected = [
    { source_ids: [0], text: "hello big world" },
    { source_ids: [1], text: "good night", speaker: "spk:1" },
    { source_ids: [], start: 2.1, end: 2.6, text: "encore", speaker: "spk:1" },
    { source_ids: [], start: 2.7, end: 3.0, text: "again", speaker: "spk:99" },
  ];
  const mapped = S.geminiMapCorrectedLines(corrected, inputLines, raw, 4.0, "en", {
    speakerGenders: { "spk:0": "male", "spk:1": "female", "spk:99": "female" },
  });
  ok(mapped, "mapCorrectedLines returned result");
  eq(mapped.words.map((w) => w.speaker),
    ["spk:0", "spk:0", "spk:0", "spk:1", "spk:1", "spk:1", "spk:1"],
    "mapped words keep speakers");
  eq(mapped.lines.map((l) => l.speaker), ["spk:0", "spk:1", "spk:1", "spk:1"],
    "mapped lines keep speakers");
  eq(mapped.lines.map((l) => l.speaker_gender), ["male", "female", "female", "female"],
    "mapped lines attach validated genders");
  const tuples = S.geminiStructuredLinesToTuples(mapped.lines);
  eq(tuples.map((t) => t[4] && t[4].speaker_gender), ["male", "female", "female", "female"],
    "structured lines convert to tuple metadata");
  eq(tuples[0][3].length, 3, "converted words count");
  ok(tuples[0][3].every((w) => ["end", "speaker", "t", "text"].every((k) => k in w)),
    "converted words use extension t/end fields");

  // One source line split into two output lines stays monotonic with shared speaker.
  const splitRaw = [
    { text: "a", start: 0.0, end: 0.3, speaker: "spk:0" },
    { text: "b", start: 0.3, end: 0.6, speaker: "spk:0" },
    { text: "c", start: 0.6, end: 0.9, speaker: "spk:0" },
    { text: "d", start: 0.9, end: 1.2, speaker: "spk:0" },
  ];
  const splitIn = S.geminiPregroupWords(splitRaw);
  const splitMap = S.geminiMapCorrectedLines([
    { source_ids: [0], text: "a b", speaker: "spk:0" },
    { source_ids: [0], text: "c d", speaker: "spk:0" },
  ], splitIn, splitRaw, 2.0, "en", {});
  ok(splitMap && splitMap.lines.length === 2, "split source line maps to two lines");
  eq(splitMap.words.map((w) => w.speaker), ["spk:0", "spk:0", "spk:0", "spk:0"],
    "split lines keep speaker");
  ok(splitMap.words.every((w, i, arr) => i === 0 || w.start >= arr[i - 1].start),
    "split words monotonic");

  // Non-monotonic source ids with a gap > 2 fall back to global alignment.
  const many = [];
  for (let i = 0; i < 4; i++) {
    many.push({ text: "w" + i, start: i * 1.5, end: i * 1.5 + 0.4, speaker: "spk:0" });
  }
  const manyIn = S.geminiPregroupWords(many);
  eq(manyIn.length, 4, "four input lines");
  const nonMono = S.geminiMapCorrectedLines([
    { source_ids: [3], text: "w3" },
    { source_ids: [0], text: "w0" },
  ], manyIn, many, 8.0, "en", {});
  eq(nonMono.words.map((w) => w.text), ["w3", "w0"],
    "non-monotonic source ids are aligned globally");
  ok(nonMono.words.every((w, i, arr) => i === 0 || w.start >= arr[i - 1].start),
    "globally aligned words stay monotonic");
}

function testSpeakerThemes() {
  const themes = SP.buildSpeakerThemes([
    { start: 0, end: 1, text: "a", speaker: "spk:0", speaker_gender: "male", words: null },
    { start: 1, end: 2, text: "b", speaker: "spk:1", speaker_gender: "female", words: null },
  ]);
  eq(themes["spk:0"].highlight, "#5AA9FF", "male guess gets blue");
  eq(themes["spk:1"].highlight, "#FF5252", "female guess gets red");

  const sameGender = SP.buildSpeakerThemes([
    { start: 0, end: 1, text: "a", speaker: "spk:0", speaker_gender: "male", words: null },
    { start: 1, end: 2, text: "b", speaker: "spk:1", speaker_gender: "male", words: null },
  ]);
  eq(new Set([sameGender["spk:0"].highlight, sameGender["spk:1"].highlight]),
    new Set(["#5AA9FF", "#FF5252"]), "same-gender pair uses blue/red pair");

  const three = SP.buildSpeakerThemes([
    { start: 0, end: 1, text: "x", speaker: "spk:0", speaker_gender: "male", words: null },
    { start: 1, end: 2, text: "long male line one", speaker: "spk:1", speaker_gender: "male", words: null },
    { start: 2, end: 3, text: "long male line two", speaker: "spk:1", speaker_gender: "male", words: null },
    { start: 3, end: 4, text: "female line", speaker: "spk:2", speaker_gender: "female", words: null },
  ]);
  eq(three["spk:1"].highlight, "#5AA9FF", "main male speaker gets blue");
  eq(three["spk:2"].highlight, "#FF5252", "female speaker gets red");
  ok(!["#5AA9FF", "#FF5252"].includes(three["spk:0"].highlight),
    "extra speaker gets an extra palette colour");
}

function testOverlapPickLine() {
  const tup = (start, end, text, sp) => [
    start, text, end, [{ t: start, end, text, speaker: sp }], { speaker: sp },
  ];
  const overlap = { synced: true, lines: [
    tup(0, 2.0, "Hello", "spk:0"),
    tup(0.5, 2.2, "World", "spk:1"),
  ] };
  const pick = globalThis.SYTKTVLyrics._internals.pickLine;
  const win = pick(overlap, 1.0, 3.0, 1, true);
  eq(win.filter((l) => l.current).length, 2, "overlap shows two current lanes");
  eq(win.map((l) => l.text), ["Hello", "World"], "overlap lines both visible");
  ok(win.every((l) => l.current && l.progress > 0), "overlap lanes both progress");
  eq(win.map((l) => l.speaker), ["spk:0", "spk:1"], "entries carry line speakers");

  const contiguous = { synced: true, lines: [
    tup(0, 1.0, "Hello", "spk:0"), tup(1.0, 2.0, "World", "spk:1"),
  ] };
  eq(SP.overlapInfo(contiguous.lines).clusterOf, [-1, -1],
    "contiguous speaker lines get no overlap cluster");
  const normal = { synced: true, lines: [[0, "a"], [3, "b"], [6, "c"]] };
  eq(pick(normal, 0.5, 9, 2, true).map((l) => l.text), ["a", "b"], "mode 2 shows next");
  eq(pick(normal, 3.5, 9, 3, true).map((l) => l.text), ["a", "b", "c"],
    "mode 3 shows prev/current/next");
}

async function testTranscribeAndCorrection() {
  const words = [
    { text: "Hello", start: 0.0, end: 0.4, speaker: "spk:0" },
    { text: "world", start: 0.4, end: 0.8, speaker: "spk:0" },
    { text: "Hi", start: 0.9, end: 1.2, speaker: "spk:1" },
    { text: "there", start: 1.2, end: 1.5, speaker: "spk:1" },
  ];
  const originalFetch = globalThis.fetch;
  try {
    let captured = null;
    globalThis.fetch = async (url, opts) => {
      captured = JSON.parse(opts.body);
      return {
        ok: true, status: 200,
        json: async () => ({ candidates: [{ content: { parts: [{
          text: "Hi",
          audioTranscription: {
            speakerLabel: "spk:0",
            words: [{ word: "Hi", startOffset: "0s", endOffset: "0.5s" }],
          },
        }] } }] }),
        text: async () => "",
      };
    };
    const res = await S.geminiTranscribeAudioBase64("AAAA", "audio/mp4", "k", undefined, ["en"]);
    eq(captured.generationConfig.audioTranscriptionConfig,
      { wordTimestamp: true, diarization: true, languageCodes: ["en"] },
      "transcribe request enables diarization");
    eq(res.rawWords, [{ text: "Hi", start: 0, end: 0.5, speaker: "spk:0" }],
      "transcribe raw words carry speaker labels");

    const calls = [];
    globalThis.fetch = async (url, opts) => {
      calls.push({ url: String(url), body: JSON.parse(opts.body) });
      if (String(url).includes("gemini-helium")) {
        return { ok: false, status: 404, text: async () => "not found" };
      }
      return {
        ok: true, status: 200,
        json: async () => ({ candidates: [{ content: { parts: [{ text: JSON.stringify({
          speaker_genders: [
            { speaker: "spk:0", gender: "M" },
            { speaker: "spk:1", gender: "woman" },
          ],
          lines: [
            { source_ids: [0], text: "Hello big world", speaker: "spk:0" },
            { source_ids: [1], text: "Hi there", speaker: "spk:1" },
          ],
        }) }] } }] }),
        text: async () => "",
      };
    };
    const corr = await S.correctGeminiWords(
      { title: "Song", artist: "Artist", duration: 4.0 },
      words,
      { apiKey: "k", audioBase64: "AAAA", audioMimeType: "audio/mp4" }
    );
    ok(corr, "correctGeminiWords returned result");
    eq(corr.structuredLines.map((l) => l.speaker), ["spk:0", "spk:1"],
      "correction preserves speakers");
    eq(corr.structuredLines.map((l) => l.speaker_gender), ["male", "female"],
      "correction normalizes gender guesses");
    eq(corr.lines.map((t) => t[1]), ["Hello big world", "Hi there"],
      "corrected lines mapped to text");
    eq(corr.model, "gemini-4-hydrogen", "falls back to the next correction model");
    ok(calls.length === 2, "tried first model then fallback");
    const body = calls[1].body;
    ok(body.contents[0].parts.some((p) => p.inlineData && p.inlineData.data === "AAAA"),
      "correction request includes audio inline");
    const prompt = body.contents[0].parts.find((p) => p.text).text;
    ok(prompt.includes('"speaker": "spk:0"'), "prompt includes speaker labels");
    ok(prompt.includes("speaker_genders"), "prompt requests speaker gender guesses");
    ok(!prompt.includes("{title}") && !prompt.includes("{input_json}"),
      "prompt placeholders all filled");
    eq(body.generationConfig.responseMimeType, "application/json",
      "correction requests JSON response");
    ok(body.generationConfig.responseSchema &&
       body.generationConfig.responseSchema.properties.lines,
       "correction sends response schema");
  } finally {
    globalThis.fetch = originalFetch;
  }
}

async function testServicesGateAndStop() {
  let stopCalls = 0;
  const ctrl = S.beginGeminiSession(() => { stopCalls++; });
  eq(S.stopGeminiAudio(), true, "stopGeminiAudio reports active session stopped");
  eq(stopCalls, 1, "stopGeminiAudio invokes session stop function");
  eq(S.stopGeminiAudio(), false, "second stopGeminiAudio is a no-op");

  const originalFetch = globalThis.fetch;
  let fetchCalls = 0;
  globalThis.fetch = async () => { fetchCalls++; throw new Error("should not be called"); };
  try {
    const res = await S.fetchGeminiDownload(
      { videoId: "services-gate-video", title: "T", artist: "A", duration: 3 },
      { geminiApiKey: "k", geminiServices: false }
    );
    eq(fetchCalls, 0, "Gemini services off starts no network call");
    ok(res && res.status && /services are off/i.test(res.lines[0][1]),
      "Gemini services off returns a status notice");
    const parsed = await S.fetchLlmParse(
      { videoId: "services-gate-video", title: "T" },
      { geminiApiKey: "k", geminiServices: false }
    );
    eq(parsed, null, "Gemini services off skips title parsing");
    eq(fetchCalls, 0, "title parse gate makes no network call");
  } finally {
    globalThis.fetch = originalFetch;
  }
}

(async () => {
  testParseAndWordsToLines();
  testPregroupAndMapping();
  testSpeakerThemes();
  testOverlapPickLine();
  await testServicesGateAndStop();
  await testTranscribeAndCorrection();
  console.log(failures ? "FAILURES: " + failures : "ALL PASSED");
  process.exit(failures ? 1 : 0);
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
