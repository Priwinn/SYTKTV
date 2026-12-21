// SYTKTV Lyrics content script rendering: overlay/pill DOM, styles, source
// label refresh integration, lyric HTML rendering, and rAF progress sweep.
(function () {
  "use strict";
  const C = globalThis.__sytktvContentParts || (globalThis.__sytktvContentParts = {});
  const {
    state, STYLE_ID, OVERLAY_ID, PILL_ID, effectiveOffsetMs, getVideoEl,
    onControlsClick, onOffsetPointerDown, onSourceChange,
    refreshSourceOptions, refreshControlLabels,
  } = C;

  const CONTROLS_HTML =
    '<div class="sytktv-controls">' +
    '<button data-action="hide" title="Hide lyrics (this video)">×</button>' +
    '<select data-action-source title="Lyrics source for this video"><option value="">Auto</option></select>' +
    '<button data-action="mode" title="Lines shown">1 line</button>' +
    '<button data-action="sizeDown" title="Smaller">A−</button>' +
    '<button data-action="sizeUp" title="Larger">A+</button>' +
    '<button data-action="offsetDown" title="Lyrics earlier">−250ms</button>' +
    '<span class="sytktv-offset-val">0 ms</span>' +
    '<button data-action="offsetUp" title="Lyrics later">+250ms</button>' +
    '<button data-action="autoscroll" title="Auto-scroll plain lyrics">⇅</button>' +
    '<button data-action="highlight" title="Karaoke highlight progress">✦</button>' +
    "</div>";

  const BORDER_SHADOW =
    "-.04em 0 0 VAR,.04em 0 0 VAR,0 -.04em 0 VAR,0 .04em 0 VAR," +
    "-.04em -.04em 0 VAR,.04em -.04em 0 VAR,-.04em .04em 0 VAR,.04em .04em 0 VAR";
  function _shadow(borderVar) {
    return BORDER_SHADOW.replace(/VAR/g, borderVar);
  }

  function ensureStyle() {
    if (document.getElementById(STYLE_ID)) return;
    const style = document.createElement("style");
    style.id = STYLE_ID;
    style.textContent = [
      "#sytktv-lyrics-overlay{position:absolute;left:0;width:100%;bottom:16%;text-align:center;pointer-events:none;z-index:70;font-family:Roboto,Arial,sans-serif}",
      ".sytktv-lines{display:flex;flex-direction:column;align-items:center;gap:.14em}",
      ".sytktv-lyric{display:inline-block;position:relative;z-index:0;max-width:100%;overflow-wrap:break-word;color:var(--spk-base,rgba(255,255,255,.72));line-height:1.35;text-shadow:" + _shadow("var(--spk-border,rgba(0,0,0,.9))") + ",0 2px 6px rgba(0,0,0,.95),0 0 14px rgba(0,0,0,.8);white-space:pre-line;background:rgba(0,0,0,.45);padding:.08em .45em;border-radius:.3em}",
      ".sytktv-lyric.current{color:var(--spk-base,#fff);font-weight:600}",
      ".sytktv-lyric .sytktv-word{color:var(--spk-base,inherit)}",
      ".sytktv-lyric .sytktv-word[data-spk]{text-shadow:" + _shadow("var(--spk-border)") + ",0 2px 6px rgba(0,0,0,.95),0 0 14px var(--spk-glow,rgba(0,0,0,.8))}",
      ".sytktv-lyric-sung{position:absolute;left:0;top:0;width:100%;height:100%;box-sizing:border-box;padding:.08em .45em;overflow:hidden;color:var(--spk-hi,#60a5fa);text-shadow:" + _shadow("var(--spk-border,#1d4ed8)") + ",0 0 .18em var(--spk-glow,rgba(59,130,246,.65));pointer-events:none}",
      ".sytktv-lyric-sung .sytktv-word{color:var(--spk-hi,#60a5fa)}",
      ".sytktv-lyric-sung .sytktv-word[data-spk]{text-shadow:" + _shadow("var(--spk-border)") + ",0 2px 6px rgba(0,0,0,.95),0 0 14px var(--spk-glow,rgba(59,130,246,.65))}",
      ".sytktv-lyric-sung rt{color:var(--spk-hi,#93c5fd)}",
      ".sytktv-lyric .sytktv-word[data-spk] rt{color:inherit;opacity:.72}",
      ".sytktv-lyric ruby{ruby-position:above}",
      ".sytktv-lyric rt{font-weight:400;color:rgba(255,255,255,.62);white-space:nowrap;line-height:1}",
      ".sytktv-lyric.current rt{color:rgba(255,255,255,.88)}",
      ".sytktv-controls{position:absolute;bottom:-56px;left:50%;transform:translateX(-50%);display:flex;gap:8px;align-items:center;opacity:0;transition:opacity .15s;pointer-events:none;white-space:nowrap}",
      "#sytktv-lyrics-overlay:hover .sytktv-controls, #sytktv-lyrics-overlay.show-controls .sytktv-controls{opacity:1}",
      ".sytktv-controls button{pointer-events:auto;background:rgba(0,0,0,.55);color:#fff;border:1px solid rgba(255,255,255,.25);border-radius:12px;padding:6px 16px;font-size:24px;cursor:pointer}",
      ".sytktv-controls button:hover{background:rgba(0,0,0,.85)}",
      ".sytktv-controls button.active{background:rgba(255,255,255,.85);color:#111}",
      ".sytktv-controls select{pointer-events:auto;background:rgba(0,0,0,.55);color:#fff;border:1px solid rgba(255,255,255,.25);border-radius:12px;padding:6px 12px;font-size:24px;cursor:pointer;max-width:380px}",
      ".sytktv-controls button:focus:not(:focus-visible),.sytktv-controls select:focus:not(:focus-visible),#sytktv-lyrics-show:focus:not(:focus-visible){outline:none}",
      ".sytktv-offset-val{color:#fff;font-size:24px;text-shadow:0 1px 4px #000;min-width:104px}",
      "#sytktv-lyrics-show{position:absolute;right:14px;bottom:16%;z-index:70;pointer-events:auto;background:rgba(0,0,0,.55);color:#fff;border:1px solid rgba(255,255,255,.3);border-radius:999px;padding:10px 22px;font-size:20px;cursor:pointer;font-family:Roboto,Arial,sans-serif}",
      "#sytktv-lyrics-show:hover{background:rgba(0,0,0,.85)}",
    ].join("\n");
    document.documentElement.appendChild(style);
  }

  function playerElement() {
    return (
      document.querySelector("#movie_player") ||
      document.querySelector("#shorts-player") ||
      document.querySelector("ytd-player") ||
      document.body
    );
  }

  function ensureOverlay() {
    ensureStyle();
    const player = playerElement();
    let box = document.getElementById(OVERLAY_ID);
    if (!box || box.parentElement !== player) {
      if (box) box.remove();
      box = document.createElement("div");
      box.id = OVERLAY_ID;
      box.innerHTML = CONTROLS_HTML + '<div class="sytktv-lines"></div>';
      box.addEventListener("click", onControlsClick);
      box.addEventListener("pointerdown", onOffsetPointerDown);
      box.addEventListener("change", onSourceChange);
      player.appendChild(box);
      state.lastSig = null; // fresh box must be repopulated
      if (state.videoId) refreshSourceOptions(state.videoId);
    }
    let pill = document.getElementById(PILL_ID);
    if (!pill || pill.parentElement !== player) {
      if (pill) pill.remove();
      pill = document.createElement("button");
      pill.id = PILL_ID;
      pill.textContent = "♪ Lyrics";
      pill.title = "Show lyrics";
      pill.addEventListener("click", () => {
        state.hidden = false;
        state.lastSig = null;
      });
      pill.style.display = "none";
      player.appendChild(pill);
    }
    return { box, pill };
  }

  function _isNoSpaceChar(ch) {
    return /[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]/.test(ch || "");
  }

  function _hasHangul(text) {
    return /[\uac00-\ud7af]/.test(text || "");
  }

  function _wordSeparator(prev, word, lineHasHangul) {
    if (/^[,.;:!?%)}\]\u3002\uff0c\u3001\uff01\uff1f\uff1b\uff1a\u300d\u300f\u3011\uff09]/.test(word)) return "";
    const last = prev.slice(-1);
    const first = word.charAt(0);
    if (!lineHasHangul && !_hasHangul(word) && _isNoSpaceChar(last) && _isNoSpaceChar(first)) return "";
    return " ";
  }

  function _themeStyle(theme) {
    return "--spk-base:" + theme.base + ";--spk-hi:" + theme.highlight +
      ";--spk-border:" + theme.border + ";--spk-glow:" + theme.glow + ";";
  }

  function _wordTheme(word, lineSpeaker, themes) {
    const S = globalThis.SYTKTVSpeakers;
    if (!S || !themes) return null;
    const label = (word && word.speaker) || lineSpeaker || "";
    return label ? S.speakerTheme(themes, label) : null;
  }

  function _renderWordBody(words, lineText, esc, romaji, themes, lineSpeaker) {
    const raw = words.map((w) => w.text || "").join("");
    const normSpaces = (s) => String(s || "").replace(/\s+/g, " ").trim();
    if (normSpaces(raw) === normSpaces(lineText)) {
      // Word texts already carry the correct spacing (LRCLIB/CC style).
      return words
        .map((w) => {
          const theme = _wordTheme(w, lineSpeaker, themes);
          const attr = theme ? ' data-spk="1" style="' + _themeStyle(theme) + '"' : "";
          return `<span class="sytktv-word"${attr}>${romaji ? romaji.annotate(w.text) : esc(w.text || "")}</span>`;
        })
        .join("");
    }
    // Discrete word tokens (Gemini style): insert separators using the same
    // rules as the backend (space for Korean/English, no space for ja/zh CJK).
    const lineHasHangul = words.some((w) => _hasHangul(w.text));
    let out = "";
    for (let i = 0; i < words.length; i++) {
      const text = words[i].text || "";
      if (i > 0) out += esc(_wordSeparator(words[i - 1].text || "", text, lineHasHangul));
      const theme = _wordTheme(words[i], lineSpeaker, themes);
      const attr = theme ? ' data-spk="1" style="' + _themeStyle(theme) + '"' : "";
      out += `<span class="sytktv-word"${attr}>${romaji ? romaji.annotate(text) : esc(text)}</span>`;
    }
    return out;
  }

  function renderLines() {
    const { box, pill } = ensureOverlay();
    if (!state.settings.enabled) {
      box.style.display = "none";
      pill.style.display = "none";
      return;
    }
    if (state.hidden) {
      box.style.display = "none";
      pill.style.display = "";
      return;
    }
    box.style.display = "";
    pill.style.display = "none";
    refreshControlLabels(box);

    const lyrics = state.lyrics;
    if (!lyrics || !lyrics.lines || !lyrics.lines.length) {
      // Show a notice once the fetch for this video has finished (and
      // found nothing) instead of leaving a mysteriously empty overlay.
      if (!state.loadDone) return;
      const linesEl = box.querySelector(".sytktv-lines");
      if (!linesEl) return;
      const sig = "__nolyrics__|" + (state.settings.size || 1);
      if (sig === state.lastSig) return;
      state.lastSig = sig;
      const px = Math.round(16 * (state.settings.size || 1));
      linesEl.innerHTML = `<div class="sytktv-lyric" style="font-size:${px}px">♪ No lyrics found for this video</div>`;
      return;
    }
    const video = getVideoEl();
    const pos = video ? video.currentTime : 0;
    const duration = video && Number.isFinite(video.duration) ? video.duration : null;
    const effectivePos = Math.max(0, pos - effectiveOffsetMs() / 1000);
    const windowLines = globalThis.SYTKTVLyrics._internals.pickLine(
      lyrics,
      effectivePos,
      duration,
      state.settings.mode,
      state.settings.autoScroll
    );
    const sig =
      windowLines.map((l) => (l.current ? ">" : "<") + l.text).join("\u0000") +
      "|" + state.settings.mode + "|" + state.settings.size + "|" + (state.settings.highlight !== false ? 1 : 0);
    const linesEl = box.querySelector(".sytktv-lines");
    if (!linesEl) return;
    const SpeakerHelpers = globalThis.SYTKTVSpeakers;
    const themes = SpeakerHelpers && SpeakerHelpers.buildSpeakerThemes
      ? SpeakerHelpers.buildSpeakerThemes(lyrics.lines)
      : null;
    if (sig !== state.lastSig) {
      state.lastSig = sig;
      const scale = state.settings.size || 1.0;
      const romaji = globalThis.SYTKTVRomaji;
      const esc = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
      linesEl.innerHTML = windowLines
        .map((l) => {
          const px = Math.round((l.current ? 28 : 20) * scale);
          const theme = SpeakerHelpers && themes && l.speaker
            ? SpeakerHelpers.speakerTheme(themes, l.speaker)
            : null;
          const body =
            l.words && l.words.length
              ? _renderWordBody(l.words, l.text, esc, romaji, themes, l.speaker)
              : romaji
                ? romaji.annotate(l.text)
                : esc(l.text);
          // Karaoke wipe: a duplicate blue layer clipped by a moving
          // vertical edge (clip-path), so glyphs turn blue mid-character
          // as the edge passes. Updated per tick below without rebuilds.
          const sung =
            l.current && state.settings.highlight !== false && l.progress != null
              ? `<span class="sytktv-lyric-sung" aria-hidden="true">${body}</span>`
              : "";
          const speakerAttrs = theme ? ' data-spk="1"' : "";
          const style = "font-size:" + px + "px;" + (theme ? _themeStyle(theme) : "");
          return `<div class="sytktv-lyric${l.current ? " current" : ""}"${speakerAttrs} style="${style}">${body}${sung}</div>`;
        })
        .join("");
    }
    applyProgressClip(windowLines);
  }

  // Move the karaoke clip edge for every current entry (overlap clusters can
  // have several simultaneous current lines), using style writes only — no
  // DOM rebuild. Called from renderLines and the rAF fast loop.
  function applyProgressClip(entries) {
    if (state.settings.highlight === false || !entries || !entries.length) return;
    const box = document.getElementById(OVERLAY_ID);
    if (!box) return;
    const currentEls = box.querySelectorAll(".sytktv-lyric.current");
    let ci = 0;
    for (const entry of entries) {
      if (!entry || !entry.current) continue;
      const el = currentEls[ci++];
      if (!el) continue;
      const sungEl = el.querySelector(".sytktv-lyric-sung");
      if (!sungEl || entry.progress == null) continue;
      const pct = Math.round(Math.min(1, Math.max(0, entry.progress)) * 100);
      const clip = `inset(0 ${100 - pct}% 0 0)`;
      if (sungEl.style.clipPath !== clip) sungEl.style.clipPath = clip;
    }
  }

  // Fast progress loop: the 100ms tick is too coarse for a smooth wipe
  // (10fps steps). rAF runs at display refresh while the tab is visible
  // and pauses automatically when hidden — and only recomputes the
  // pickLine window + clip style, no DOM rebuilds or metadata queries.
  function progressLoop() {
    try {
      if (state.lyrics && state.lyrics.synced && state.settings.enabled && !state.hidden && state.settings.highlight !== false) {
        const video = getVideoEl();
        if (video) {
          const effectivePos = Math.max(0, video.currentTime - effectiveOffsetMs() / 1000);
          const wl = globalThis.SYTKTVLyrics._internals.pickLine(
            state.lyrics,
            effectivePos,
            video.duration || null,
            state.settings.mode,
            state.settings.autoScroll
          );
          applyProgressClip(wl);
        }
      }
    } catch (e) { /* never let the loop die */ }
    requestAnimationFrame(progressLoop);
  }

  Object.assign(C, { renderLines, progressLoop });
})();
