// Console logic tests on saved real runs (tests/fixtures, trimmed copies of lab runs). The real server serves them
// (serve_fixtures.py); app.js runs unchanged in a VM with a small DOM stand-in; the tests read the text of each screen.
// Run: node --test harness/targets/mxip/tests/console/console.test.mjs   (needs python3 with PyYAML, as the harness does)
import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";
import vm from "node:vm";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const APP = readFileSync(path.join(HERE, "..", "..", "..", "..", "console", "app.js"), "utf8");
let server, base;

before(async () => {
  server = spawn("python3", [path.join(HERE, "serve_fixtures.py"), "--target", "mxip"], { stdio: ["pipe", "pipe", "inherit"] });
  const port = await new Promise((ok, bad) => {
    server.stdout.once("data", (d) => ok(String(d).trim()));
    server.once("exit", (c) => bad(new Error(`fixture server exited ${c}`)));
  });
  base = `http://127.0.0.1:${port}`;
});
after(() => { server.stdin.end(); server.kill(); });

function element() {
  return { innerHTML: "", textContent: "", value: "", style: {}, focus() {}, setSelectionRange() {}, addEventListener() {} };
}

// Load the console for one run and screen; returns {T, text()} where T holds the app's state and functions.
async function open(run, screen = "run") {   // "run": one run's page (the lab, "now", has its own test)
  const els = {};
  const document = {
    title: "", activeElement: null,
    querySelector: (q) => (els[q] ??= element()),
    querySelectorAll: () => [],
    addEventListener() {},
  };
  class EventSource { constructor() {} addEventListener() {} close() {} }
  const ctx = {
    document, EventSource, console, URLSearchParams, Date, Math, JSON, Set, Map, Number, String, Promise, Array, Object, RegExp,
    location: { hash: `#/${screen}?run=${run}` },
    window: { scrollY: 0, scrollTo() {}, addEventListener() {} },
    fetch: (p, init) => fetch(base + p, init),
    setTimeout: (f, ms) => setTimeout(f, Math.min(ms, 10)).unref(), clearTimeout, setInterval: () => 0,
  };
  vm.createContext(ctx);
  const src = APP.replace(/\ninit\(\);\s*$/, "\nglobalThis.__init = init();");
  assert.notEqual(src, APP, "app.js ends with init();");
  vm.runInContext(src + "\n;globalThis.__T = {S, runInfo, derive, say, render, openRun, VIEWS, pollLab};", ctx);
  const T = ctx.__T;
  await ctx.__init;          // init opens the run named in the hash and waits for its trace and logs
  if (run) assert.ok(T.S.doc && T.S.doc.id === run, `run ${run} did not load`);
  clearTimeout(T.openRun.t);  // a starting run looks again every second: not in a test
  T.S.screen = screen;
  T.render();
  const text = () => els["#view"].innerHTML.replace(/<[^>]+>/g, " ").replace(/&#39;/g, "'").replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"').replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/\s+/g, " ");
  return { T, text, html: () => els["#view"].innerHTML };
}

test("a run of 16 chosen checks counts 16, not every scenario that ran with them", async () => {
  const { T, text } = await open("real-16-checks");
  const i = T.runInfo();
  assert.equal(i.total, 16);
  assert.equal(i.passed, 14);
  assert.equal(i.failed, 2);
  assert.equal(i.extraFailed, 4);
  const t = text();
  assert.match(t, /14 of 16 checks passed\./);
  assert.match(t, /4 more checks that ran alongside yours also did not work/);
  assert.doesNotMatch(t, /77/);
  const n = t.match(/Check (\d+) of 16/);
  assert.ok(n && Number(n[1]) >= 1 && Number(n[1]) <= 16, "the selected check is numbered among the 16");
});

test("landing: plan, steps, live map, details and console are all there and follow a click", async () => {
  const { T, text, html } = await open("real-16-checks");
  const h = html();
  assert.equal((h.match(/class="plan-item/g) || []).length, 16, "the plan lists the 16 chosen checks");
  assert.match(h, /aria-labelledby="plan-h"/);
  assert.match(h, /aria-labelledby="step-h"/);
  assert.match(h, /<svg class="topo"/);
  assert.equal((h.match(/class="tnode"/g) || []).length, 11, "every part of the system is on the map");
  assert.doesNotMatch(h, /marker-end|<marker/, "no arrows on the map");
  assert.match(h, /aria-labelledby="det-h"/);
  assert.match(h, /aria-labelledby="con-h"/);
  assert.match(text(), /Every message leaves the notebook/);
  // a failed check is selected first, and its reason shows in Details
  assert.equal(T.S.sel, "SN-OUTBOX-01");
  assert.match(text(), /What went wrong/);
  // pick another check and a part of the system
  T.S.sel = "SN-PAY-01"; T.S.node = "ngb-mock"; T.render();
  assert.match(text(), /A normal payment goes through/);
  assert.match(text(), /The bank · NGB mock/);
  // the console in raw words and problems only
  T.S.node = null; T.S.con = "bad"; T.render();
  assert.match(text(), /Did not work/);
  T.S.con = "raw"; T.render();
  assert.match(html(), /class="cl"/);
});

test("report card: chosen checks in the ring, the others apart, reasons kept short", async () => {
  const { text, html } = await open("real-16-checks", "report");
  const t = text();
  assert.match(t, /14 of 16 passed/);
  assert.match(t, /6 things to look at/);
  assert.equal((html().match(/Ran alongside your checks/g) || []).length, 4);
  const plainReasons = [...html().matchAll(/It did not work: ([^<]*)</g)].map((m) => m[1]);
  assert.ok(plainReasons.length >= 2);
  for (const r of plainReasons) assert.ok(r.length <= 200, `reason too long on screen: ${r.slice(0, 60)}…`);
});

test("sentences are whole and Follow a payment does not repeat a step", async () => {
  const { T, text } = await open("real-16-checks", "follow");
  for (const e of T.S.events) {
    const s = T.say(e);
    if (s) assert.doesNotMatch(s.t, /\b(as|is|was)\s*$/, `unfinished sentence for ${e.component}/${e.event}`);
  }
  const steps = [...text().matchAll(/\b\d+ (?:[\d.]+ s|\d+ min \d+ s) (The [^.]*?) The (?:notebook|bank|receipt|shop|front door|organiser|permit office|waiting line)\b/g)].map((m) => m[1]);
  for (let k = 1; k < steps.length; k++) assert.notEqual(steps[k], steps[k - 1], "a step repeats");
  assert.match(text(), /Payment …\w+ is /);
});

test("a stack left up by an earlier run: plain reason, Clean up offered, no map", async () => {
  const { T, text, html } = await open("leftover-stack");
  assert.ok(T.runInfo().stopped);
  const t = text();
  assert.match(t, /Leftovers from an earlier test are still running, so 0 of 16 checks ran\./);
  assert.match(html(), /id="clean"/);
  assert.match(html(), /id="again"/);
  assert.doesNotMatch(t, /Where it stopped/);
});

test("RabbitMQ exited at start: the hint names its cause and the map marks it", async () => {
  const { T, text } = await open("rabbitmq-exited");
  assert.ok(T.runInfo().stopped);
  const t = text();
  assert.match(t, /The waiting line could ?n['’]t read its own key/);
  assert.match(t, /Where it stopped/);
  assert.match(t, /The waiting line Stopped|Stopped The waiting line/);
});

test("a run started a moment ago (no plan written yet) shows as starting, not as an error", async () => {
  const { T, text } = await open("just-started");
  assert.equal(T.S.starting, true);
  assert.match(text(), /Getting the test ready/);
  assert.doesNotMatch(text(), /could not be drawn/);
  for (const screen of ["report", "follow", "start"]) { T.S.screen = screen; T.render(); assert.doesNotMatch(text(), /could not be drawn/, screen); }
});

test("the lab on launch: nothing running, Prep offered, every check not played, Play enabled for each", async () => {
  const { T, text, html } = await open("", "now");
  assert.doesNotMatch(text(), /could not be drawn/);         // drawn before the lab answers
  await T.pollLab(); clearTimeout(T.pollLab.t); T.render();
  assert.equal(T.S.lab.state, "cold");
  assert.equal(T.S.lab.active, null);
  assert.equal(T.S.run, null);                       // nothing is opened or started on launch
  const t = text();
  assert.doesNotMatch(t, /could not be drawn/);
  assert.match(t, /Not ready/);
  assert.match(t, /not played/);
  assert.match(t, /Run all/);
  const plays = (html().match(/data-lab-play=/g) || []).length;
  assert.ok(plays > 5, `a Play button for each check, got ${plays}`);
  assert.doesNotMatch(html(), /data-lab-play="[^"]+" disabled/);   // nothing runs, so nothing is greyed out
  // something running: every other Play is greyed out, Stop is offered
  Object.assign(T.S.lab, {busy: true, state: "warming", active: null});
  T.render();
  const all = (html().match(/data-lab-play="[^"]+"/g) || []).length, off = (html().match(/data-lab-play="[^"]+" disabled/g) || []).length;
  assert.ok(all > 5 && off === all, `every Play greyed out while busy: ${off} of ${all}`);
  assert.match(html(), /data-lab="stop"(?! disabled)/);
  assert.match(text(), /Warming up/);
});

