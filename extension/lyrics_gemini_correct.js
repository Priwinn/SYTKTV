// SYTKTV Gemini LLM ASR lyric correction: speaker-aware correction prompt,
// response schema, Gemini generateContent call and mapping back onto the
// original Gemini Transcribe word timestamps. Used only by the Gemini
// download + Transcribe source.
(function (global) {
  "use strict";
  const S = global.__sytktvLyricsParts || (global.__sytktvLyricsParts = {});

  // Mirrors backend.lyrics.config.LLM_CORRECTION_DEFAULT_CHAIN /
  // LLM_REF_DEFAULT_CHAIN.
  const CORRECTION_MODELS = [
    "gemini-helium",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
  ];
  const REFERENCE_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
  ];

  const CORRECTION_PROMPT = `You are correcting a noisy ASR lyric transcript for karaoke synchronization.

Song: {title}
Artist: {artist}
Language: {language}
Duration: {duration} seconds
{audio_instruction}
{reference_block}
Noisy ASR transcript lines (JSON with id, start/end seconds, text, and optional speaker label):
{input_json}

Instructions:
- Fix misheard words, homophones, wrong characters, wrong spacing, and dropped/extra words using the reference lyrics (if provided), the attached audio (if provided), your knowledge of the song, and surrounding context.
- Keep the lyrics faithful to what is actually sung in this recording: if the recording cuts/shortens a song, skips verses, or repeats a chorus differently, match the recording rather than forcing un-sung reference lines.
- If YouTube manual captions (CC) are provided as reference, note that YouTube CC sometimes translates mixed-language hooks (e.g. translating English lines inside Korean/Japanese/Spanish songs into the main language) or includes title cards/video credits. Always keep the words and language actually sung in the recording (preserve original English/mixed-language hooks from the ASR/audio instead of translated CC wording, and drop non-lyric title/credit lines).
- Backing vocals (harmonies, ad-libs, echoes, repeated backing phrases) and spoken dialogue or intro/outro chatter picked up by ASR: preserve them and put their text in parentheses (), e.g. "(oh yeah)" or "(spoken line)", at the time they occur. Do not drop them just because they are not lead vocals; keep their original language and script inside the parentheses. Pure non-speech noise or silence artifacts may be omitted. Never invent or paraphrase lyrics over spoken dialogue.
- Speaker diarization labels (e.g. "spk:0", "spk:1") may be attached to input lines. Preserve speaker attribution: copy each input line's "speaker" into the output object's optional "speaker" field. Never merge input lines with different speaker labels into a single output line — keep them as separate lines. If one input line is split into multiple output lines, give every child the same speaker. For restored lines (source_ids: []) include "speaker" only when you can confidently identify it from the surrounding turns/audio; otherwise omit it. If the input has no speaker labels, omit "speaker".
- When speaker labels are present, make an educated guess of each speaker's gender and return it in a top-level "speaker_genders" array: [{"speaker": "spk:0", "gender": "male"}]. Infer from the attached audio/vocal range when available, plus lyrics, pronouns, roles, context, and known performers. Use "male" or "female" whenever reasonably inferable; use "unknown" only if truly ambiguous. Include every labelled speaker once. If there are no speaker labels, return an empty array.
- Restore genuinely sung missed chorus/hook lines ONLY when confident they belong at that gap in the recording (provide numeric "start" and "end" in seconds and "source_ids": []).
- Keep the song's original language and script (preserve mixed-language hooks such as English words in Korean/Japanese songs). Do not translate or romanize. For Chinese lyrics, always output Simplified Chinese characters (简体中文), never Traditional Chinese. Preserve contractions, colloquial forms, and natural Korean word spacing.
- Keep lines short and singable for karaoke (one short phrase per line: <= ~8 characters for Chinese, <= ~16 characters for Japanese, <= ~32 characters for Korean, <= ~45 characters for Latin languages). Only merge adjacent input lines if they share the same speaker label (or neither has one) and a single short phrase or word was broken mid-phrase; split multi-clause or long lines into separate lines referencing the same "source_ids".
- Return ONLY valid JSON matching the schema:
{"speaker_genders": [{"speaker": "spk:0", "gender": "male"}], "lines": [{"source_ids": [0], "speaker": "spk:0", "text": "corrected lyric line"}]}
where "start", "end", and "speaker" are optional. "start"/"end" are only needed when "source_ids" is empty ([]), and "speaker" is only included when speaker labels are present/confident.
`;

  const RESPONSE_SCHEMA = {
    type: "OBJECT",
    properties: {
      speaker_genders: {
        type: "ARRAY",
        items: {
          type: "OBJECT",
          properties: {
            speaker: { type: "STRING" },
            gender: { type: "STRING" },
          },
          required: ["speaker", "gender"],
        },
      },
      lines: {
        type: "ARRAY",
        items: {
          type: "OBJECT",
          properties: {
            source_ids: {
              type: "ARRAY",
              items: { type: "INTEGER" },
            },
            text: { type: "STRING" },
            speaker: { type: "STRING" },
            start: { type: "NUMBER" },
            end: { type: "NUMBER" },
          },
          required: ["source_ids", "text"],
        },
      },
    },
    required: ["lines"],
  };

  function round2(v) {
    return Math.round(Number(v || 0) * 100) / 100;
  }

  function buildPrompt(params) {
    const values = {
      title: params.title,
      artist: params.artist,
      language: params.language,
      duration: params.duration,
      audio_instruction: params.audioInstruction,
      reference_block: params.referenceBlock,
      input_json: params.inputJson,
    };
    return CORRECTION_PROMPT.replace(
      /\{(title|artist|language|duration|audio_instruction|reference_block|input_json)\}/g,
      (match, key) => String(values[key] !== undefined ? values[key] : match)
    );
  }

  function tryJsonPrefix(text, start) {
    let depth = 0;
    let inStr = false;
    let esc = false;
    for (let i = start; i < text.length; i++) {
      const c = text[i];
      if (inStr) {
        if (esc) esc = false;
        else if (c === "\\") esc = true;
        else if (c === '"') inStr = false;
        continue;
      }
      if (c === '"') inStr = true;
      else if (c === "{" || c === "[") depth++;
      else if (c === "}" || c === "]") {
        depth--;
        if (!depth) {
          try { return JSON.parse(text.slice(start, i + 1)); } catch (e) { return null; }
        }
      }
    }
    return null;
  }

  function extractJsonValue(text) {
    let raw = String(text || "").trim();
    if (raw.startsWith("```")) {
      raw = raw.replace(/^```(?:json)?\s*/i, "").replace(/\s*```$/, "");
    }
    for (let i = 0; i < raw.length; i++) {
      if (raw[i] === "{" || raw[i] === "[") {
        const parsed = tryJsonPrefix(raw, i);
        if (parsed !== null) return parsed;
      }
    }
    try { return JSON.parse(raw); } catch (e) { return null; }
  }

  function parseSpeakerGenders(data) {
    const out = {};
    if (!data || typeof data !== "object" || Array.isArray(data)) return out;
    const raw = data.speaker_genders;
    if (Array.isArray(raw)) {
      for (const item of raw) {
        if (!item || typeof item !== "object") continue;
        const label = item.speaker || item.speakerLabel || item.label;
        const gender = S.cleanSpeakerGender ? S.cleanSpeakerGender(item.gender) : "";
        if (label && gender) out[String(label)] = gender;
      }
    } else if (raw && typeof raw === "object") {
      for (const label of Object.keys(raw)) {
        const gender = S.cleanSpeakerGender ? S.cleanSpeakerGender(raw[label]) : "";
        if (label && gender) out[label] = gender;
      }
    }
    return out;
  }

  function redact(text) {
    return S.cleanError ? S.cleanError(text) : String(text || "").slice(0, 180);
  }

  async function requestCorrection(model, prompt, key, opts) {
    opts = opts || {};
    const parts = [];
    if (opts.audioBase64) {
      parts.push({
        inlineData: {
          mimeType: opts.audioMimeType || "audio/mp4",
          data: opts.audioBase64,
        },
      });
    }
    parts.push({ text: prompt });
    const body = JSON.stringify({
      contents: [{ parts: parts }],
      generationConfig: {
        temperature: 0,
        maxOutputTokens: 16384,
        responseMimeType: "application/json",
        responseSchema: RESPONSE_SCHEMA,
      },
    });
    const url = "https://generativelanguage.googleapis.com/v1beta/models/" +
      encodeURIComponent(model) + ":generateContent?key=" + encodeURIComponent(key);
    let resp;
    try {
      resp = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: body,
        signal: opts.signal,
      });
    } catch (e) {
      if (e && e.name === "AbortError") throw e;
      throw new Error("network error");
    }
    if (!resp.ok) {
      let detail = "";
      try {
        const raw = await resp.text();
        try {
          const parsed = JSON.parse(raw);
          detail = (parsed && parsed.error && parsed.error.message) || raw;
        } catch (e) {
          detail = raw;
        }
      } catch (e) { /* ignore */ }
      const err = new Error("HTTP " + resp.status + (detail ? ": " + String(detail).slice(0, 180) : ""));
      err.status = resp.status;
      throw err;
    }
    const data = await resp.json();
    const cand = (data.candidates || [])[0] || {};
    const partsOut = ((cand.content || {}).parts) || [];
    return partsOut.filter((p) => !p.thought).map((p) => p.text || "").join("");
  }

  async function correctGeminiWords(meta, words, opts) {
    opts = opts || {};
    if (!words || !words.length) return null;
    const key = S.sanitizeApiKey ? S.sanitizeApiKey(opts.apiKey) : String(opts.apiKey || "").trim();
    if (!key) return null;
    const inputLines = S.geminiPregroupWords(words);
    if (!inputLines.length) return null;

    const title = String((meta && meta.title) || opts.title || "");
    const artist = String((meta && meta.artist) || opts.artist || "");
    let language = String(
      opts.language || (meta && meta.llmParsed && meta.llmParsed.language) || ""
    );
    if (!language && typeof S.detectSongLanguage === "function") {
      const prefs = S.detectSongLanguage(title + " " + artist) || [];
      language = prefs[0] || "";
    }

    let lrcClean = String(opts.lrcText || "").trim();
    let ccClean = String(opts.ccText || "").trim();
    let refClean = "";
    let referenceBlock = "";
    if (lrcClean) {
      refClean = lrcClean;
      referenceBlock =
        "Reference lyrics (official/LRCLIB text; timing may differ from this " +
        "recording, and some sections may be cut or repeated differently):\n" +
        refClean + "\n";
    } else if (ccClean) {
      refClean = ccClean;
      referenceBlock =
        "Reference lyrics (YouTube manual CC captions; note that YouTube CC " +
        "sometimes translates mixed-language hooks into the main language " +
        "or includes non-lyric title/credit lines — always keep the original " +
        "sung words/language from the ASR/audio and ignore credits):\n" +
        refClean + "\n";
    }

    let duration = Number(opts.duration || (meta && meta.duration) || 0);
    if (!Number.isFinite(duration) || duration <= 0) {
      duration = Math.max(...words.map((w) => Number(w.end) || 0)) + 5;
    }

    const inp = inputLines.map((line) => {
      const entry = {
        id: line.id,
        start: round2(line.start),
        end: round2(line.end),
        text: String(line.text || ""),
      };
      const sp = S.cleanSpeaker ? S.cleanSpeaker(line.speaker) : "";
      if (sp) entry.speaker = sp;
      return entry;
    });

    const audioBase64 = opts.useAudio !== false ? String(opts.audioBase64 || "") : "";
    const audioInstruction = audioBase64
      ? "The recording's audio is attached. Listen carefully to verify the " +
        "actual sung words, distinguish spoken MV dialogue/noise from singing, " +
        "and confirm repeated or omitted sections."
      : "";
    const prompt = buildPrompt({
      title: title,
      artist: artist,
      language: language || "unknown",
      duration: duration ? String(round2(duration)) : "unknown",
      audioInstruction: audioInstruction,
      referenceBlock: referenceBlock,
      inputJson: JSON.stringify(inp),
    });

    const models = (opts.models && opts.models.length
      ? opts.models
      : (refClean ? REFERENCE_MODELS : CORRECTION_MODELS));
    let responseText = "";
    let usedModel = "";
    for (const model of models) {
      try {
        const text = await requestCorrection(model, prompt, key, {
          signal: opts.signal,
          audioBase64: audioBase64,
          audioMimeType: opts.audioMimeType,
        });
        if (text && text.trim()) {
          responseText = text;
          usedModel = model;
          break;
        }
      } catch (e) {
        if (e && e.name === "AbortError") throw e;
        console.warn("[sytktv-gemini-correct] model failed:", model, redact(e));
      }
    }
    if (!responseText) return null;

    const data = extractJsonValue(responseText);
    if (!data) {
      console.warn("[sytktv-gemini-correct] response was not valid JSON");
      return null;
    }
    const rawLines = Array.isArray(data) ? data : (Array.isArray(data.lines) ? data.lines : []);
    if (!rawLines.length) return null;
    const cleanedLines = rawLines.filter((line) => line && typeof line === "object");
    if (!cleanedLines.length) return null;

    const speakerGenders = parseSpeakerGenders(data);
    const mapped = S.geminiMapCorrectedLines(
      cleanedLines,
      inputLines,
      words,
      duration,
      language,
      { lrcText: refClean, speakerGenders: speakerGenders }
    );
    if (!mapped || !mapped.words || !mapped.words.length) return null;
    const origCount = words.length;
    const corrCount = mapped.words.length;
    if (corrCount < Math.max(1, Math.floor(origCount * 0.25)) ||
        corrCount > Math.max(20, origCount * 4)) {
      console.warn(
        "[sytktv-gemini-correct] corrected token count rejected:",
        corrCount, "vs ASR", origCount
      );
      return null;
    }
    console.info(
      "[sytktv-gemini-correct] corrected", origCount, "->", corrCount,
      "words via", usedModel, "speakers:", Object.keys(speakerGenders)
    );
    return {
      lines: S.geminiStructuredLinesToTuples(mapped.lines),
      structuredLines: mapped.lines,
      words: mapped.words,
      model: usedModel,
      speakerGenders: speakerGenders,
    };
  }

  Object.assign(S, {
    correctGeminiWords,
    geminiCorrectionPromptTemplate: CORRECTION_PROMPT,
    geminiCorrectionSchema: RESPONSE_SCHEMA,
    geminiCorrectionModels: CORRECTION_MODELS,
    geminiReferenceModels: REFERENCE_MODELS,
    geminiBuildCorrectionPrompt: buildPrompt,
  });
})(globalThis);
