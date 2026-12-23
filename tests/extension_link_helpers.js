// Shared helpers of the extension app-link tests (extension_*link.test.js).
"use strict";
const fs = require("fs");
const path = require("path");

const ext = path.resolve(process.argv[2] || path.join(__dirname, "..", "extension"));
const read = (file) => fs.readFileSync(path.join(ext, file), "utf8");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(predicate, what) {
  const end = Date.now() + 3000;
  while (!predicate()) {
    if (Date.now() > end) throw new Error("timed out: " + what);
    await sleep(5);
  }
}
const vid = (name) => (name + "___________").slice(0, 11);
const watch = (name) => "https://www.youtube.com/watch?v=" + vid(name);

function event() {
  const listeners = [];
  return { addListener: (f) => listeners.push(f), fire: (...args) => listeners.forEach((f) => f(...args)) };
}

async function run(tests, cleanup = () => {}) {
  let failed = 0;
  for (const [name, test] of Object.entries(tests)) {
    try {
      await test();
      console.log("ok", name);
    } catch (e) {
      failed++;
      console.error("FAIL", name, "\n", e.stack || e);
    }
    cleanup();
  }
  process.exit(failed ? 1 : 0);
}

module.exports = { read, sleep, until, vid, watch, event, run };
