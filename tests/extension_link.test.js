// Node tests for the extension's service worker link to the app: the poll loop
// and the rules for the one tab it controls.
// Run: node tests/extension_link.test.js <path-to-extension-dir>
"use strict";
const assert = require("assert");
const vm = require("vm");
const { read, sleep, until, vid, watch, event, run } = require("./extension_link_helpers");

// --- service worker -----------------------------------------------------------

function fakeApp() {
  const app = { polls: [], positions: [], results: [], queue: [], down: false, live: 0, maxLive: 0, held: null };
  app.send = (...commands) => {
    app.queue.push(...commands);
    if (app.held) app.held();
  };
  app.result = (id) => app.results.find((r) => r.id === id);
  app.fetch = (url, options) => {
    const body = JSON.parse(options.body);
    if (app.down) {
      app.polls.push({ at: Date.now() });
      return Promise.reject(new TypeError("Failed to fetch"));
    }
    const reply = (data) => ({ ok: true, json: async () => data });
    if (url.endsWith("/position")) {
      app.positions.push(body);
      return Promise.resolve(reply({ ok: true }));
    }
    assert.ok(url.startsWith("http://127.0.0.1:8765/sytktv/"), url);
    app.polls.push({ at: Date.now(), body });
    app.results.push(...body.results);
    app.live++;
    app.maxLive = Math.max(app.maxLive, app.live);
    return new Promise((resolve, reject) => {
      const finish = (settle, value) => {
        clearTimeout(timer);
        app.live--;
        app.held = null;
        settle(value);
      };
      const give = () => finish(resolve, reply({ commands: app.queue.splice(0) }));
      const timer = setTimeout(give, app.queue.length ? 1 : 100);
      app.held = give;
      options.signal.addEventListener("abort", () => finish(reject, new Error("aborted")));
    });
  };
  return app;
}

function fakeBrowser() {
  const b = { tabs: new Map(), windows: new Map([[1, { id: 1, state: "maximized" }]]), calls: [], storage: {}, nextTab: 10 };
  b.addTab = (url, windowId = 1) => {
    const tab = { id: b.nextTab++, url, windowId };
    b.tabs.set(tab.id, tab);
    return tab;
  };
  return b;
}

const workers = [];
function startWorker(browser, app, config) {
  const onConnect = event();
  const onRemoved = event();
  const onUpdated = event();
  const get = (id) => {
    const tab = browser.tabs.get(id);
    if (!tab) throw new Error("No tab with id " + id);
    return tab;
  };
  const chrome = {
    runtime: { onConnect, getManifest: () => ({ version: "0.2.0" }) },
    storage: { session: {
      get: async (key) => (browser.storage[key] ? { [key]: JSON.parse(browser.storage[key]) } : {}),
      set: async (items) => { for (const k of Object.keys(items)) browser.storage[k] = JSON.stringify(items[k]); },
    } },
    tabs: {
      onRemoved, onUpdated,
      get: async (id) => ({ ...get(id) }),
      create: async ({ url }) => { const tab = browser.addTab(url); browser.calls.push(["create", tab.id, url]); return { ...tab }; },
      update: async (id, props) => { const tab = get(id); Object.assign(tab, props); browser.calls.push(["update", id, props.url || "active"]); return { ...tab }; },
      remove: async (id) => { get(id); browser.tabs.delete(id); browser.calls.push(["remove", id]); onRemoved.fire(id, { windowId: 1, isWindowClosing: false }); },
    },
    windows: {
      get: async (id) => ({ ...browser.windows.get(id) }),
      update: async (id, props) => { Object.assign(browser.windows.get(id), props); },
      create: async () => { throw new Error("unused"); },
    },
  };
  const context = vm.createContext({
    chrome, fetch: (...a) => (context.alive ? app.fetch(...a) : new Promise(() => {})),
    AbortController, crypto: require("crypto").webcrypto, console,
    setTimeout: (f, ms, ...a) => setTimeout(() => context.alive && f(...a), ms),
    clearTimeout,
  });
  context.alive = true;
  context.SYTKTV_LINK_CONFIG = { minBackoffMs: 40, maxBackoffMs: 160, reportMs: 300, controlMs: 200, ...config };
  vm.runInContext(read("background_link.js"), context);

  const worker = {
    // The user closes a tab, or takes it to another site.
    closeTab: (id, isWindowClosing = false) => { browser.tabs.delete(id); onRemoved.fire(id, { windowId: 1, isWindowClosing }); },
    leaveYouTube: (id) => { browser.tabs.get(id).url = undefined; onUpdated.fire(id, { status: "complete" }); },
    kill: () => { context.alive = false; },
    // A content script of one tab: announces its video and answers commands.
    connect(tab, { video, loadedAt = Date.now(), start = {}, paused = false } = {}) {
      const c = { sent: [], paused, present: null };
      const port = {
        name: "sytktv-tab", sender: { tab: { id: tab.id } },
        onMessage: event(), onDisconnect: event(),
        postMessage(msg) {
          c.sent.push(msg);
          if (msg.type === "present") c.present = msg.on;
          if (msg.type !== "control") return;
          if (msg.action === "toggle") c.paused = !c.paused;
          if (msg.action === "pause") c.paused = true;
          const extra = msg.action === "start" ? start : { paused: c.paused };
          setTimeout(() => port.onMessage.fire({ type: "reply", id: msg.id, ok: true, ...extra }), 1);
        },
      };
      c.actions = () => c.sent.filter((m) => m.type === "control").map((m) => m.action);
      c.say = (msg) => port.onMessage.fire(msg);
      c.hello = (name, at = Date.now()) => c.say({ type: "hello", videoId: vid(name), loadedAt: at });
      c.disconnect = () => port.onDisconnect.fire();
      onConnect.fire(port);
      if (video) c.hello(video, loadedAt);
      return c;
    },
  };
  workers.push(worker);
  return worker;
}

