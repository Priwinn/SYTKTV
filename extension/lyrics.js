// SYTKTV Lyrics providers: Musixmatch (guest-token flow, as in Spicetify
// Lyrics Plus forks) with LRCLIB fallback. Mirrors backend/services/*.py.
(function (global) {
  "use strict";

  function cleanTrackTitle(title) {
    let t = title || "";
    t = t.replace(/\s*[\(\[][^()\[\]]*(official|music video|mv|lyrics?|audio|visualizer|feat|ft\.?|with)[^()\[\]]*[\)\]]\s*$/i, "");
    t = t.replace(/\s*-\s+official.*$/i, "");
    t = t.replace(/\s*-\s+(feat|with|prod)\..*$/i, "");
    return t.trim() || title;
  }

  function cleanArtist(artist) {
    let a = artist || "";
    a = a.replace(/\s*-\s*topic\s*$/i, "");
    a = a.replace(/\s+(official|vevo)\s*$/i, "");
    a = a.replace(/\s*(official\s*)?(music|video)\s*$/i, "");
    return a.trim() || artist;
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

  async function fetchJson(url) {
    const resp = await fetch(url, { headers: { Accept: "application/json" } });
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
    const tokens = (s) => new Set((s || "").toLowerCase().match(/[a-z0-9]+/g) || []);
    const qTokens = tokens(expectedTitle);
    const mTokens = tokens(track.track_name || "");
    if (qTokens.size && mTokens.size && ![...qTokens].some((t) => mTokens.has(t))) {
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
          lines = parseLrc(bodyText);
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
    const attempts = [];
    const cleanTitle = cleanTrackTitle(meta.title || "");
    const cleanArtistVal = cleanArtist((meta.artist || "").split(",")[0]);
    attempts.push([cleanTitle, cleanArtistVal]);
    if (meta.title !== cleanTitle || meta.artist !== cleanArtistVal) {
      attempts.push([meta.title || "", meta.artist || ""]);
    }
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
    const synced = parseLrc(data.syncedLyrics || "");
    if (synced.length) return { synced: true, lines: synced, source: "lrclib" };
    const plain = (data.plainLyrics || "").trim();
    if (plain) {
      return { synced: false, lines: plain.split("\n").filter((l) => l.trim()).map((l) => [null, l.trim()]), source: "lrclib" };
    }
    return null;
  }

  async function fetchLrclib(meta) {
    const title = cleanTrackTitle(meta.title || "");
    const artist = cleanArtist((meta.artist || "").split(",")[0]);
    const params = new URLSearchParams({ track_name: title, artist_name: artist });
    const duration = meta.duration ? Math.round(meta.duration) : null;
    if (duration) params.set("duration", String(duration));
    try {
      const result = lrclibToResult(await fetchJson(`https://lrclib.net/api/get?${params}`));
      if (result) return result;
    } catch (e) { /* fall through to search */ }
    try {
      const results = await fetchJson(`https://lrclib.net/api/search?${params}`);
      if (Array.isArray(results) && results.length) {
        const score = (r) => {
          const hasSynced = !!((r.syncedLyrics || "").trim());
          const diff = duration ? Math.abs((r.duration || 0) - duration) : 0;
          return [hasSynced ? 0 : 1, diff];
        };
        results.sort((a, b) => {
          const sa = score(a), sb = score(b);
          return sa[0] - sb[0] || sa[1] - sb[1];
        });
        for (const candidate of results) {
          const result = lrclibToResult(candidate);
          if (result) return result;
        }
      }
    } catch (e) { /* no lyrics */ }
    return null;
  }

  async function fetchLyrics(meta, sourcePref) {
    const pref = ["auto", "musixmatch", "lrclib", "off"].includes(sourcePref) ? sourcePref : "auto";
    if (pref === "off") return null;
    if (pref === "lrclib") return fetchLrclib(meta);
    let mxm = null;
    try {
      mxm = await fetchMusixmatch(meta);
    } catch (e) { /* fall through */ }
    if (mxm || pref === "musixmatch") return mxm;
    return fetchLrclib(meta);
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
      if (idx < 0) idx = 0;
    } else if (autoScroll !== false && duration && Number.isFinite(duration) && duration > 0 && pos != null) {
      idx = Math.min(lines.length - 1, Math.max(0, Math.floor((pos / duration) * lines.length)));
    }
    let start = idx;
    let end = idx + 1;
    if (mode >= 2) end = idx + 2;
    if (mode >= 3) start = Math.max(0, idx - 1);
    const out = [];
    for (let i = start; i < Math.min(end, lines.length); i++) {
      out.push({ text: lines[i][1], current: i === idx });
    }
    return out;
  }

  global.SYTKTVLyrics = {
    fetchLyrics,
    _internals: { cleanTrackTitle, cleanArtist, parseLrc, fetchMusixmatch, fetchLrclib, pickLine },
  };
})(globalThis);
