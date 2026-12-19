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

  function ensureStyle() {
    if (document.getElementById(STYLE_ID)) return;
    const style = document.createElement("style");
    style.id = STYLE_ID;
    style.textContent = [
      "#sytktv-lyrics-overlay{position:absolute;left:0;width:100%;bottom:16%;text-align:center;pointer-events:none;z-index:70;font-family:Roboto,Arial,sans-serif}",
      ".sytktv-lines{display:flex;flex-direction:column;align-items:center;gap:.14em}",
      ".sytktv-lyric{display:inline-block;position:relative;z-index:0;max-width:100%;overflow-wrap:break-word;color:rgba(255,255,255,.72);line-height:1.35;text-shadow:-.04em 0 0 rgba(0,0,0,.9),.04em 0 0 rgba(0,0,0,.9),0 -.04em 0 rgba(0,0,0,.9),0 .04em 0 rgba(0,0,0,.9),-.04em -.04em 0 rgba(0,0,0,.9),.04em -.04em 0 rgba(0,0,0,.9),-.04em .04em 0 rgba(0,0,0,.9),.04em .04em 0 rgba(0,0,0,.9),0 2px 6px rgba(0,0,0,.95),0 0 14px rgba(0,0,0,.8);white-space:pre-line;background:rgba(0,0,0,.45);padding:.08em .45em;border-radius:.3em}",
      ".sytktv-lyric.current{color:#fff;font-weight:600}",
      ".sytktv-lyric-sung{position:absolute;left:0;top:0;width:100%;height:100%;box-sizing:border-box;padding:.08em .45em;overflow:hidden;color:#60a5fa;text-shadow:-.04em 0 0 rgba(29,78,216,.95),.04em 0 0 rgba(29,78,216,.95),0 -.04em 0 rgba(29,78,216,.95),0 .04em 0 rgba(29,78,216,.95),-.04em -.04em 0 rgba(29,78,216,.95),.04em -.04em 0 rgba(29,78,216,.95),-.04em .04em 0 rgba(29,78,216,.95),.04em .04em 0 rgba(29,78,216,.95),0 0 .18em rgba(59,130,246,.65);pointer-events:none}",
      ".sytktv-lyric-sung rt{color:#93c5fd}",
      ".sytktv-lyric ruby{ruby-position:above}",
      ".sytktv-lyric rt{font-weight:400;color:rgba(255,255,255,.62);white-space:nowrap;line-height:1}",
      ".sytktv-lyric.current rt{color:rgba(255,255,255,.88)}",
      ".sytktv-controls{position:absolute;bottom:-56px;left:50%;transform:translateX(-50%);display:flex;gap:8px;align-items:center;opacity:0;transition:opacity .15s;pointer-events:none;white-space:nowrap}",
      "#sytktv-lyrics-overlay:hover .sytktv-controls, #sytktv-lyrics-overlay.show-controls .sytktv-controls{opacity:1}",
      ".sytktv-controls button{pointer-events:auto;background:rgba(0,0,0,.55);color:#fff;border:1px solid rgba(255,255,255,.25);border-radius:12px;padding:6px 16px;font-size:24px;cursor:pointer}",
      ".sytktv-controls button:hover{background:rgba(0,0,0,.85)}",
      ".sytktv-controls button.active{background:rgba(255,255,255,.85);color:#111}",
      ".sytktv-controls select{pointer-events:auto;background:rgba(0,0,0,.55);color:#fff;border:1px solid rgba(255,255,255,.25);border-radius:12px;padding:6px 12px;font-size:24px;cursor:pointer;max-width:380px}",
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
    if (sig !== state.lastSig) {
      state.lastSig = sig;
      const scale = state.settings.size || 1.0;
      const romaji = globalThis.SYTKTVRomaji;
      const esc = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
      linesEl.innerHTML = windowLines
        .map((l) => {
          const px = Math.round((l.current ? 28 : 20) * scale);
          const body =
            l.words && l.words.length
              ? l.words.map((w) => `<span class="sytktv-word">${romaji ? romaji.annotate(w.text) : esc(w.text)}</span>`).join("")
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
          return `<div class="sytktv-lyric${l.current ? " current" : ""}" style="font-size:${px}px">${body}${sung}</div>`;
        })
        .join("");
    }
    applyProgressClip(windowLines.find((l) => l.current));
  }

  // Move the karaoke clip edge for the current entry (style write only,
  // no DOM rebuild). Called from renderLines and the rAF fast loop.
  function applyProgressClip(cur) {
    if (state.settings.highlight === false || !cur || cur.progress == null) return;
    const box = document.getElementById(OVERLAY_ID);
    const sungEl = box && box.querySelector(".sytktv-lyric.current .sytktv-lyric-sung");
    if (!sungEl) return;
    const pct = Math.round(Math.min(1, Math.max(0, cur.progress)) * 100);
    const clip = `inset(0 ${100 - pct}% 0 0)`;
    if (sungEl.style.clipPath !== clip) sungEl.style.clipPath = clip;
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
          applyProgressClip(wl.find((l) => l.current));
        }
      }
    } catch (e) { /* never let the loop die */ }
    requestAnimationFrame(progressLoop);
  }

  Object.assign(C, { renderLines, progressLoop });
})();
