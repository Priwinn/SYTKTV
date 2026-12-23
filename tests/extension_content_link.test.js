// Node tests for the extension's app-link content script: playback reports and
// commands, without any lyrics code loaded.
// Run: node tests/extension_content_link.test.js <path-to-extension-dir>
"use strict";
const assert = require("assert");
const vm = require("vm");
const { read, until, vid, event, run } = require("./extension_link_helpers");

function fakePage({ pathname = "/watch", name = "a", chromeAvailable = true } = {}) {
  const video = { currentTime: 0, duration: 100, paused: false, ended: false, readyState: 4 };
  video.play = async () => { video.paused = false; };
  video.pause = () => { video.paused = true; };
  const classes = new Set();
  const page = { video, ad: false, error: false, posted: [], fetched: [], listeners: {}, intervals: [], now: 0, broken: false };
  const port = {
    onMessage: event(), onDisconnect: event(),
    postMessage: (m) => { if (page.broken) throw new Error("disconnected"); page.posted.push(m); },
  };
  const root = {
    classList: {
      contains: (c) => classes.has(c),
      toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)),
    },
    appendChild: () => {},
  };
  const location = { pathname, search: "?v=" + vid(name) };
  const context = vm.createContext({
    console, URLSearchParams, location, Event: class {},
    setTimeout: (f) => setTimeout(f, 1), Date,
    setInterval: (f) => page.intervals.push(f),
    performance: { now: () => page.now },
    fetch: async (url, options) => page.fetched.push(JSON.parse(options.body)),
    document: {
      documentElement: root,
      fullscreenElement: null,
      getElementById: () => null,
      createElement: () => ({}),
      addEventListener: (type, f) => { (page.listeners[type] = page.listeners[type] || []).push(f); },
      querySelector: (sel) => {
        if (sel.startsWith("video")) return video;
        if (sel === "#movie_player.ad-showing") return page.ad ? {} : null;
        if (sel.startsWith("#movie_player.ytp-error")) return page.error ? {} : null;
        return null;
      },
    },
    chrome: chromeAvailable ? { runtime: { id: "x", connect: () => port } } : undefined,
  });
  context.window = context;
  context.scrollTo = () => {};
  context.dispatchEvent = () => {};
  context.addEventListener = () => {};
  vm.runInContext(read("content_link.js"), context); // no lyrics code loaded
  page.location = location;
  page.filled = () => classes.has("sytktv-fill");
  page.tick = (seconds = 0.25) => {
    page.now += seconds * 1000;
    if (!video.paused && !video.ended) video.currentTime += seconds;
    page.intervals[0]();
  };
  page.checkError = () => page.intervals[1]();
  page.reports = () => page.posted.filter((m) => m.type === "position").map((m) => m.report).concat(page.fetched);
  page.ends = () => page.reports().filter((r) => r.ended).length;
  page.receive = (m) => port.onMessage.fire(m);
  page.finish = () => { video.currentTime = video.duration; video.ended = true; video.paused = true; };
  page.event = (type, e) => (page.listeners[type] || []).forEach((f) => f(e));
  return page;
}

const tests = {
  async announcesItsVideo() {
    const page = fakePage();
    const hello = page.posted[0];
    assert.deepStrictEqual([hello.type, hello.videoId], ["hello", vid("a")]);
    assert.ok(Math.abs(Date.now() - hello.loadedAt) < 1000, "loaded just now");
  },

  async endedIsSentOncePerFinish() {
    const page = fakePage();
    page.tick();
    page.finish();
    page.event("ended", { target: page.video });
    page.tick();
    page.tick();
    assert.strictEqual(page.ends(), 1);
    Object.assign(page.video, { currentTime: 0, ended: false, paused: false });
    page.tick();
    page.finish();
    page.tick();
    assert.strictEqual(page.ends(), 2, "replay");
    page.location.search = "?v=" + vid("b"); // the element still shows the old end
    page.tick();
    assert.strictEqual(page.ends(), 2);
  },

  async adsAreIgnored() {
    const page = fakePage();
    page.tick();
    const before = page.reports().length;
    page.ad = true;
    Object.assign(page.video, { currentTime: 4, duration: 5 });
    page.tick();
    page.finish();
    page.tick();
    page.event("ended", { target: page.video });
    assert.strictEqual(page.reports().length, before);
  },

  async fallsBackToDirectFetch() {
    const page = fakePage();
    page.tick();
    page.broken = true;
    page.finish();
    page.tick();
    assert.strictEqual(page.fetched.filter((r) => r.ended).length, 1);
    const alone = fakePage({ chromeAvailable: false });
    alone.tick();
    assert.strictEqual(alone.fetched.length, 1);
  },

  async reportsAVideoThatCannotPlay() {
    const page = fakePage();
    page.error = true;
    page.checkError();
    assert.ok(!page.reports().some((r) => r.failed), "one sighting is not enough");
    page.checkError();
    page.checkError();
    assert.strictEqual(page.reports().filter((r) => r.failed).length, 1);
  },

  async startsAPausedVideoOrSaysItWasBlocked() {
    const page = fakePage();
    page.video.paused = true;
    page.receive({ type: "control", id: 1, action: "start" });
    await until(() => page.posted.some((m) => m.id === 1), "start");
    assert.strictEqual(page.video.paused, false);
    page.video.paused = true;
    page.video.play = async () => { throw Object.assign(new Error("no"), { name: "NotAllowedError" }); };
    page.receive({ type: "control", id: 2, action: "start" });
    await until(() => page.posted.some((m) => m.id === 2), "blocked");
    assert.strictEqual(page.posted.find((m) => m.id === 2).blocked, true);
  },

  async toggleReportsTheResultingState() {
    const page = fakePage();
    page.video.paused = true; // paused by the user in the browser
    page.receive({ type: "control", id: 3, action: "toggle" });
    await until(() => page.posted.some((m) => m.id === 3), "toggle");
    assert.strictEqual(page.posted.find((m) => m.id === 3).paused, false);
  },

  // FILL_CSS hides the body; the overlay shows only as a child of the player.
  async lyricsOverlayLivesInsideThePlayerThatStaysVisible() {
    const children = [];
    const element = () => ({ style: {}, addEventListener: () => {}, remove: () => {}, querySelector: () => null });
    const player = { appendChild: (el) => { el.parentElement = player; children.push(el); } };
    const context = vm.createContext({
      document: {
        documentElement: { appendChild: () => {} },
        getElementById: () => null,
        createElement: element,
        querySelector: (sel) => (sel === "#movie_player" ? player : null),
      },
    });
    context.__sytktvContentParts = {
      state: { settings: { enabled: false } },
      STYLE_ID: "style", OVERLAY_ID: "overlay", PILL_ID: "pill",
    };
    vm.runInContext(read("content_render.js"), context);
    context.__sytktvContentParts.renderLines();
    assert.deepStrictEqual(children.map((c) => c.id), ["overlay", "pill"]);
    assert.ok(read("content_link.js").includes("html.sytktv-fill #movie_player{visibility:visible!important"));
  },

  async fillsOnlyWatchPagesAndEscapeLeaves() {
    const page = fakePage();
    page.receive({ type: "present", on: true });
    assert.ok(page.filled());
    page.location.pathname = "/";
    page.tick();
    assert.ok(!page.filled());
    page.location.pathname = "/watch";
    page.tick();
    assert.ok(page.filled());
    page.event("keydown", { key: "Escape" });
    page.tick();
    assert.ok(!page.filled());
    assert.strictEqual(page.posted.filter((m) => m.type === "escape").length, 1);
  },
};

run(tests);
