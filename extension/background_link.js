// SYTKTV app link (service worker): long-polls the SYTKTV app for commands
// and runs them in the one tab the app opened for songs. No other tab is
// ever navigated, paused or closed. Also forwards playback reports from the
// content scripts (content_link.js) to the app.
(function () {
  "use strict";
  if (typeof chrome === "undefined" || !chrome.runtime || !chrome.runtime.onConnect
    || !chrome.tabs || !chrome.windows || !chrome.storage) return;

  const APP = "http://127.0.0.1:8765/sytktv";
  const PORT_NAME = "sytktv-tab";
  const STORE_KEY = "sytktvLink";
  const VIDEO_ID = /^[\w-]{11}$/;
  const YOUTUBE_URL = /^https:\/\/([\w-]+\.)*youtube\.com\//;
  const CFG = Object.assign({
    minBackoffMs: 2000,
    maxBackoffMs: 15000,
    fetchTimeoutMs: 30000,
    reportMs: 15000, // for the song's page to appear
    controlMs: 8000, // for a content script to answer
    adoptSlackMs: 2000,
  }, globalThis.SYTKTV_LINK_CONFIG || {});

  const tabs = new Map(); // tabId -> { port, videoId, loadedAt }
  const waiting = new Map(); // control id -> resolve
  let controlSeq = 0;

  // Everything that must survive a restart of the service worker.
  const S = {
    clientId: "",
    managed: null, // { tabId, videoId, fill, over: the song ended or failed }
    pending: null, // the open command that waits for its page
    discard: [], // tabs opened for songs that were skipped meanwhile
    seen: [], // ids of commands received, newest last
    outbox: [], // results the app has not received yet
    windows: {}, // windowId -> window state before full screen
    escaped: "", // video the user left full screen on
  };

  const ready = (async () => {
    const stored = await chrome.storage.session.get(STORE_KEY);
    Object.assign(S, (stored && stored[STORE_KEY]) || {});
    if (!S.clientId) {
      const bytes = crypto.getRandomValues(new Uint8Array(12));
      S.clientId = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
    }
    await save();
    if (S.pending) {
      delete S.pending.matched; // a restart cut the check short: run it again
      armDeadline();
    }
  })();

  function save() {
    return chrome.storage.session.set({ [STORE_KEY]: S });
  }

  // --- poll loop (only ever one) -------------------------------------------
  let looping = false;
  let inflight = null; // { controller, flushed }
  let wake = null;
  let receiptDue = false;

  function shouldPoll() {
    return tabs.size > 0 || !!S.pending || S.outbox.length > 0 || receiptDue;
  }

  // Start the loop, or make a running one poll (again) now.
  function poke() {
    if (wake) wake();
    if (!looping && shouldPoll()) loop();
  }

  // Something to tell the app: replace the held request with a new one.
  function flush() {
    if (inflight) {
      inflight.flushed = true;
      inflight.controller.abort();
    }
    poke();
  }

  function sleep(ms) {
    return new Promise((resolve) => {
      const timer = setTimeout(done, ms);
      function done() {
        clearTimeout(timer);
        wake = null;
        resolve();
      }
      wake = done;
    });
  }

  async function loop() {
    if (looping) return;
    looping = true;
    let backoff = CFG.minBackoffMs;
    try {
      await ready;
      while (shouldPoll()) {
        const request = { controller: new AbortController(), flushed: false };
        try {
          await pollOnce(request);
          backoff = CFG.minBackoffMs;
        } catch (e) {
          if (request.flushed) continue;
          await save(); // an API call keeps the worker alive while the app is away
          await sleep(backoff);
          backoff = Math.min(backoff * 2, CFG.maxBackoffMs);
        }
      }
    } finally {
      looping = false;
    }
    if (shouldPoll()) loop();
  }

  async function pollOnce(request) {
    expirePending();
    await save();
    const sent = S.outbox.slice();
    const body = JSON.stringify({
      clientId: S.clientId,
      version: chrome.runtime.getManifest().version,
      tab: S.managed ? { tabId: S.managed.tabId, videoId: S.managed.videoId } : null,
      seen: S.seen,
      results: sent,
    });
    inflight = request;
    receiptDue = false;
    const timer = setTimeout(() => request.controller.abort(), CFG.fetchTimeoutMs);
    try {
      const response = await fetch(APP + "/poll", {
        method: "POST",
        headers: { "Content-Type": "text/plain" },
        body,
        signal: request.controller.signal,
      });
      if (!response.ok) throw new Error("HTTP " + response.status);
      const data = await response.json();
      S.outbox = S.outbox.filter((r) => !sent.includes(r));
      for (const command of (data && data.commands) || []) accept(command);
    } finally {
      clearTimeout(timer);
      inflight = null;
    }
  }

  // --- commands --------------------------------------------------------------
  let chain = Promise.resolve(); // commands run in the order received

  function accept(command) {
    if (!command || typeof command.id !== "string" || S.seen.includes(command.id)) return;
    S.seen.push(command.id);
    if (S.seen.length > 50) S.seen.shift();
    receiptDue = true;
    const arrived = Date.now();
    chain = chain.then(() => run(command, arrived)).catch((e) => {
      finish(command.id, { ok: false, error: "failed: " + String((e && e.message) || e).slice(0, 100) });
    });
  }

  function finish(id, result) {
    S.outbox.push({ id, ...result });
    save();
    flush();
  }

  async function run(command, arrived) {
    if (command.cmd === "open") return open(command, arrived);
    if (command.cmd === "close") return close(command);
    if (["pause", "resume", "toggle"].includes(command.cmd)) {
      const tab = await ownTab();
      if (!tab) return finish(command.id, { ok: false, error: "no-tab" });
      const reply = await control(tab.id, command.cmd);
      return finish(command.id, reply.ok ? { ok: true, paused: !!reply.paused } : { ok: false, error: "no-reply" });
    }
    finish(command.id, { ok: false, error: "bad-request" });
  }

  // The managed tab, if it still exists and still shows YouTube. Its address
  // is only visible to us on sites we have host access to.
  async function ownTab() {
    if (!S.managed) return null;
    let tab = null;
    try {
      tab = await chrome.tabs.get(S.managed.tabId);
    } catch (e) { /* closed */ }
    if (tab && YOUTUBE_URL.test(tab.pendingUrl || tab.url || "")) return tab;
    if (tab) await restoreWindow(tab.windowId);
    S.managed = null; // gone, or the user took it elsewhere
    return null;
  }

  // Give up waiting for a previous open. A browser tab it started is closed
  // when it turns up.
  function abandonPending() {
    const p = S.pending;
    if (!p) return;
    S.pending = null;
    if (p.adopt) S.discard.push({ videoId: p.videoId, since: p.since, until: Date.now() + CFG.reportMs });
    finish(p.id, { ok: false, error: "superseded" });
  }

  async function open(command, arrived) {
    const videoId = String(command.videoId || "");
    if (!VIDEO_ID.test(videoId)) return finish(command.id, { ok: false, error: "bad-request" });
    abandonPending();
    if (S.escaped !== videoId) S.escaped = "";
    const fill = command.fullscreen === true && S.escaped !== videoId;
    const adopt = command.adopt === true;
    const since = adopt ? arrived - (Number(command.ageMs) || 0) : Date.now();
    S.pending = { id: command.id, videoId, fill, adopt, since, deadline: since + CFG.reportMs };
    armDeadline();
    if (!adopt) {
      // The address is always built here, never taken from the app.
      const url = "https://www.youtube.com/watch?v=" + videoId;
      let tab = await ownTab();
      if (tab) {
        tab = await chrome.tabs.update(tab.id, { url, active: true });
      } else {
        try {
          tab = await chrome.tabs.create({ url, active: true });
        } catch (e) { // no window open
          tab = (await chrome.windows.create({ url })).tabs[0];
        }
      }
      S.managed = { tabId: tab.id, videoId, fill };
      await showWindow(tab.windowId, fill);
    }
    await save();
    for (const tabId of tabs.keys()) match(tabId);
  }

  async function close(command) {
    abandonPending();
    const tab = await ownTab();
    S.managed = null;
    if (tab) {
      await chrome.tabs.remove(tab.id);
      await restoreWindow(tab.windowId);
    }
    S.escaped = "";
    finish(command.id, { ok: true, closed: !!tab });
  }

  let deadlineTimer = null;
  function armDeadline() {
    clearTimeout(deadlineTimer);
    deadlineTimer = setTimeout(expirePending, Math.max(0, S.pending.deadline - Date.now()) + 10);
  }

  function expirePending() {
    const p = S.pending;
    if (!p || p.matched || Date.now() < p.deadline) return;
    S.pending = null;
    finish(p.id, { ok: false, error: "no-report" });
  }

  // A content script reported its video: is it the one we wait for?
  async function match(tabId) {
    const info = tabs.get(tabId);
    if (!info || !info.videoId) return;
    const fresh = (since) => info.loadedAt >= since - CFG.adoptSlackMs;
    S.discard = S.discard.filter((d) => d.until > Date.now());
    const stale = S.discard.findIndex((d) => d.videoId === info.videoId && fresh(d.since));
    if (stale >= 0 && !(S.managed && S.managed.tabId === tabId)) {
      S.discard.splice(stale, 1);
      try { await chrome.tabs.remove(tabId); } catch (e) { /* closed */ }
      return;
    }
    const p = S.pending;
    if (!p || p.matched || info.videoId !== p.videoId || !fresh(p.since)) return;
    if (!p.adopt && !(S.managed && S.managed.tabId === tabId)) return;
    p.matched = true;
    if (p.adopt) {
      // An earlier song tab (e.g. from before an app restart) stays open,
      // but must not keep playing.
      const old = await ownTab();
      if (old && old.id !== tabId) control(old.id, "pause");
      S.managed = { tabId, videoId: p.videoId, fill: p.fill };
      const tab = await chrome.tabs.update(tabId, { active: true });
      await showWindow(tab.windowId, p.fill);
    }
    await save();
    present(tabId);
    const reply = await control(tabId, "start");
    if (S.pending !== p) return; // skipped meanwhile
    S.pending = null;
    if (reply.failed) finish(p.id, { ok: false, error: "unavailable" });
    else finish(p.id, { ok: true, videoId: p.videoId, blocked: !!reply.blocked });
  }

  // --- full screen -----------------------------------------------------------
  async function showWindow(windowId, fill) {
    try {
      const win = await chrome.windows.get(windowId);
      await chrome.windows.update(windowId, { focused: true });
      if (!fill) return;
      if (!(windowId in S.windows) && win.state !== "fullscreen") S.windows[windowId] = win.state;
      await chrome.windows.update(windowId, { state: "fullscreen" });
    } catch (e) { /* the song still plays */ }
  }

  async function restoreWindow(windowId) {
    const state = S.windows[windowId];
    if (!state) return;
    delete S.windows[windowId];
    try {
      const win = await chrome.windows.get(windowId);
      if (win.state === "fullscreen") await chrome.windows.update(windowId, { state });
    } catch (e) { /* window closed with the tab */ }
  }

  // --- content scripts -------------------------------------------------------
  function post(tabId, message) {
    const info = tabs.get(tabId);
    if (!info) return false;
    try {
      info.port.postMessage(message);
      return true;
    } catch (e) {
      return false;
    }
  }

  // Tell a tab whether to fill its window with the video.
  function present(tabId) {
    post(tabId, { type: "present", on: !!(S.managed && S.managed.tabId === tabId && S.managed.fill) });
  }

  function control(tabId, action) {
    const id = ++controlSeq;
    return new Promise((resolve) => {
      const done = (reply) => {
        clearTimeout(timer);
        waiting.delete(id);
        resolve(reply);
      };
      const timer = setTimeout(done, CFG.controlMs, { ok: false });
      waiting.set(id, done);
      if (!post(tabId, { type: "control", id, action })) done({ ok: false });
    });
  }

  function postPosition(report) {
    fetch(APP + "/position", {
      method: "POST",
      headers: { "Content-Type": "text/plain" },
      body: JSON.stringify(report),
    }).catch(() => {}); // the app is not running
  }

  function forward(tabId, report) {
    const m = S.managed;
    // Another tab showing the song must not steer the app.
    if (m && m.tabId !== tabId && report.videoId === m.videoId) return;
    if (m && m.tabId === tabId && report.videoId === m.videoId && (report.ended || report.failed)) {
      m.over = true; // whatever the page does next is YouTube's autoplay
      save();
    }
    postPosition(report);
  }

  // The user took the song tab away: stop managing it, and tell the app so
  // that it moves on (unless the song was over anyway).
  function lose() {
    const m = S.managed;
    S.managed = null;
    if (!m.over) postPosition({ videoId: m.videoId, closed: true });
  }

  // The song tab shows something else than the song (videoId "" for a page
  // without one). While an open is pending, that is the app's own doing.
  async function checkLeft(tabId, videoId) {
    const m = S.managed;
    if (!m || m.tabId !== tabId || S.pending || m.over || videoId === m.videoId) return;
    lose();
    present(tabId);
    control(tabId, "pause"); // or it would play over the next song
    try {
      await restoreWindow((await chrome.tabs.get(tabId)).windowId);
    } catch (e) { /* closed */ }
    await save();
  }

  async function onMessage(tabId, msg) {
    await ready;
    const info = tabs.get(tabId);
    if (!info || !msg) return;
    poke(); // ends a back-off: the app may be running now
    if (msg.type === "hello") {
      info.videoId = msg.videoId || "";
      info.loadedAt = Number(msg.loadedAt) || 0;
      present(tabId);
      await chain; // the open command may still be creating this tab
      await match(tabId);
      await checkLeft(tabId, info.videoId);
      poke();
    } else if (msg.type === "position" && msg.report) {
      forward(tabId, msg.report);
      await checkLeft(tabId, msg.report.videoId);
    } else if (msg.type === "reply") {
      const done = waiting.get(msg.id);
      if (done) done(msg);
    } else if (msg.type === "escape") {
      const m = S.managed;
      if (!m || m.tabId !== tabId) return;
      m.fill = false;
      S.escaped = m.videoId;
      present(tabId);
      try {
        await restoreWindow((await chrome.tabs.get(tabId)).windowId);
      } catch (e) { /* closed */ }
      await save();
    }
  }

  chrome.runtime.onConnect.addListener((port) => {
    if (!port || port.name !== PORT_NAME || !port.sender || !port.sender.tab) return;
    const tabId = port.sender.tab.id;
    tabs.set(tabId, { port, videoId: "", loadedAt: 0 });
    port.onMessage.addListener((msg) => {
      // A page that was navigated away from has nothing more to say.
      const info = tabs.get(tabId);
      if (info && info.port === port) onMessage(tabId, msg);
    });
    port.onDisconnect.addListener(() => {
      const info = tabs.get(tabId);
      if (info && info.port === port) tabs.delete(tabId);
    });
    poke();
  });

  chrome.tabs.onRemoved.addListener(async (tabId, removeInfo) => {
    await ready;
    tabs.delete(tabId);
    // Our own close has let go of the tab before removing it.
    if (!S.managed || S.managed.tabId !== tabId) return;
    const p = S.pending;
    if (!p) {
      lose();
    } else {
      // An open in flight wins: the app hears of this through its result, or
      // (still waiting for a new browser tab) not at all.
      S.managed = null;
      if (p.matched || !p.adopt) {
        S.pending = null;
        finish(p.id, { ok: false, error: "tab-closed" });
      }
    }
    if (removeInfo && !removeInfo.isWindowClosing) await restoreWindow(removeInfo.windowId);
    await save();
  });

  // Leaving YouTube takes the content script with it, so watch the tab itself.
  chrome.tabs.onUpdated.addListener(async (tabId, change) => {
    await ready;
    if (change.status !== "complete" || S.pending || !S.managed || S.managed.tabId !== tabId) return;
    let tab;
    try {
      tab = await chrome.tabs.get(tabId);
    } catch (e) {
      return; // onRemoved handles it
    }
    if (YOUTUBE_URL.test(tab.pendingUrl || tab.url || "") || !S.managed || S.pending) return;
    lose();
    await restoreWindow(tab.windowId);
    await save();
  });

  ready.then(poke);
})();