let commandId = 0;
const cmd = (name, extra = {}) => ({ id: "c" + ++commandId, cmd: name, ...extra });
const openCmd = (name, extra = {}) => cmd("open", { videoId: vid(name), fullscreen: true, adopt: false, ageMs: 0, ...extra });

// A worker with one YouTube tab of the user's own connected.
function setup(config) {
  const browser = fakeBrowser();
  const app = fakeApp();
  const worker = startWorker(browser, app, config);
  const own = browser.addTab(watch("mine"));
  const ownContent = worker.connect(own, { video: "mine", loadedAt: Date.now() - 60000 });
  return { browser, app, worker, own, ownContent };
}

// Run an open command and let the new page report in.
async function openSong(env, name, options = {}) {
  const command = openCmd(name);
  const before = env.browser.calls.length;
  env.app.send(command);
  await until(() => env.browser.calls.slice(before).some((c) => c[2] === watch(name)), "navigation");
  const tab = [...env.browser.tabs.values()].find((t) => t.url === watch(name));
  const content = env.worker.connect(tab, { video: name, ...options });
  await until(() => env.app.result(command.id), "open result");
  return { tab, content, result: env.app.result(command.id) };
}

const tests = {
  async noPollWithoutYouTubeTabs() {
    const app = fakeApp();
    startWorker(fakeBrowser(), app);
    await sleep(60);
    assert.strictEqual(app.polls.length, 0);
  },

  async oneLoopHoweverManyTabs() {
    const env = setup();
    const others = [1, 2, 3].map(() => env.worker.connect(env.browser.addTab(watch("x")), { video: "x" }));
    await sleep(350);
    assert.strictEqual(env.app.maxLive, 1);
    assert.ok(env.app.polls.length >= 3);
    env.ownContent.disconnect();
    others.forEach((c) => c.disconnect());
    await sleep(150);
    const count = env.app.polls.length;
    await sleep(150);
    assert.strictEqual(env.app.polls.length, count, "stops with no tabs left");
  },

  async backsOffWhileTheAppIsAwayAndWakesOnConnect() {
    const browser = fakeBrowser();
    const app = fakeApp();
    app.down = true;
    const worker = startWorker(browser, app, { minBackoffMs: 100, maxBackoffMs: 5000 });
    worker.connect(browser.addTab(watch("x")), { video: "x" });
    await sleep(500);
    assert.ok(app.polls.length <= 4, "polls " + app.polls.length);
    app.down = false;
    worker.connect(browser.addTab(watch("y")), { video: "y" });
    await until(() => app.polls.some((p) => p.body), "poll after wake");
    assert.strictEqual(app.maxLive, 1);
  },

  async opensItsOwnTabAndLeavesTheUsersAlone() {
    const env = setup();
    const { tab, content, result } = await openSong(env, "a");
    assert.deepStrictEqual([result.ok, result.blocked], [true, false]);
    assert.notStrictEqual(tab.id, env.own.id);
    assert.strictEqual(env.browser.windows.get(1).state, "fullscreen");
    assert.strictEqual(content.present, true);
    assert.strictEqual(env.ownContent.present, false);

    const next = await openSong(env, "b");
    assert.strictEqual(next.tab.id, tab.id, "same tab");
    const toggle = cmd("toggle");
    env.app.send(toggle);
    await until(() => env.app.result(toggle.id), "toggle");
    assert.strictEqual(env.app.result(toggle.id).paused, true);

    const close = cmd("close");
    env.app.send(close);
    await until(() => env.app.result(close.id), "close");
    assert.strictEqual(env.app.result(close.id).closed, true);
    assert.strictEqual(env.browser.windows.get(1).state, "maximized");
    assert.deepStrictEqual([...env.browser.tabs.keys()], [env.own.id]);
    assert.deepStrictEqual(env.ownContent.actions(), []);
    assert.ok(env.browser.calls.every((c) => c[1] !== env.own.id));
  },

  async nothingToPauseOrCloseWithoutASongTab() {
    const env = setup();
    const commands = [cmd("toggle"), cmd("pause"), cmd("close")];
    env.app.send(...commands);
    await until(() => env.app.result(commands[2].id), "results");
    assert.strictEqual(env.app.result(commands[0].id).error, "no-tab");
    assert.strictEqual(env.app.result(commands[2].id).closed, false);
    assert.deepStrictEqual(env.browser.calls, []);
    assert.deepStrictEqual(env.ownContent.actions(), []);
  },

  async rejectsBadVideoIdsAndAddresses() {
    const env = setup();
    for (const videoId of ["short", "https://evil.example/", "aaaaaaaaaa&", undefined]) {
      const command = cmd("open", { videoId, url: "https://evil.example/", fullscreen: true });
      env.app.send(command);
      await until(() => env.app.result(command.id), "rejection");
      assert.strictEqual(env.app.result(command.id).error, "bad-request");
    }
    assert.deepStrictEqual(env.browser.calls, []);
  },

  async duplicateDeliveryRunsOnce() {
    const env = setup();
    const command = openCmd("a");
    env.app.send(command, command);
    await until(() => env.browser.calls.length, "create");
    env.app.send(command);
    await until(() => env.app.result(command.id), "result");
    assert.strictEqual(env.app.result(command.id).error, "no-report");
    assert.strictEqual(env.browser.calls.filter((c) => c[0] === "create").length, 1);
    assert.ok(env.app.polls.some((p) => p.body.seen.includes(command.id)));
  },

  async adoptsOnlyTheNewTab() {
    const env = setup();
    const old = env.browser.addTab(watch("a"));
    env.worker.connect(old, { video: "a", loadedAt: Date.now() - 60000 });
    const command = openCmd("a", { adopt: true, ageMs: 100 });
    env.app.send(command);
    await sleep(80);
    assert.ok(!env.app.result(command.id), "the user's tab of that video is not adopted");
    const fresh = env.browser.addTab(watch("a"));
    env.worker.connect(fresh, { video: "a", start: { blocked: true } });
    await until(() => env.app.result(command.id), "adopted");
    assert.strictEqual(env.app.result(command.id).blocked, true);
    assert.ok(env.browser.calls.every((c) => c[0] !== "create" && c[1] !== old.id));
    const close = cmd("close");
    env.app.send(close);
    await until(() => env.app.result(close.id), "close");
    assert.ok(!env.browser.tabs.has(fresh.id) && env.browser.tabs.has(old.id));
  },

  async closesATabWhoseSongWasSkippedBeforeItAppeared() {
    const env = setup();
    const command = openCmd("a", { adopt: true });
    const close = cmd("close");
    env.app.send(command, close);
    await until(() => env.app.result(close.id), "close");
    assert.strictEqual(env.app.result(command.id).error, "superseded");
    const late = env.browser.addTab(watch("a"));
    env.worker.connect(late, { video: "a" });
    await until(() => !env.browser.tabs.has(late.id), "late tab closed");
    assert.ok(env.browser.tabs.has(env.own.id));
  },

  async aTabTheUserTookElsewhereIsReleased() {
    const env = setup();
    const first = await openSong(env, "a");
    env.browser.tabs.get(first.tab.id).url = undefined; // no host access there
    const second = await openSong(env, "b");
    assert.notStrictEqual(second.tab.id, first.tab.id);
    assert.ok(env.browser.tabs.has(first.tab.id));
  },

  async aTabTheUserClosedIsReplaced() {
    const env = setup();
    const first = await openSong(env, "a");
    env.browser.tabs.delete(first.tab.id);
    const second = await openSong(env, "b");
    assert.notStrictEqual(second.tab.id, first.tab.id);
  },

  async escapeLeavesFullScreenForThatSongOnly() {
    const env = setup();
    const { content } = await openSong(env, "a");
    content.say({ type: "escape" });
    await until(() => env.browser.windows.get(1).state === "maximized", "restored");
    assert.strictEqual(content.present, false);
    const again = await openSong(env, "a");
    assert.strictEqual(again.content.present, false);
    assert.strictEqual(env.browser.windows.get(1).state, "maximized");
    const next = await openSong(env, "b");
    assert.strictEqual(next.content.present, true);
    assert.strictEqual(env.browser.windows.get(1).state, "fullscreen");
  },

  async failedVideoIsReported() {
    const env = setup();
    const { result } = await openSong(env, "a", { start: { failed: true } });
    assert.strictEqual(result.error, "unavailable");
  },

  async onlyTheSongTabSpeaksForItsVideo() {
    const env = setup();
    const { content } = await openSong(env, "a");
    const report = { videoId: vid("a"), ended: true };
    env.ownContent.say({ type: "position", report: { ...report, currentTime: 1 } });
    content.say({ type: "position", report: { ...report, currentTime: 2 } });
    env.ownContent.say({ type: "position", report: { videoId: vid("mine"), currentTime: 3 } });
    await until(() => env.app.positions.length === 2, "forwarded");
    assert.deepStrictEqual(env.app.positions.map((p) => p.currentTime), [2, 3]);
  },

  async userClosingTheSongTabIsReported() {
    for (const windowClosing of [false, true]) {
      const env = setup();
      const { tab } = await openSong(env, "a");
      env.worker.closeTab(tab.id, windowClosing);
      await until(() => env.app.positions.length, "report");
      assert.deepStrictEqual(env.app.positions, [{ videoId: vid("a"), closed: true }]);
      workers.splice(0).forEach((w) => w.kill());
    }
  },

  async theAppsOwnActionsAndReloadsAreNotReported() {
    const env = setup();
    const { tab, content } = await openSong(env, "a");
    env.worker.connect(tab, { video: "a" }); // reload
    content.hello("x"); // the page that was left has no say
    await openSong(env, "b"); // navigation by the app
    const close = cmd("close");
    env.app.send(close);
    await until(() => env.app.result(close.id), "close");
    await sleep(50);
    assert.deepStrictEqual(env.app.positions, []);
  },

  async goingElsewhereInTheSongTabEndsTheSong() {
    for (const away of ["x", ""]) { // another video, or a page without one
      const env = setup();
      const { tab, content } = await openSong(env, "a");
      content.say({ type: "hello", videoId: away && vid(away), loadedAt: Date.now() });
      await until(() => env.app.positions.length, "report " + away);
      assert.deepStrictEqual(env.app.positions, [{ videoId: vid("a"), closed: true }]);
      await until(() => env.browser.windows.get(1).state === "maximized", "restored");
      assert.strictEqual(content.present, false);
      assert.ok(content.actions().includes("pause"));
      const next = await openSong(env, "b");
      assert.notStrictEqual(next.tab.id, tab.id, "no longer the app's tab");
      workers.splice(0).forEach((w) => w.kill());
    }
  },

  async leavingYouTubeEndsTheSong() {
    const env = setup();
    const { tab } = await openSong(env, "a");
    env.worker.leaveYouTube(tab.id);
    await until(() => env.app.positions.length, "report");
    assert.deepStrictEqual(env.app.positions, [{ videoId: vid("a"), closed: true }]);
    assert.strictEqual(env.browser.windows.get(1).state, "maximized");
  },

  async autoplayAfterTheEndIsNotReported() {
    const env = setup();
    const { tab, content } = await openSong(env, "a");
    content.say({ type: "position", report: { videoId: vid("a"), ended: true } });
    content.hello("x");
    content.say({ type: "position", report: { videoId: vid("x"), ended: false } });
    await sleep(50);
    assert.ok(env.app.positions.every((p) => !p.closed));
    const next = await openSong(env, "b");
    assert.strictEqual(next.tab.id, tab.id);
  },

  async closingTheTabWhileItOpensFailsTheOpen() {
    const env = setup();
    const command = openCmd("a");
    env.app.send(command);
    await until(() => env.browser.calls.length, "create");
    env.worker.closeTab(env.browser.calls[0][1]);
    await until(() => env.app.result(command.id), "result");
    assert.strictEqual(env.app.result(command.id).error, "tab-closed");
    assert.deepStrictEqual(env.app.positions, []);
  },

  async remembersItsTabAfterAWorkerRestart() {
    const env = setup();
    const { tab } = await openSong(env, "a");
    env.worker.kill();
    await sleep(150); // its held request ends
    env.worker = startWorker(env.browser, env.app);
    env.worker.connect(tab, { video: "a" });
    const second = await openSong(env, "b");
    assert.strictEqual(second.tab.id, tab.id);
  },
};

run(tests, () => workers.splice(0).forEach((w) => w.kill()));
