/* Test lab console: the plain-language console over the console API (core/console.py). No dependencies, no build.
   Every word about the system under test comes from the target: /api/meta (title, parts of the system, state words,
   event sentences, stop hints, kinds of test and day, safety rules) and /api/catalogue (each test's plain title, why,
   steps). Runs are replayed from trace.jsonl or followed live over Server-Sent Events. The classic engineer console
   lives at /classic/. */
"use strict";

const S = {
  meta: null, cat: null, presets: [], runs: [], run: null, doc: null, events: [], live: false, es: null, rev: 0,
  screen: "now", node: null, simple: true, step: null, diag: "", sel: null, con: "plain", paused: false, pausedEvents: null, clean: {state: "none", ask: false, err: null},
  start: {kind: null, day: null, sets: {}, practice: true, resolved: null, err: null, step: true, name: ""},
  follow: {txn: null, q: ""},
};
const TABS = [["now", "Lab"], ["start", "Start a test"], ["follow", "Follow a payment"], ["report", "Report card"]];
const ROLE = {client: ["#FFF7ED", "#C2410C"], system: ["#EEF2FF", "#4338CA"], store: ["#ECFEFF", "#0E7490"],
              mock: ["#F5F3FF", "#6D28D9"], fault: ["#FEF2F2", "#B91C1C"], oracle: ["#F0FDF4", "#15803D"]};
const STATUS = {working: ["Working", "#DCFCE7", "#15803D"], busy: ["Busy", "#FEF3C7", "#B45309"], stopped: ["Stopped", "#FEE2E2", "#B91C1C"],
                waiting: ["Waiting", "#EEF1F5", "#475569"], watching: ["Watching", "#E0E7FF", "#4338CA"], ready: ["Ready", "#DCFCE7", "#15803D"],
                done: ["Done", "#DCFCE7", "#15803D"], unused: ["Not used", "#EEF1F5", "#475569"]};
const ICON = {client: "M4 10h16M5 10l1.5-5h11L19 10M6 10v9h12v-9M10 19v-5h4v5", system: "M3 7h4l10 10h4M3 17h4l3-3M14 10l3-3h4",
              store: "M6 3h11a2 2 0 012 2v16H8a2 2 0 01-2-2zM6 17a2 2 0 012-2h11M10 7h6M10 11h4", mock: "M3 10l9-6 9 6M5 10v8M9 10v8M15 10v8M19 10v8M3 20h18",
              fault: "M13 3L4 14h7l-1 7 9-11h-7z", oracle: "M12 3v18M5 7h14M5 7l-3 7a3 3 0 006 0zM19 7l-3 7a3 3 0 006 0zM8 21h8"};
const CHECK = '<svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#15803D" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12l5 5 9-10"/></svg>';
const CROSS = '<svg aria-hidden="true" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#B91C1C" stroke-width="3" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>';

/* ------------------------------------------------------------------ helpers */
const $ = (q, r = document) => r.querySelector(q);
const $$ = (q, r = document) => [...r.querySelectorAll(q)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const fmt = (n) => (n == null ? "—" : Number(n).toLocaleString("en-US"));
const ms = (e) => e._ms ?? (e._ms = Date.parse(e.ts));
const plural = (n, one, many) => `${fmt(n)} ${n === 1 ? one : many || one + "s"}`;
const ago = (t) => { const s = Math.max(0, Math.round((Date.now() - t) / 1000)); return s < 60 ? `${s} s ago` : s < 3600 ? `${Math.round(s / 60)} min ago` : `${Math.round(s / 3600)} h ago`; };
const dur = (s) => (s == null ? "—" : s < 1 ? `${s.toFixed(2)} s` : s < 60 ? `${s.toFixed(s < 10 ? 1 : 0)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`);
const brief = (t, n = 180) => { const v = String(t || "").replace(/\s+/g, " ").trim(); return v.length > n ? v.slice(0, n - 1) + "…" : v; };
const short = (txn) => (txn ? "…" + String(txn).slice(-6) : "");
async function api(path, body) {
  const init = body === undefined ? {} : {method: "POST", headers: {"Content-Type": "application/json", "X-Harness-Token": S.meta.token}, body: JSON.stringify(body)};
  const r = await fetch(path, init);
  const data = await r.json().catch(() => ({error: `HTTP ${r.status}`}));
  if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
  return data;
}
function toast(msg) { const t = $("#toast"); t.textContent = msg; t.style.display = "block"; clearTimeout(toast.t); toast.t = setTimeout(() => (t.style.display = "none"), 4500); }
const scen = (id) => (S.cat?.scenarios || []).find((s) => s.id === id);
const ruleWords = (c) => (S.meta.rules || {})[c] || c;
const suiteName = (s) => ((S.meta.suites || {})[s] || {}).name || s;
const node = (id) => (S.meta.topology.nodes || []).find((n) => n.id === id);
const nodeOf = (comp) => (S.meta.components || {})[comp] || comp;
const plainNode = (id) => node(id)?.plain || node(id)?.label || id;

/* ------------------------------------------------------------------ sentences */
function stateWords(st) { return (S.meta.states || {})[st] || (st ? String(st).toLowerCase().replace(/_/g, " ") : ""); }
function say(e) {
  const sc = e.scenario && scen(e.scenario);
  const title = sc ? sc.plain_title : e.scenario;
  switch (e.event) {
    case "run_started": return {t: "The test began", s: `${plural(e.detail?.selected || 0, "check")} chosen`, k: "run"};
    case "run_finished": return {t: `The test finished: ${e.detail?.verdict === "PASS" ? "all good" : e.detail?.verdict === "FAIL" ? "something needs a look" : e.detail?.verdict}`, k: e.detail?.verdict === "PASS" ? "ok" : "bad"};
    case "stack_started": return {t: "Switching the system on", s: "Every part is started fresh for the test", k: "run"};
    case "case_started": return {t: `Started: ${title}`, s: sc?.why || "", k: "run"};
    case "case_passed": return {t: `${title}`, s: "Worked as it should", k: "ok"};
    case "case_flaky": return {t: `${title}`, s: "Worked on the second try", k: "warn"};
    case "case_failed": return {t: `${title}`, s: `Did not work: ${brief(e.detail?.reason, 140) || "see the report"}`, k: "bad"};
    case "oracle_clean": return {t: "The referee checked the safety rules", s: "All rules were kept", k: "ok"};
    case "oracle_failed": return {t: "The referee found a broken safety rule", s: "See the report card", k: "bad"};
    case "break": return {t: `Safety rule broken: ${ruleWords(e.detail?.check)}`, s: e.detail?.text || "", k: "bad"};
    case "preflight_failed": return {t: "The test could not start", s: e.detail?.reason || "", k: "bad"};
    default: break;
  }
  if (["meta", "step", "sample", "oracle"].includes(e.kind)) return null;
  const rule = (S.meta.say || []).find((r) => (!r.kind || r.kind === e.kind) && (!r.component || r.component === e.component) && (!r.event || r.event === e.event));
  const vars = {pay: short(e.txn), state: stateWords(e.state || e.detail?.status), event: String(e.event || "").replace(/_/g, " "), node: plainNode(nodeOf(e.component))};
  const text = rule && !(rule.text.includes("{state}") && !vars.state) ? rule.text.replace(/\{(\w+)\}/g, (_, k) => vars[k] ?? "")
    : e.txn ? `${vars.node} updated payment ${vars.pay}` : `${vars.node}: ${vars.event}`;
  return {t: text.replace(/:\s*$/, ""), k: e.kind === "fault" ? "warn" : "info"};
}

/* ------------------------------------------------------------------ derived state */
// Everything the screens need from the events, built once per change. While a run is live, events are only ever
// appended to S.events, so only the new ones are read (it re-read all of them on every redraw: ~25 ms at 170k events).
function derive() {
  if (derive.rev === S.rev && derive.run === S.run) return derive.d;
  const ev = S.events;
  let d = derive.d;
  if (!(d && derive.run === S.run && derive.events === ev && ev.length >= derive.n)) {
    d = {byNode: {}, lastNode: {}, txns: new Map(), cases: {}, order: [], oracle: [], breaks: [], faults: [], samples: {},
         t0: null, t1: null, preflight: null, finished: null, sorted: true, results: null};
    derive.n = 0; derive.running = null;
  }
  for (let k = derive.n; k < ev.length; k++) {
    const e = ev[k], t = ms(e), n = nodeOf(e.component);
    if (d.t1 != null && t < d.t1) d.sorted = false;
    if (d.t0 == null || t < d.t0) d.t0 = t;
    if (d.t1 == null || t > d.t1) d.t1 = t;
    if (e.event === "case_started") derive.running = e.scenario; else if (/^case_/.test(e.event || "") && e.scenario === derive.running) derive.running = null;
    if (e.kind !== "meta" && e.kind !== "step" && e.kind !== "sample") { d.byNode[n] = (d.byNode[n] || 0) + 1; d.lastNode[n] = e; }
    if (e.txn) {
      let x = d.txns.get(e.txn);
      if (!x) d.txns.set(e.txn, (x = {txn: e.txn, events: [], state: null, scenario: null}));
      x.events.push(e); if (e.state) x.state = e.state; if (e.scenario) x.scenario = e.scenario; else if (!x.scenario && derive.running) x.scenario = derive.running;
    }
    if (e.scenario && /^case_/.test(e.event)) {
      const c = d.cases[e.scenario] || (d.cases[e.scenario] = {id: e.scenario});
      if (e.event === "case_started") { c.started = t; d.order.push(e.scenario); } else { c.ended = t; c.result = e.event.slice(5); c.reason = e.detail?.reason; }
    }
    if (e.kind === "oracle") d.oracle.push(e);
    if (e.event === "break") d.breaks.push(e);
    if (e.kind === "fault") d.faults.push(e);
    if (e.kind === "sample") (d.samples[e.event] = d.samples[e.event] || []).push(e);
    if (e.event === "preflight_failed") d.preflight = e;
    if (e.event === "run_finished") d.finished = e;
  }
  derive.n = ev.length; derive.events = ev; derive.rev = S.rev; derive.run = S.run; derive.d = d;
  return d;
}
// events with a time in [from, to]: by binary search when the events are in time order (a finished run), else a scan
function eventsBetween(from, to) {
  const ev = S.events, d = derive();
  if (!d.sorted) return ev.filter((e) => ms(e) >= from && ms(e) <= to);
  let lo = 0, hi = ev.length;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (ms(ev[mid]) < from) lo = mid + 1; else hi = mid; }
  const out = [];
  for (let k = lo; k < ev.length && ms(ev[k]) <= to; k++) out.push(ev[k]);
  return out;
}
// the newest events back to `since` (live order is append order, close to time order)
function recentEvents(since) {
  const ev = S.events, out = [];
  for (let k = ev.length - 1; k >= 0; k--) { const t = ms(ev[k]); if (t >= since) out.push(ev[k]); else if (since - t > 60000) break; }
  return out.reverse();
}

function runInfo() {
  if (runInfo.rev === S.rev && runInfo.doc === S.doc && runInfo.run === S.run) return runInfo.val;
  const val = runInfo_();
  Object.assign(runInfo, {rev: S.rev, doc: S.doc, run: S.run, val});
  return val;
}
function runInfo_() {
  const m = S.doc?.manifest || {}, d = derive();
  const selected = (m.selected || []).filter((id) => scen(id)?.implemented !== false);
  const sel = new Set(selected);
  // a group also runs the scenarios it carries that were not chosen (and prerequisite groups run whole): those results
  // count apart ("also ran"), never in "X of Y", where Y is the chosen checks
  const all = S.doc?.results || [];
  const res = all.filter((r) => sel.has(r.id));
  const extra = all.filter((r) => !sel.has(r.id) && ["passed", "failed", "flaky"].includes(r.status));
  const count = (st) => res.filter((r) => r.status === st).length;
  const liveDone = Object.values(d.cases).filter((c) => c.result && sel.has(c.id));
  const passed = res.length ? count("passed") + count("flaky") : liveDone.filter((c) => c.result !== "failed").length;
  const failed = res.length ? count("failed") : liveDone.filter((c) => c.result === "failed").length;
  const running = S.live || m.state === "running";
  const open = [...d.order].reverse().map((id) => d.cases[id]).filter((c) => c && !c.result);
  const current = open.find((c) => sel.has(c.id)) || open[0];
  const lastChosen = [...d.order].reverse().find((id) => sel.has(id));
  const verdict = m.verdict || d.finished?.detail?.verdict;
  const executed = res.filter((r) => ["passed", "failed", "flaky"].includes(r.status)).length;
  const stopped = !running && verdict === "FAIL" && passed === 0 && (d.preflight || executed <= 1 || res.every((r) => r.status !== "passed"))
                  && (res.filter((r) => r.status === "not-run").length >= Math.max(1, selected.length * 0.6));
  const total = selected.length;
  const left = Math.max(0, total - passed - failed - (current ? 1 : 0));
  const extraFailed = extra.filter((r) => r.status === "failed").length;
  return {m, d, res, extra, extraFailed, sel, lastChosen, selected, passed, failed, running, current, verdict, stopped, total, left,
          dry: S.doc && !S.doc.results && !running, empty: m.empty};
}

function stopHint() {
  const d = derive(), res = S.doc?.results || [];
  const reason = d.preflight?.detail?.reason || (res.find((r) => r.status === "failed") || res.find((r) => r.reason) || {}).reason || "";
  // the failure's own reason first; the diagnostics (container states, every container's log) only when it says nothing
  const find = (hay) => (S.meta.stop_hints || []).find((h) => { try { return new RegExp(h.match, "i").test(hay); } catch (_) { return false; } });
  const hint = find(reason) || find(S.diag);
  return {reason, hint};
}

function metricValues(m) {
  const out = [];
  for (const e of derive().samples[m.event] || []) { const v = Number((e.detail || {})[m.field]); if (!Number.isNaN(v)) out.push(v); }
  return out;
}
function paymentsSent() {
  const d = derive();
  let n = 0;
  for (const t of d.txns.values()) if (t.events.some((e) => e.kind === "call" && nodeOf(e.component) === limitNodeId())) n++;
  return n || d.txns.size;
}
function limitNodeId() { const m = (S.meta.metrics || []).find((x) => x.limit); return m ? nodeOf((derive().samples[m.event] || [])[0]?.component || "") : null; }

/* ------------------------------------------------------------------ loading */
async function loadRuns() {
  S.runs = await api("/api/runs");
  const pick = $("#runpick");
  pick.innerHTML = S.runs.length ? S.runs.map((r) => `<option value="${esc(r.id)}">${esc(runLabel(r))}</option>`).join("") : '<option value="">no runs yet</option>';
  if (S.run) pick.value = S.run;
}
function runLabel(r) {
  const when = (r.started || "").replace("T", " ").slice(5, 16);
  const what = r.state === "running" ? "running now" : r.verdict === "PASS" ? "all good" : r.verdict === "FAIL" ? "needs a look" : r.verdict === "VOID" ? "void" : r.dry_run ? "practice run" : r.state;
  return r.name ? `${r.name} — ${when} · ${what}` : `${when} · ${what}`;
}
async function openRun(id, tries = 0) {
  clearTimeout(openRun.t);
  if (S.es) { S.es.close(); S.es = null; }
  Object.assign(S, {run: id || null, events: [], doc: null, live: false, node: null, step: null, sel: null, selPinned: false, starting: false, paused: false, pausedEvents: null, diag: "", clean: {state: "none", ask: false, err: null}});
  S.follow.txn = null; S.rev++;
  if (!id) return render();
  try { S.doc = await api(`/api/runs/${encodeURIComponent(id)}`); } catch (e) { S.doc = null; toast(`That run was not found`); return render(); }
  if (!S.doc.manifest || !S.doc.manifest.run_id) {
    // a run started a moment ago: the runner has not written its plan yet. Show it as starting and look again.
    S.starting = true; render();
    if (tries < 90) openRun.t = setTimeout(() => { if (S.run === id) openRun(id, tries + 1); }, 1000);
    return;
  }
  S.starting = false;
  if (S.doc.live || S.doc.manifest?.state === "running") {
    // a run already going: load what it has so far in one (compressed) request, then follow only what comes next
    const tr = await api(`/api/runs/${encodeURIComponent(id)}/trace`).catch(() => ({events: []}));
    if (S.run !== id) return;
    S.events = tr.events || []; S.live = true; follow(id, S.events.length);
  }
  else {
    const tr = await api(`/api/runs/${encodeURIComponent(id)}/trace`).catch(() => ({events: []}));
    S.events = (tr.events || []).sort((a, b) => ms(a) - ms(b));
    const diag = (S.doc.logs || []).find((f) => /diagnostics|preflight/.test(f));
    if (diag) S.diag = await fetch(`/api/runs/${encodeURIComponent(id)}/log/${encodeURIComponent(diag)}`).then((r) => (r.ok ? r.text() : "")).catch(() => "");
    const c = await api(`/api/runs/${encodeURIComponent(id)}/cleanup`).catch(() => null);
    if (c && c.state !== "none") { S.clean.state = c.state; S.clean.auto = !!c.auto; if (c.state === "running") pollClean(id); }
  }
  S.rev++; render();
}
function follow(id, from = 0) {
  const es = new EventSource(`/api/runs/${encodeURIComponent(id)}/events${from ? `?from=${from}` : ""}`);
  S.es = es; let pending = false;
  es.addEventListener("trace", (e) => {
    try { S.events.push(JSON.parse(e.data)); } catch (_) { return; }
    S.rev++;
    if (!pending) { pending = true; setTimeout(() => { pending = false; if (S.screen !== "start") render(true); }, 500); }
  });
  es.addEventListener("end", async () => {
    es.close(); S.es = null; S.live = false;
    const keep = {sel: S.sel, pinned: S.selPinned};
    await loadRuns(); await openRun(id);
    if (S.screen === "now") Object.assign(S, {sel: keep.sel, selPinned: keep.pinned});
    const labRun = S.doc?.manifest?.warm || S.doc?.manifest?.prep;
    toast(labRun ? "Finished" : "The test has finished. Cleaning up by itself…");
    if (labRun) { pollLab(); render(true); return; }
    setTimeout(async () => {   // the console cleans up a finished run by itself: show it as it happens
      if (S.run !== id) return;
      const c = await api(`/api/runs/${encodeURIComponent(id)}/cleanup`).catch(() => null);
      if (c && c.state !== "none") { S.clean.state = c.state; S.clean.auto = !!c.auto; render(true); if (c.state === "running") pollClean(id); }
    }, 1500);
  });
}

/* ------------------------------------------------------------------ journey map */
// The live map: nodes placed by the target (x: column 0..~4, y: row 0..2), the hub layout. A node with `badge: true`
// is drawn as a small round badge sitting on its line (a test tool on a road). Straight lines in a row or a column,
// soft curves between rows, no arrows. Live links glow and carry dots: indigo out (the request), green back (the answer).
function topoState(scene) {
  const key = [scene, S.rev, S.run, S.node, S.follow.txn, S.sel, S.testEvents && S.testEvents.length, S.live].join("|");
  if (topoState.key === key) return topoState.val;
  const val = topoState_(scene);
  topoState.key = key; topoState.val = val;
  return val;
}
function topoState_(scene) {
  const t = S.meta.topology, ns = t.nodes || [];
  const d = derive(), info = runInfo();
  const now = d.t1 || Date.now();
  const hint = scene === "stopped" ? stopHint().hint : null;
  const followTxn = scene === "follow" ? d.txns.get(S.follow.txn) : null;
  const steps = {};
  if (followTxn) { let k = 0; for (const e of followTxn.events) { const n = nodeOf(e.component); if (!steps[n] && node(n)) steps[n] = ++k; } }
  const recent = (id) => { const e = d.lastNode[id]; return e && (now - ms(e)) < 15000; };
  const limit = (S.meta.metrics || []).find((m) => m.limit);
  const status = (n) => {
    if (scene === "stopped") return hint && hint.node === n.id ? "stopped" : "waiting";
    if (scene === "follow") return steps[n.id] ? "done" : n.role === "oracle" ? "watching" : "unused";
    if (n.role === "oracle") return info.running ? "watching" : (d.oracle.length ? "done" : "waiting");
    if (scene === "test") return S.testNodes && S.testNodes.has(n.id) ? (info.running && S.testRunning ? (recent(n.id) ? "working" : "waiting") : "done") : "unused";
    if (!info.running) return d.byNode[n.id] ? "done" : "waiting";
    if (limit && nodeOf((d.samples[limit.event] || []).slice(-1)[0]?.component || "") === n.id) {
      const v = metricValues(limit).slice(-1)[0], L = S.meta.limits[limit.limit]?.value;
      if (v != null && L && v >= 0.75 * L) return "busy";
    }
    return recent(n.id) || onHot(n.id) ? "working" : "waiting";
  };
  const byId = Object.fromEntries(ns.map((n) => [n.id, n]));
  const hot = new Set();
  const seenPair = new Set();   // a path is looked up once per pair of parts, not once per event (a BFS each)
  const markPath = (a, b) => { const k = a + ">" + b; if (seenPair.has(k)) return; seenPair.add(k); pathBetween(a, b).forEach((i) => hot.add(i)); };
  const evs = scene === "follow" ? (followTxn?.events || []) : scene === "test" ? (S.testEvents || [])
    : info.running ? recentEvents(now - 15000) : scene === "now" ? S.events : [];
  for (const e of evs) {
    const a = e.from && nodeOf(e.from), b = e.to && nodeOf(e.to), c = nodeOf(e.component);
    if (a && b && byId[a] && byId[b]) markPath(a, b);
    else if (byId[c] && byId[c].role !== "oracle") markPath(ns.find((n) => n.role === "client")?.id, c);
  }
  function onHot(id) { return [...hot].some((k) => { const e = (t.edges || [])[k]; return e && (e.from === id || e.to === id); }); }
  return {ns, byId, status, hot, steps, hint, animate: info.running && S.live && scene !== "follow" && scene !== "stopped"};
}
// The parts of the map a step's words name ("…waiting to leave the notebook" → the notebook), by each part's plain name
// and engineer label; used to light the parts of the picked step, and to mark the steps that use a clicked part.
function stepParts(step) {
  if (!step) return new Set();
  if (!stepParts.keys) {
    stepParts.keys = (S.meta.topology.nodes || []).filter((n) => n.role !== "oracle" || true).map((n) => [n.id,
      [n.plain, n.label].filter(Boolean).map((w) => w.toLowerCase().replace(/^the /, "").replace(/ · .*$/, "")).filter((w) => w.length > 3)]);
  }
  const text = (Array.isArray(step) ? step.join(" ") : String(step)).toLowerCase(), out = new Set();
  for (const [id, words] of stepParts.keys) if (words.some((w) => new RegExp(`\\b${w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`).test(text))) out.add(id);
  return out;
}
function topoSvg(scene) {
  const t = S.meta.topology, M = topoState(scene), {ns, byId, status, hot, steps, hint} = M;
  if (!ns.length) return "";
  const W = 108, H = 40, VW = 780, VH = 360, COL = 158, ROWY = [36, 160, 290];
  const P = {};
  for (const n of ns) {
    const x = 14 + n.x * COL, y = ROWY[Math.round(n.y)] ?? 36 + n.y * 125;
    P[n.id] = n.badge ? {badge: true, cx: x + W / 2, cy: y + H / 2, x: x + W / 2 - 15, y: y + H / 2 - 15, w: 30, h: 30}
                      : {cx: x + W / 2, cy: y + H / 2, x, y, w: W, h: H};
  }
  // Boundaries: each zone is a soft box around its parts with its name on top (callers | our system | who we call).
  let zones = "";
  const ZT = {client: ["#FFF7ED", "#FDBA74", "#C2410C"], system: ["#EEF2FF", "#A5B4FC", "#4338CA"], store: ["#ECFEFF", "#67E8F9", "#0E7490"],
              mock: ["#F5F3FF", "#C4B5FD", "#6D28D9"], fault: ["#FEF2F2", "#FCA5A5", "#B91C1C"], oracle: ["#F0FDF4", "#86EFAC", "#15803D"]};
  for (const z of t.zones || []) {
    const ps = (z.nodes || []).map((id) => P[id]).filter(Boolean); if (!ps.length) continue;
    const x0 = Math.min(...ps.map((q) => q.x)) - 10, x1 = Math.max(...ps.map((q) => q.x + q.w)) + 10;
    const y0 = Math.min(...ps.map((q) => q.y)) - 24, y1 = Math.max(...ps.map((q) => q.y + q.h)) + 10;
    const [fill, line, ink] = ZT[z.tint] || ZT.system, name = S.simple ? (z.plain || z.label) : z.label;
    zones += `<g class="tzone" data-zone="${esc(z.id)}"><rect x="${x0}" y="${y0}" width="${x1 - x0}" height="${y1 - y0}" rx="16" fill="${fill}" fill-opacity=".55" stroke="${line}" stroke-width="1.3" stroke-dasharray="6 5"/>`
      + `<text x="${x0 + 12}" y="${y0 + 15}" font-size="9.5" font-weight="700" letter-spacing=".06em" fill="${ink}">${esc(name.toUpperCase())}</text></g>`;
  }
  const clicked = S.node && byId[S.node] ? S.node : null;
  const parts = !clicked && (scene === "test" || scene === "now") && S.screen === "now" && S.stepParts && S.stepParts.size ? S.stepParts : null;
  const focus = clicked || (parts ? "step" : null);
  const near = new Set(clicked ? [clicked] : parts ? [...parts] : []), nearEdge = new Set();
  (t.edges || []).forEach((e, k) => { if (clicked && (e.from === clicked || e.to === clicked)) { near.add(e.from); near.add(e.to); nearEdge.add(k); } });
  if (parts) { const ps = [...parts]; for (let a = 0; a < ps.length; a++) for (let b = a + 1; b < ps.length; b++) pathBetween(ps[a], ps[b]).forEach((k) => nearEdge.add(k)); }
  const cub = (p0, c1, c2, p3, u) => [0, 1].map((k) => (1 - u) ** 3 * p0[k] + 3 * (1 - u) ** 2 * u * c1[k] + 3 * (1 - u) * u * u * c2[k] + u ** 3 * p3[k]);
  let lines = "", texts = "";
  (t.edges || []).forEach((e, i) => {
    const A = P[e.from], B = P[e.to]; if (!A || !B) return;
    let p0, p3, c1, c2;
    if (Math.abs(A.cy - B.cy) < 2) {                                   // same row: side to side
      const [L, R] = A.cx < B.cx ? [A, B] : [B, A];
      p0 = [L.x + L.w, L.cy]; p3 = [R.x, R.cy];
      if (A !== L) [p0, p3] = [p3, p0];
    } else if (Math.abs(A.cx - B.cx) < 2) {                            // same column: top to bottom
      const [U, D] = A.cy < B.cy ? [A, B] : [B, A];
      p0 = [U.cx, U.y + U.h]; p3 = [D.cx, D.y];
      if (A !== U) [p0, p3] = [p3, p0];
    } else {                                                           // between rows: a soft curve
      const down = B.cy > A.cy, off = (o, other) => (o.badge ? 0 : Math.sign(other.cx - o.cx) * (o.w / 2 - 14));
      p0 = [A.cx + off(A, B), down ? A.y + A.h : A.y]; p3 = [B.cx + off(B, A) * 0, down ? B.y : B.y + B.h];
      const dy = p3[1] - p0[1];
      c1 = [p0[0], p0[1] + dy * 0.69]; c2 = [p3[0], p0[1] + dy * 0.36];
    }
    const curve = !!c1, dd = curve ? `M${p0} C${c1} ${c2} ${p3}` : `M${p0} L${p3}`;
    const rd = curve ? `M${p3} C${c2} ${c1} ${p0}` : `M${p3} L${p0}`;
    const isHot = hot.has(i), watch = byId[e.from]?.role === "oracle" || byId[e.to]?.role === "oracle";
    const broken = scene === "stopped" && hint && (e.from === hint.node || e.to === hint.node);
    const on = !focus || nearEdge.has(i) || (clicked && near.has(e.from) && near.has(e.to));
    const len = Math.hypot(p3[0] - p0[0], p3[1] - p0[1]), dur = Math.max(1.4, len / 70).toFixed(1);
    lines += `<g opacity="${on ? 1 : 0.28}"><path id="tl${i}" d="${dd}" fill="none" stroke="${broken ? "#DC2626" : "#D3D8E2"}" stroke-width="1.6" stroke-linecap="round"${watch || broken ? ' stroke-dasharray="3 5"' : ""}/>`;
    if (isHot) {
      lines += `<path d="${dd}" fill="none" stroke="#C7D2FE" stroke-width="7" stroke-linecap="round" opacity=".55"/><path class="${M.animate ? "tflow" : ""}" d="${dd}" fill="none" stroke="#6366F1" stroke-width="2" stroke-linecap="round"${M.animate ? ' stroke-dasharray="5 9"' : ""}/>`;
      if (M.animate) {
        lines += `<path id="tr${i}" d="${rd}" fill="none" stroke="none"/>`
          + [["tl", 0, "#4F46E5", 3.6], ["tl", dur / 2, "#4F46E5", 3.6], ["tr", 0.4, "#16A34A", 3.2]].map(([k, b, c, r]) =>
            `<circle r="${r}" fill="${c}" filter="url(#tglow)"><animateMotion dur="${dur}s" begin="-${b}s" repeatCount="indefinite"><mpath href="#${k}${i}"/></animateMotion></circle>`).join("");
      }
    }
    lines += "</g>";
    if (e.label) {
      const m = curve ? cub(p0, c1, c2, p3, 0.5) : [(p0[0] + p3[0]) / 2, (p0[1] + p3[1]) / 2];
      const vertical = !curve && p0[0] === p3[0];
      const badgeNear = Object.values(P).some((q) => q.badge && Math.abs(q.cx - m[0]) < 40 && Math.abs(q.cy - m[1]) < 10);
      const x = vertical ? m[0] + 8 : m[0] - (badgeNear ? 40 : 0), y = vertical ? m[1] + 3 : m[1] - 7;
      texts += `<text x="${x}" y="${y}" opacity="${on ? 1 : 0.3}" font-size="10" font-weight="${isHot ? 700 : 500}" fill="${isHot ? "#4338CA" : "#94A3B8"}" text-anchor="${vertical ? "start" : "middle"}" stroke="#fff" stroke-width="4" paint-order="stroke">${esc(e.label)}</text>`;
    }
  });
  const STC = {working: ["Working", "#16A34A", 1], busy: ["Busy", "#D97706", 1], stopped: ["Stopped", "#DC2626", 0], waiting: ["Idle", "#94A3B8", 0],
               watching: ["Watching", "#4F46E5", 0], done: ["Done", "#16A34A", 0], unused: ["Not used", "#94A3B8", 0]};
  const TINT = {oracle: ["#DCFCE7", "#15803D"], client: ["#FFEDD5", "#C2410C"], system: ["#E0E7FF", "#4338CA"], store: ["#CFFAFE", "#0E7490"],
                fault: ["#FEE2E2", "#B91C1C"], mock: ["#EDE9FE", "#6D28D9"]};
  let boxes = "";
  for (const n of ns) {
    const p = P[n.id], st = status(n), [word, dot, pulse] = STC[st] || STC.waiting, [tint, ink] = TINT[n.role] || TINT.system;
    const sel = S.node === n.id || (parts && parts.has(n.id)), used = !["waiting", "unused"].includes(st) || n.role === "oracle";
    const op = focus ? (near.has(n.id) ? 1 : 0.35) : used ? 1 : 0.7;
    const title = S.simple ? (n.plain || n.label) : n.label, tool = n.role === "oracle" || n.role === "fault";
    const aria = `${n.plain || n.label}, ${word}. ${n.does || ""}`;
    if (p.badge) {
      boxes += `<g class="tnode" data-node="${esc(n.id)}" role="button" tabindex="0" aria-label="${esc(aria)}" opacity="${op}" transform="translate(${p.cx} ${p.cy})">
        <circle r="15" fill="#fff" stroke="${sel ? "#4F46E5" : st === "stopped" ? "#DC2626" : "#FCA5A5"}" stroke-width="${sel ? 2 : 1.6}" stroke-dasharray="3 3"/><circle r="10.5" fill="${tint}"/>
        <g transform="translate(-6 -6) scale(.5)"><path d="${ICON[n.role] || ICON.system}" fill="none" stroke="${ink}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></g>
        <text y="30" font-size="9.5" font-weight="600" fill="${ink}" text-anchor="middle" stroke="#fff" stroke-width="4" paint-order="stroke">${esc(title)}</text></g>`;
      continue;
    }
    boxes += `<g class="tnode" data-node="${esc(n.id)}" role="button" tabindex="0" aria-label="${esc(aria)}" opacity="${op}" transform="translate(${p.x} ${p.y})">
      <rect width="${W}" height="${H}" rx="11" fill="#fff" stroke="${sel ? "#4F46E5" : st === "stopped" ? "#DC2626" : used ? "#C7D2FE" : "#E3E6ED"}" stroke-width="${sel || st === "stopped" ? 2 : 1.2}"${tool ? ' stroke-dasharray="3 3"' : ""}/>
      <circle cx="20" cy="20" r="11" fill="${tint}"/><g transform="translate(14 14) scale(.5)"><path d="${ICON[n.role] || ICON.system}" fill="none" stroke="${ink}" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"/></g>
      <text x="37" y="17.5" font-size="10.8" font-weight="700" fill="#0F172A">${esc(title.length > 16 ? title.slice(0, 15) + "…" : title)}</text>
      <circle cx="40" cy="28" r="2.8" fill="${dot}"${pulse ? ' class="pulse"' : ""}/><text x="46" y="31" font-size="9.3" font-weight="600" fill="${dot}">${word}</text>
      ${steps[n.id] ? `<circle cx="${W - 2}" cy="2" r="9" fill="#4F46E5"/><text x="${W - 2}" y="5.5" font-size="10" font-weight="700" fill="#fff" text-anchor="middle">${steps[n.id]}</text>` : ""}</g>`;
  }
  return `<svg class="topo" viewBox="0 0 ${VW} ${VH}" role="group" aria-label="Map of the system${M.animate ? ", live" : ""}" font-family="Inter, system-ui, sans-serif">
    <defs><filter id="tglow" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="2.2" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
    <pattern id="tdots" width="16" height="16" patternUnits="userSpaceOnUse"><circle cx="1" cy="1" r="1" fill="#E5E8EF"/></pattern></defs>
    <rect width="${VW}" height="${VH}" rx="14" fill="url(#tdots)"/>${zones}${lines}${texts}${boxes}</svg>`;
}
function topoLegend(scene) {
  const anim = topoState(scene).animate;
  return `<div class="legend" style="font-size:12.5px"><span><span class="sw" style="background:#16A34A;border-radius:5px"></span>Working</span><span><span class="sw" style="background:#D97706;border-radius:5px"></span>Busy</span><span><span class="sw" style="background:#DC2626;border-radius:5px"></span>Stopped</span><span><span class="sw" style="background:#94A3B8;border-radius:5px"></span>Idle</span>${anim ? '<span><span class="sw" style="background:#4F46E5;border-radius:5px;box-shadow:0 0 6px #818CF8"></span>request</span><span><span class="sw" style="background:#16A34A;border-radius:5px;box-shadow:0 0 6px #4ADE80"></span>answer</span>' : ""}<span><span class="sw" style="border:1.2px dashed #94A3B8;background:none;width:16px"></span>test tool</span></div>`;
}
function journeyMap(scene) {
  const t = S.meta.topology, ns = t.nodes || [];
  if (!ns.length) return "";
  const d = derive(), info = runInfo(), {byId, steps, hint} = topoState(scene);
  const followTxn = scene === "follow" ? d.txns.get(S.follow.txn) : null;
  const limit = (S.meta.metrics || []).find((m) => m.limit);
  const sel = S.node && byId[S.node] ? S.node : (scene === "stopped" && hint?.node) || (scene === "follow" ? Object.keys(steps)[2] || Object.keys(steps)[0] : null) || ns.find((n) => n.role === "mock")?.id || ns[0].id;
  const sn = byId[sel], [stint, sink] = ROLE[sn.role] || ROLE.system;
  const last = d.lastNode[sel];
  const nowText = scene === "stopped" && hint && hint.node === sel ? hint.plain
    : scene === "follow" ? ((followTxn?.events || []).filter((e) => nodeOf(e.component) === sel).map((e) => say(e)?.t).filter(Boolean).join(". ") || "Not used by this payment.")
    : last ? `${say(last)?.t || "Busy"}${S.live ? ` (${ago(ms(last) + (Date.now() - (d.t1 || Date.now())))})` : ""}.` : (info.running ? "Nothing yet in this test." : "Not used in this run.");
  const facts = scene === "follow" ? [] : [[fmt(d.byNode[sel] || 0), "things it did in this run"], ...(limit && limitNodeId() === sel ? [[`${metricValues(limit).slice(-1)[0] ?? "—"} / ${S.meta.limits[limit.limit]?.value}`, "requests at once now / most allowed"]] : [])];
  const heading = scene === "stopped" ? "Where it stopped" : scene === "follow" ? "The path of this payment" : "How a payment travels through the system";
  const subheading = scene === "stopped" ? "The red part could not start, so the parts after it never got their turn."
    : scene === "follow" ? "The numbers show the order of each step. Click a part to read what happened there."
    : "Each box is one part of the system. Click one to see what it did in this run.";
  return `<section class="card stack" aria-labelledby="jm-h" style="gap:16px">
    <div style="display:flex;flex-wrap:wrap;align-items:center;gap:12px 20px"><div class="grow" style="flex:1 1 360px"><h2 id="jm-h">${heading}</h2><p class="muted" style="font-size:14px;margin-top:4px">${subheading}</p></div>
      <div class="seg" role="group" aria-label="Words on the map"><button type="button" data-words="simple" aria-pressed="${S.simple}">Simple words</button><button type="button" data-words="tech" aria-pressed="${!S.simple}">Engineer words</button></div></div>
    <div style="max-width:980px;width:100%;margin:0 auto">${topoSvg(scene)}</div>
    <div class="soft grid3" style="gap:18px;padding:20px">
      <div class="stack" style="gap:10px"><div style="display:flex;align-items:center;gap:12px"><span class="ic" style="width:44px;height:44px;border-radius:12px;display:flex;align-items:center;justify-content:center;background:${stint}"><svg aria-hidden="true" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="${sink}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="${ICON[sn.role] || ICON.system}"/></svg></span>
        <div><div style="font-size:18px;font-weight:700">${esc(sn.plain || sn.label)}</div><div class="dim" style="font-size:13px">Engineers call it <b style="color:#334155">${esc(sn.label)}</b></div></div></div>
        <p style="line-height:1.55">${esc(sn.what || sn.does || "")}</p></div>
      <div class="stack" style="gap:10px"><div class="eyebrow">${scene === "follow" ? "For this payment" : scene === "stopped" ? "What happened here" : S.live ? "Right now" : "Last thing it did"}</div><p style="line-height:1.55">${esc(nowText)}</p>
        <div style="display:flex;flex-wrap:wrap;gap:10px">${facts.map(([v, k]) => `<div style="flex:1 1 140px;padding:10px 12px;border-radius:12px;background:#fff;border:1px solid var(--line)"><div style="font-size:20px;font-weight:700">${esc(v)}</div><div class="dim" style="font-size:12px">${esc(k)}</div></div>`).join("")}</div></div></div>
    ${topoLegend(scene)}
  </section>`;
}
function pathBetween(from, to) {
  if (!from || !to || from === to) return [];
  const es = S.meta.topology.edges || [], adj = {};
  es.forEach((e, i) => { if (node(e.from)?.role === "oracle" || node(e.to)?.role === "oracle") return; (adj[e.from] = adj[e.from] || []).push([e.to, i]); (adj[e.to] = adj[e.to] || []).push([e.from, i]); });
  const prev = {[from]: null}, q = [from];
  while (q.length) { const n = q.shift(); if (n === to) break; for (const [m, i] of adj[n] || []) if (!(m in prev)) { prev[m] = [n, i]; q.push(m); } }
  if (!(to in prev)) return [];
  const out = []; for (let n = to; prev[n]; n = prev[n][0]) out.push(prev[n][1]); return out;
}

/* ------------------------------------------------------------------ screen: what's happening */
function headline(i) {
  const pct = (n) => (i.total ? (100 * n / i.total).toFixed(2) : 0) + "%";
  const cur = i.running && i.current && scen(i.current.id);
  let pill, h1, lead;
  if (i.running) {
    pill = i.failed ? `<span class="pill warn"><span class="dot pulse"></span>Testing now · ${plural(i.failed, "check")} did not work</span>` : `<span class="pill ok"><span class="dot pulse"></span>Testing now · everything fine so far</span>`;
    h1 = `${fmt(i.passed + i.failed)} of ${fmt(i.total)} checks done. ${i.failed ? `${plural(i.failed, "check")} did not work.` : "Nothing has broken."}`;
    lead = cur ? `Right now we are checking: <b>${esc(cur.plain_title.charAt(0).toLowerCase() + cur.plain_title.slice(1))}</b>.` : "Getting the system ready…";
  } else if (i.dry || i.empty != null) {
    pill = '<span class="pill dim">Practice run · nothing was sent</span>';
    h1 = i.empty ? "Nothing needed to run." : `A practice run of ${plural(i.selected.length, "check")}.`;
    lead = esc(i.empty || "A practice run only shows the plan: which checks would run and in what order. Start a real test to run them.");
  } else if (i.m.stopped) {
    pill = '<span class="pill dim">Stopped by you</span>';
    h1 = `You stopped the test after ${fmt(i.passed + i.failed)} of ${fmt(i.total)} checks.`;
    lead = `${i.failed ? `${plural(i.failed, "check")} did not work before it stopped. ` : ""}After stopping, the test system is switched off again, so the next test can start cleanly.`;
  } else {
    const good = i.verdict === "PASS";
    pill = good ? '<span class="pill ok">Finished · all good</span>' : i.verdict === "VOID" ? '<span class="pill warn">Finished · not valid</span>' : '<span class="pill bad">Finished · something needs a look</span>';
    h1 = `${fmt(i.passed)} of ${fmt(i.total)} checks passed.`;
    const also = i.extraFailed ? ` ${plural(i.extraFailed, "more check")} that ran alongside yours also did not work.` : "";
    lead = good ? `Every check worked and every safety rule was kept.${i.extra.length ? ` ${plural(i.extra.length, "more check")} ran alongside yours, because they share a step.` : ""}`
      : i.verdict === "VOID" ? "The settings changed since this test was saved, so its result does not count."
      : `${i.failed ? `${plural(i.failed, "check")} did not work.` : "Your checks all worked."}${i.total - i.passed - i.failed > 0 ? ` ${plural(i.total - i.passed - i.failed, "check")} did not run.` : ""}${also} The report card explains each one in plain words.`;
  }
  return {pill, h1, lead, cur};
}

function viewNow() {
  if (!S.run || !S.doc) return noRun();
  if (S.starting) return `<section class="card hero"><div class="grow stack" style="gap:12px"><span class="pill run"><span class="dot pulse"></span>Starting</span><h1>Getting the test ready…</h1>
    <p class="lead">The plan of this run is being made. This page switches to the live view by itself in a few seconds.</p></div></section>`;
  const i = runInfo();
  if (i.stopped) return viewStopped(i);
  return viewHome(i);
}

/* ------------------------------------------------------------------ landing: plan · steps · live map · details · console */
function planOrder(i) {
  const rank = {};
  let k = 0;
  for (const p of i.m.plan || []) for (const g of p.groups || []) if (!(g.group in rank)) rank[g.group] = k++;
  return i.selected.map((id, n) => [id, n]).sort((a, b) => ((rank[scen(a[0])?.group] ?? 999) - (rank[scen(b[0])?.group] ?? 999)) || a[1] - b[1]).map((x) => x[0]);
}
function resultOf(id) {
  if (resultOf.doc !== S.doc) { resultOf.doc = S.doc; resultOf.map = new Map(((S.doc && S.doc.results) || []).map((r) => [r.id, r])); }
  return resultOf.map.get(id);
}
function checkState(id, i) {
  const r = resultOf(id), c = i.d.cases[id];
  if (r && ["passed", "flaky"].includes(r.status)) return "ok";
  if (r && r.status === "failed") return "bad";
  if (r && r.status === "not-run") return "skip";
  if (c && c.result) return c.result === "failed" ? "bad" : "ok";
  if (c) return i.running ? "run" : "skip";
  return i.running ? "next" : i.dry || i.empty != null ? "plan" : "skip";
}
const CHECK_LOOK = {
  ok: ["#16A34A", "#fff", "#16A34A", "Worked", "#556070"], bad: ["#DC2626", "#fff", "#DC2626", "Did not work", "#B91C1C"],
  run: ["#fff", "#4F46E5", "#4F46E5", "Running", "#4338CA"], next: ["#fff", "#94A3B8", "#CBD2DE", "To come", "#64748B"],
  skip: ["#fff", "#94A3B8", "#CBD2DE", "Did not run", "#64748B"], never: ["#fff", "#94A3B8", "#CBD2DE", "Not played yet", "#64748B"],
  queued: ["#fff", "#4F46E5", "#C7D2FE", "Waiting its turn", "#4338CA"], plan: ["#fff", "#64748B", "#CBD2DE", "In the plan", "#64748B"],
};
function testWindow(id, i) {
  const key = id + "|" + S.rev + "|" + S.run;
  if (testWindow.key === key) return testWindow.val;
  testWindow.key = key;
  return (testWindow.val = testWindow_(id, i));
}
function testWindow_(id, i) {
  const c = i.d.cases[id];
  if (!c) return [];
  const end = c.ended || (i.running ? Infinity : i.d.t1);
  return eventsBetween(c.started, end).filter((e) => e.kind !== "meta" && e.kind !== "step");
}
function viewHome(i, L = null) {
  // L: the lab drives this screen (its check list, each check's latest state, its buttons); without it, one run's plan
  const order = L ? L.order : planOrder(i), states = L ? L.states : Object.fromEntries(order.map((id) => [id, checkState(id, i)]));
  if (!order.length) {   // nothing chosen (an empty change, or a plan with no checks): say so instead of an empty page
    const {pill, h1, lead} = headline(i);
    return `<section class="card hero"><div class="grow stack" style="gap:12px">${pill}<h1>${esc(i.empty != null ? "Nothing needed to run." : h1)}</h1><p class="lead">${i.empty != null ? esc(i.empty) : lead}</p></div>
      <div class="side"><a class="btn pri" href="#/start">Start a test</a></div></section>`;
  }
  const runningNow = i.running && i.current && states[i.current.id] ? i.current.id : null;
  if (!L && i.running && !S.selPinned && (runningNow || i.lastChosen)) S.sel = runningNow || i.lastChosen;   // follow the run until a check is picked
  if (!S.sel || !states[S.sel]) S.sel = runningNow || order.find((id) => states[id] === "bad") || i.lastChosen || order[0];
  const sc = scen(S.sel) || {id: S.sel, plain_title: S.sel, steps: [], oracle: []}, st = states[S.sel], c = i.d.cases[S.sel];
  const win = testWindow(S.sel, i), liveTest = i.running && st === "run";
  S.testEvents = win; S.testNodes = new Set();
  for (const e of win) { const n = nodeOf(e.component); if (!S.testNodes.has(n) && node(n)) S.testNodes.add(n); }
  S.testRunning = liveTest;
  const {pill, h1, lead} = headline(i);
  const pct = (n) => (i.total ? (100 * n / i.total).toFixed(2) : 0) + "%";
  const counts = {ok: 0, bad: 0, run: 0, next: 0, skip: 0, plan: 0, never: 0, queued: 0};
  order.forEach((id) => counts[states[id]]++);
  // plan list, with a heading where the kind of check changes
  let lastSuite = null;
  const plan = order.map((id, n) => {
    const s = scen(id) || {}, k = states[id], [bg, ink, line, word, noteInk] = CHECK_LOOK[k], cs = i.d.cases[id];
    const secs = cs && cs.started ? ((cs.ended || i.d.t1) - cs.started) / 1000 : resultOf(id)?.seconds;
    const head = s.suite !== lastSuite ? `<div class="plan-head">${esc(suiteName(s.suite))}</div>` : "";
    lastSuite = s.suite;
    const replay = L ? "" : k === "bad" && !i.running ? `<button type="button" class="replay-mini" data-replay="${esc(id)}" title="Run this check again by itself" aria-label="Replay ${esc(s.plain_title || id)}">↻ Replay</button>` : "";
    const proof = L ? L.tools(id, k) : !i.running && S.doc?.manifest?.evidence?.checks && (k === "ok" || k === "bad") ? `<a class="ev-mini" target="_blank" rel="noopener" href="/api/runs/${encodeURIComponent(S.run)}/evidence/${encodeURIComponent(id)}" title="Evidence for this check" aria-label="Evidence for ${esc(s.plain_title || id)}">Evidence</a>` : "";
    return `${head}<div class="plan-row"><span class="row-tools">${proof}${replay}</span><button type="button" class="plan-item${S.sel === id ? " sel" : ""}" data-sel="${esc(id)}" aria-pressed="${S.sel === id}">
      <span class="plan-mark${k === "run" ? " pulse-ring" : ""}" style="background:${bg};color:${ink};border-color:${line}">${k === "ok" ? "✓" : k === "bad" ? "!" : n + 1}</span>
      <span class="plan-txt"><span class="t"${k === "run" ? ' style="font-weight:700"' : ""}>${esc(s.plain_title || id)}</span><span class="n" style="color:${noteInk}">${word}${L && L.note(id) ? " · " + esc(L.note(id)) : secs && k !== "next" && !L ? " · " + dur(secs) : ""}</span></span></button></div>`;
  }).join("");
  // steps of the selected check
  const steps = sc.steps && sc.steps.length ? sc.steps : [["Get ready", "The parts this check needs are switched on and checked."], [sc.plain_title, sc.why || "The check runs."], ["The referee checks the rules", (sc.oracle || []).map(ruleWords).join(". ") || "No safety rule is involved."]];
  const stepState = st === "ok" ? "done" : ["next", "skip", "plan", "never", "queued"].includes(st) ? "next" : "plan";
  const SL = {done: ["Done", "#16A34A", "#fff", "#16A34A", "#DCFCE7", "#166534"], next: [st === "skip" ? "Did not run" : st === "never" ? "Not played yet" : "To come", "#fff", "#64748B", "#CBD2DE", "#EEF1F5", "#475569"],
              plan: [st === "run" ? "This check is running" : "In the plan", "#fff", st === "bad" ? "#B91C1C" : "#4F46E5", st === "bad" ? "#F3C4C4" : "#C7D2FE", st === "bad" ? "#FEF2F2" : "#EEF2FF", st === "bad" ? "#991B1B" : "#3730A3"]};
  const pick = S.step != null && S.step < steps.length ? S.step : 0;
  const [sw, sbg, sink, sline, spbg, spink] = SL[stepState];
  S.stepParts = stepParts(steps[pick]);   // the map shows the parts the picked step talks about
  const nodeSteps = S.node ? new Set(steps.map((x, k) => (stepParts(x).has(S.node) ? k : -1)).filter((k) => k >= 0)) : null;
  const stepList = steps.map(([title, should], k) => `<li><button type="button" class="step-row${pick === k ? " sel" : ""}${nodeSteps && nodeSteps.has(k) ? " touch" : ""}" data-step="${k}" aria-pressed="${pick === k}">
      <span class="plan-mark" style="width:28px;height:28px;border-radius:14px;background:${sbg};color:${sink};border:2px solid ${sline}">${stepState === "done" ? "✓" : k + 1}</span>
      <span style="flex:1;min-width:0;display:flex;flex-direction:column;gap:3px"><span style="display:flex;justify-content:space-between;gap:8px"><b style="font-size:14px">${esc(title)}</b>${k === 0 || stepState === "done" ? `<span class="spill" style="background:${spbg};color:${spink}">${stepState === "done" ? "Done" : esc(sw)}</span>` : ""}</span>
      <span style="font-size:12.5px;line-height:1.45;color:#475569">${esc(should)}</span>${stepParts([title, should]).size ? `<span class="step-parts">${[...stepParts([title, should])].map((n) => `<span>${esc(plainNode(n))}</span>`).join("")}</span>` : ""}</span></button></li>`).join("");
  const d = i.d, rules = (sc.oracle || []).map((ch) => {
    const b = d.breaks.some((e) => e.detail?.check === ch), checked = d.oracle.some((e) => e.event === "oracle_clean" && c && ms(e) > c.started);
    const k = b ? "bad" : checked || st === "ok" ? "ok" : "run";
    return `<span class="chip ${k}" style="font-size:12px;padding:4px 10px">${k === "ok" ? "✓ " : k === "bad" ? "✕ " : "● "}${esc(ruleWords(ch))}</span>`;
  }).join("");
  const scene = liveTest || (i.running && !i.current) ? "now" : "test";   // while the run goes and no check is known to be running (start-up, between groups), show live traffic, not a blank map
  const reason = resultOf(S.sel)?.reason || c?.reason;
  // details: the selected step, or the part clicked on the map
  const dtab = S.node ? "node" : "step";
  let details;
  if (dtab === "node") {
    const n = node(S.node) || {}, last = [...win].reverse().find((e) => nodeOf(e.component) === S.node) || i.d.lastNode[S.node];
    const lim = (S.meta.metrics || []).find((m) => m.limit), isLim = lim && limitNodeId() === S.node;
    details = `<div class="det-grid" style="grid-template-columns:1.3fr 1fr 1fr">
      <div class="soft stack" style="gap:6px"><div class="eyebrow">What this part does</div><p style="line-height:1.55">${esc(n.what || n.does || "")}</p><div class="dim" style="font-size:12.5px">Engineers call it <b style="color:#334155">${esc(n.label || S.node)}</b></div></div>
      <div class="soft stack" style="gap:6px"><div class="eyebrow">${liveTest ? "Right now" : "In this check"}</div><p style="line-height:1.55">${esc(last ? say(last)?.t || "Busy" : "Not used by this check.")}</p></div>
      <div style="display:flex;gap:10px">${[[fmt(d.byNode[S.node] || 0), "things it did in this run"], isLim ? [`${metricValues(lim).slice(-1)[0] ?? "—"} / ${S.meta.limits[lim.limit]?.value}`, "requests at once / most allowed"] : [fmt(win.filter((e) => nodeOf(e.component) === S.node).length), "in this check"]].map(([v, k]) => `<div class="fact"><div class="v">${esc(v)}</div><div class="k">${esc(k)}</div></div>`).join("")}</div></div>`;
  } else {
    const seen = [];
    if (st === "bad" && reason) seen.push(brief(reason, 240));
    else for (let k = win.length - 1; k >= 0 && seen.length < 5; k--) { const x = say(win[k]); if (x) seen.unshift(x.t); }   // newest five only
    const txn = win.find((e) => e.txn)?.txn, T = txn ? d.txns.get(txn) : null;
    const trail = T ? T.events.map((e) => say(e)).filter((x, k, a) => x && !(k && a[k - 1] && a[k - 1].t === x.t)).slice(0, 7) : [];
    const proof = win.slice(-6).map((e) => `${new Date(ms(e)).toISOString().slice(11, 19)} ${e.component} ${e.event}${e.state ? " → " + e.state : ""}`).join("\n");
    const seenLook = st === "bad" ? ["#FFFBFB", "#F3C4C4", "#B91C1C", "What went wrong"] : liveTest ? ["#EEF2FF", "#C7D2FE", "#4338CA", "What we see now"] : ["#F0FDF4", "#BBF7D0", "#15803D", "What we saw"];
    details = `<div class="det-grid" style="grid-template-columns:1fr 1fr 1.25fr">
      <div class="soft stack" style="gap:6px"><div class="eyebrow">This step</div><p style="line-height:1.55"><b>${esc(steps[pick][0])}</b></p><p class="dim" style="font-size:12.5px">${liveTest ? "Steps are the plan of this check: the tool that runs it reports when the whole check ends, so live progress is on the right and on the map." : "Step " + (pick + 1) + " of " + steps.length}</p></div>
      <div class="soft stack" style="gap:6px"><div class="eyebrow">What should happen</div><p style="line-height:1.55">${esc(steps[pick][1])}</p></div>
      <div class="stack" style="gap:6px;padding:14px 16px;border-radius:14px;background:${seenLook[0]};border:1px solid ${seenLook[1]}"><div class="eyebrow" style="color:${seenLook[2]}">${seenLook[3]}</div>${seen.length ? `<ul style="margin:0;padding-left:18px;line-height:1.6">${seen.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : `<p class="muted">${st === "next" ? "This check has not started yet." : liveTest ? "Waiting for the first signs from the system…" : "Nothing recorded for this check."}</p>`}</div></div>
    <div style="display:flex;gap:14px;flex-wrap:wrap;align-items:stretch">
      <div class="stack" style="flex:1 1 520px;gap:8px"><div class="eyebrow">${T ? `The payment under test · ${esc(short(txn))}` : "The payment under test"}</div>
        ${trail.length ? `<div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center">${trail.map((x, k) => `<span class="trail${k === trail.length - 1 && liveTest ? " now" : ""}"><b>${k + 1}</b> ${esc(brief(x.t, 60))}</span>${k < trail.length - 1 ? '<span class="dim">→</span>' : ""}`).join("")}</div>
        <a class="btn sm" style="align-self:flex-start" href="#/follow?run=${encodeURIComponent(S.run)}&txn=${encodeURIComponent(txn)}">Follow this payment</a>` : '<p class="muted">No payment was recorded for this check.</p>'}</div>
      <div class="proof"><div class="eyebrow" style="color:#94A3B8">Proof (for engineers)</div><pre class="mono">${esc(proof || "no events in this check's time window")}</pre><div class="mono" style="color:#64748B;font-size:11px">${esc(sc.id)} · ${esc(sc.group || "")} / ${esc(sc.case || "")}</div></div></div>`;
  }
  // console
  const conSrc = S.paused ? S.pausedEvents || S.events : S.events;
  const conLines = [];
  for (let k = conSrc.length - 1; k >= 0 && conLines.length < 80; k--) {
    const e = conSrc[k], x = say(e);
    if (!x && S.con !== "raw") continue;
    if (S.con === "bad" && !(x && (x.k === "bad" || x.k === "warn"))) continue;
    const tag = S.con === "raw" ? (e.component || e.kind || "") : e.kind === "step" || e.kind === "meta" ? "Test" : plainNode(nodeOf(e.component));
    const text = S.con === "raw" ? `${e.kind} ${e.event}${e.state ? " → " + e.state : ""}${e.txn ? " txn " + short(e.txn) : ""}${e.scenario ? " " + e.scenario : ""}` : x.t + (x.s && x.k === "bad" ? ": " + brief(x.s, 120) : "");
    const kk = x ? x.k : "info", INK = {ok: ["#86EFAC", "#E2E8F0"], bad: ["#FCA5A5", "#FECACA"], warn: ["#FCD34D", "#FDE68A"], run: ["#A5B4FC", "#E2E8F0"], info: ["#93C5FD", "#CBD5E1"]}[kk] || ["#93C5FD", "#CBD5E1"];
    conLines.push(`<div class="cl"><span class="ct">${new Date(ms(e)).toTimeString().slice(0, 8)}</span><span class="cg" style="color:${INK[0]}">${esc(brief(tag, 22))}</span><span style="color:${INK[1]}">${esc(text)}</span></div>`);
  }
  const top = L ? L.top + stepBanner(i) : `
  <section class="card statusbar" aria-labelledby="story">
    <div class="grow stack" style="gap:8px;min-width:0">
      ${S.doc?.manifest?.name ? `<div class="dim" style="font-size:12.5px;font-weight:600;letter-spacing:.02em">${esc(S.doc.manifest.name)}${S.doc.manifest.step ? " · step by step" : ""}</div>` : ""}
      <div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px">${pill}<h1 id="story" style="font-size:20px">${esc(h1)}</h1></div>
      <p class="muted" style="font-size:14px">${lead}${i.running && i.left ? ` <b>${plural(i.left, "check")}</b> still to go.` : ""}</p>
      ${i.total ? `<div class="bar thin"><span style="width:${pct(i.passed)};background:#16A34A"></span><span style="width:${pct(i.failed)};background:#DC2626"></span><span class="${i.running ? "pulse" : ""}" style="width:${pct(i.current ? 1 : 0)};background:#4F46E5"></span></div>` : ""}
    </div>
    <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">${i.running && S.meta.active === S.run ? (S.stopping === S.run ? '<button type="button" class="btn" disabled>Stopping… switching the system off</button>' : '<button type="button" class="btn" id="stop">Stop</button>') : ""}
      ${!i.running && !i.dry ? `<a class="btn" href="#/report?run=${encodeURIComponent(S.run)}">Report card</a>` : ""}${!i.running && S.doc?.manifest?.evidence?.checks ? `<a class="btn" target="_blank" rel="noopener" href="/api/runs/${encodeURIComponent(S.run)}/evidence">Evidence report</a>` : ""}<a class="btn" href="#/follow?run=${encodeURIComponent(S.run)}">Follow a payment</a>
      ${!i.running && !i.dry ? cleanButton() : ""}</div>
  </section>
  ${stepBanner(i)}`;
  return `${top}
  <div class="home-row">
    <section class="card col" aria-labelledby="plan-h">
      <div class="col-head"><div style="display:flex;justify-content:space-between;align-items:baseline"><h2 id="plan-h" style="font-size:16px">Plan</h2><span class="dim" style="font-size:12px">${plural(order.length, "check")}, in order</span></div>
        ${L ? L.planHead : counts.bad && !i.running ? `<button type="button" class="btn" style="min-height:32px;font-size:13px;color:#B91C1C;border-color:#F3C4C4" data-replay-failed="${esc(JSON.stringify(order.filter((id) => states[id] === "bad")))}">↻ Replay all ${counts.bad} failed</button>` : ""}
        <div class="plan-counts">${counts.ok ? `<span><b style="color:#15803D">${counts.ok}</b> passed</span>` : ""}${counts.bad ? `<span><b style="color:#B91C1C">${counts.bad}</b> did not work</span>` : ""}${counts.run ? `<span><b style="color:#4338CA">${counts.run}</b> running</span>` : ""}${counts.never ? `<span><b>${counts.never}</b> not played</span>` : ""}${counts.next ? `<span><b>${counts.next}</b> to come</span>` : ""}${counts.skip ? `<span><b>${counts.skip}</b> did not run</span>` : ""}${counts.plan ? `<span><b>${counts.plan}</b> in the plan</span>` : ""}</div></div>
      <div class="col-body" data-keep="plan" style="padding:6px">${plan || '<div class="empty">No checks in this run.</div>'}</div>
    </section>
    <section class="card col" aria-labelledby="step-h">
      <div class="col-head" style="gap:6px"><div style="display:flex;align-items:center;gap:8px"><span class="eyebrow" style="color:${CHECK_LOOK[st][4]}">${CHECK_LOOK[st][3]}</span><span class="dim" style="font-size:12px">· ${!L && !i.sel.has(S.sel) ? "Runs alongside your checks" : `Check ${order.indexOf(S.sel) + 1} of ${order.length}`}</span></div>
        ${L ? L.panel(S.sel, st) : ""}
        ${!L && !i.running && S.doc?.manifest?.evidence?.checks && ["ok", "bad"].includes(st) ? `<a class="dim" style="font-size:12.5px" target="_blank" rel="noopener" href="/api/runs/${encodeURIComponent(S.run)}/evidence/${encodeURIComponent(S.sel)}">Evidence for this check ↗</a>` : ""}
        ${!L && st === "bad" && !i.running ? `<div class="replay-box"><button type="button" class="btn pri" data-replay="${esc(S.sel)}">↻ Replay this check</button><span class="dim" style="font-size:12px">Runs only this check again, with the same seed${S.doc?.manifest?.preset?.name ? " and preset" : ""}. The system is switched on for it and off again after.</span></div>` : ""}
        <h2 id="step-h" style="font-size:18px;line-height:1.3">${esc(sc.plain_title || S.sel)}</h2>${sc.why ? `<p style="font-size:13.5px;line-height:1.5;color:#334155"><b>Why:</b> ${esc(sc.why)}</p>` : ""}</div>
      <ol class="col-body" data-keep="steps" style="list-style:none;margin:0;padding:12px 14px;display:flex;flex-direction:column;gap:8px">${stepList}</ol>
      <div class="col-foot"><span class="dim" style="font-size:12px;align-self:center">Safety rules:</span>${rules || '<span class="dim" style="font-size:12px">this check is not about money rules</span>'}</div>
    </section>
    <section class="card col" aria-labelledby="topo-h">
      <div class="col-head" style="flex-direction:row;align-items:center;gap:12px;border:none"><div style="flex:1"><h2 id="topo-h" style="font-size:16px">Live topology</h2><div class="dim" style="font-size:12.5px">${liveTest ? "The parts this check uses light up. Dots are payments moving now." : scene === "now" ? "What is moving in the system right now. Dots are payments." : "The parts this check used. Click a part to see what it does."}</div></div>
        <div class="seg" role="group" aria-label="Words on the map"><button type="button" data-words="simple" aria-pressed="${S.simple}">Simple</button><button type="button" data-words="tech" aria-pressed="${!S.simple}">Engineer</button></div></div>
      <div style="flex:1;min-height:0;padding:0 12px;display:flex;align-items:center">${topoSvg(scene)}</div>
      <div style="padding:8px 18px 14px">${topoLegend(scene)}</div>
    </section>
  </div>
  <section class="card stack" aria-labelledby="det-h" style="gap:14px;padding:18px 22px">
    <div style="display:flex;align-items:center;gap:14px;flex-wrap:wrap"><div style="flex:1"><div class="eyebrow">Details</div><h2 id="det-h" style="font-size:18px;margin-top:2px">${dtab === "node" ? esc((node(S.node) || {}).plain || S.node) + " · " + esc((node(S.node) || {}).label || "") : "Step " + (pick + 1) + " · " + esc(steps[pick][0])}</h2></div>
      <div class="seg" role="group" aria-label="Details of"><button type="button" data-dtab="step" aria-pressed="${dtab === "step"}">This step</button><button type="button" data-dtab="node" aria-pressed="${dtab === "node"}">Part of the system</button></div></div>
    ${details}
  </section>
  <section class="console" aria-labelledby="con-h">
    <div class="con-head"><h2 id="con-h">Console</h2><span class="con-live">${S.live && !S.paused ? '<span class="dot pulse" style="color:#22C55E;width:6px;height:6px"></span> live' : S.paused ? "paused" : "replay"} · ${fmt(S.events.length)} events</span>
      <div style="margin-left:auto;display:flex;gap:6px">${[["plain", "Plain words"], ["raw", "Raw events"], ["bad", "Problems only"]].map(([k, n]) => `<button type="button" class="ctab${S.con === k ? " on" : ""}" data-con="${k}">${n}</button>`).join("")}${S.live ? `<button type="button" class="ctab${S.paused ? " on" : ""}" data-con="pause">${S.paused ? "Resume" : "Pause"}</button>` : ""}</div></div>
    <div class="con-body mono" data-keep="con" role="log" aria-live="off">${conLines.join("") || '<div class="cl" style="color:#64748B">Nothing to show.</div>'}</div>
  </section>`;
}
function kpi(k, v, small, note, cls) { return `<div class="card kpi"><div class="k">${esc(k)}</div><div class="v">${esc(v)}${small ? `<small>${esc(small)}</small>` : ""}</div><div class="n ${cls}">${esc(note)}</div></div>`; }
function noRun() {
  return `<section class="card hero"><div class="grow stack" style="gap:12px"><span class="pill dim">No test yet</span><h1>Nothing has been tested yet.</h1>
    <p class="lead">Start a test and watch it here as it happens: which check is running, what each part of the system is doing, and whether every safety rule holds.</p></div>
    <div class="side"><a class="btn pri" href="#/start">Start a test</a></div></section>`;
}
function diary(n) {
  const items = [];
  for (let k = S.events.length - 1; k >= 0 && items.length < n; k--) {
    const e = S.events[k], s = say(e);
    if (!s || (items.length && items[items.length - 1].s.t === s.t) || (s.k === "info" && items.length && items[items.length - 1].e.txn === e.txn && items[items.length - 1].s.k === "info")) continue;
    items.push({e, s});
  }
  if (!items.length) return '<div class="empty">Nothing has happened yet.</div>';
  const icon = (k) => k === "ok" ? `<span class="ic" style="background:#DCFCE7">${CHECK}</span>` : k === "bad" ? `<span class="ic" style="background:#FEE2E2">${CROSS}</span>`
    : k === "warn" ? '<span class="ic" style="background:#FEF3C7"><span class="dot" style="color:#B45309"></span></span>' : k === "run" ? '<span class="ic" style="background:#EEF2FF"><span class="dot pulse" style="color:#4F46E5;width:10px;height:10px;border-radius:5px"></span></span>'
    : '<span class="ic" style="background:#F1F5F9"><span class="dot" style="color:#94A3B8"></span></span>';
  const end = derive().t1 || Date.now();
  return `<ol class="diary">${items.map(({e, s}) => `<li>${icon(s.k)}<div style="flex:1;min-width:0"><div class="t">${esc(s.t)}</div>${s.s ? `<div class="s">${esc(s.s)}</div>` : ""}</div><span class="w">${S.live ? ago(ms(e) + (Date.now() - end)) : dur((ms(e) - (derive().t0 || ms(e))) / 1000)}</span></li>`).join("")}</ol>`;
}
function comingUp() {
  const d = derive(), started = new Set(d.order);
  const next = runInfo().selected.filter((id) => !started.has(id)).slice(0, 3).map(scen).filter(Boolean);
  if (!next.length) return '<p class="muted">This is the last check.</p>';
  return `<div class="stack">${next.map((s, k) => `<div style="display:flex;gap:12px;align-items:flex-start"><span class="num grey">${k + 1}</span><div style="font-size:15px;line-height:1.45">${esc(s.plain_title)}</div></div>`).join("")}</div>`;
}
function runFacts(i) {
  const start = Date.parse(i.m.started || ""), end = Date.parse(i.m.finished || "");
  return `<div class="stack" style="gap:8px;font-size:15px"><div>Started <b>${esc((i.m.started || "").replace("T", " ").slice(0, 16))}</b></div>${end ? `<div>Took <b>${dur((end - start) / 1000)}</b></div>` : ""}
    <div>${plural(i.selected.length, "check")} chosen${i.m.preset ? `, busy level <b>${esc(dayTitle(i.m.preset.name))}</b>` : ""}</div><div>${plural(derive().txns.size, "payment")} followed</div></div>`;
}
const dayTitle = (p) => ((S.meta.days || []).find((d) => d.preset === p) || {}).title || p;

/* ------------------------------------------------------------------ the current test */
function currentTest(c, sc, running) {
  if (!c || !sc) return "";
  const d = derive();
  const failed = c.result === "failed", done = !!c.result || !running;
  const steps = sc.steps.length ? sc.steps : [["Get ready", "The parts this test needs are switched on and checked."], [sc.plain_title, sc.why || "The test runs."], ["The referee checks the rules", (sc.oracle || []).map(ruleWords).join(". ") || "No safety rule is involved."]];
  const pick = S.step != null && S.step < steps.length ? S.step : (running ? 0 : failed ? 0 : steps.length - 1);
  const t0 = c.started || d.t0, t1 = c.ended || d.t1;
  const seen = S.events.filter((e) => ms(e) >= t0 && ms(e) <= (t1 || Infinity) && e.kind !== "meta" && e.kind !== "step").map(say).filter(Boolean).slice(-6);
  const rules = (sc.oracle || []).map((ch) => {
    const b = d.breaks.some((e) => e.detail?.check === ch), checked = d.oracle.some((e) => e.event === "oracle_clean" && ms(e) > t0);
    return {text: ruleWords(ch), cls: b ? "bad" : checked || (!running && done) ? "ok" : "run", note: b ? "broken" : checked || (!running && done) ? "kept" : "being checked"};
  });
  const el = running && S.live ? Math.max(0, (Date.now() - t0) / 1000) : ((t1 || t0) - t0) / 1000;
  const limit = sc.timeout_s || 300;
  const stateWord = (k) => (done && !failed ? "Done" : failed ? "See below" : "In the plan");
  return `<section id="current" class="card stack" aria-labelledby="ct-title" style="gap:20px">
    <div style="display:flex;flex-wrap:wrap;align-items:flex-start;gap:14px 24px">
      <div class="stack" style="flex:1 1 520px;gap:8px"><div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px"><span class="eyebrow" style="color:#4338CA">${running ? "The test running right now" : "The last test in this run"}</span>
        <span class="pill ${running ? "run" : failed ? "bad" : "ok"}" style="padding:3px 10px;font-size:12px">${running ? '<span class="dot pulse"></span>' : ""}${!runInfo().sel.has(c.id) ? "Runs alongside your checks" : `Test ${running ? Math.min(runInfo().total, runInfo().passed + runInfo().failed + 1) : [...new Set(d.order.filter((x) => runInfo().sel.has(x)))].indexOf(c.id) + 1} of ${runInfo().total}`}${running ? "" : failed ? " · did not work" : " · worked"}</span></div>
        <h2 id="ct-title" style="font-size:26px;line-height:1.25;letter-spacing:-.015em">${esc(sc.plain_title)}</h2>
        ${sc.why ? `<p class="lead" style="font-size:16px"><b>Why we test this:</b> ${esc(sc.why)}</p>` : ""}</div>
      <div class="soft stack" style="flex:0 1 280px;gap:8px;padding:14px 16px"><div style="display:flex;justify-content:space-between;font-size:14px"><span class="muted">${running ? "Running for" : "Took"}</span><b>${dur(Math.max(0, el))}</b></div>
        <div class="bar thin"><span style="width:${Math.min(100, 100 * el / limit).toFixed(1)}%;background:${failed ? "#DC2626" : "#4F46E5"}"></span></div>
        <div class="dim" style="font-size:13px">Gives up after ${dur(limit)}</div></div></div>
    <ol class="steps" aria-label="Steps of this test">${steps.map(([title], k) => `<li><button type="button" class="step" data-step="${k}" aria-pressed="${pick === k}">
      <div style="width:100%;display:flex;align-items:center;justify-content:space-between;gap:8px"><span class="mk ${done && !failed ? "done" : failed ? "" : running && k === 0 ? "run" : ""}">${done && !failed ? "✓" : k + 1}</span><span class="dim" style="font-size:12px;font-weight:600">${stateWord(k)}</span></div>
      <span style="font-size:15px;font-weight:600;line-height:1.35">${esc(title)}</span></button></li>`).join("")}</ol>
    <div class="soft grid3" style="padding:20px">
      <div class="stack" style="gap:12px"><div style="display:flex;align-items:center;gap:10px"><span class="num">${pick + 1}</span><h3>${esc(steps[pick][0])}</h3></div>
        <div class="stack" style="gap:4px"><div class="eyebrow">What should happen</div><p style="line-height:1.55">${esc(steps[pick][1])}</p></div>
        ${running ? '<p class="dim" style="font-size:13px">The steps show the plan of this test. The tool that runs it reports when the whole test is done, so live progress comes from what the system does, on the right.</p>' : ""}</div>
      <div class="stack" style="gap:8px;padding:14px 16px;border-radius:14px;background:${failed ? "#FFFBFB" : running ? "#EEF2FF" : "#F0FDF4"};border:1px solid ${failed ? "#F3C4C4" : running ? "#C7D2FE" : "#BBF7D0"}">
        <div class="eyebrow" style="color:${failed ? "#B91C1C" : running ? "#4338CA" : "#15803D"}">${failed ? "What went wrong" : "What we saw"}</div>
        ${failed ? `<p style="line-height:1.55">${esc(c.reason || "It did not work. The report card has the details.")}</p>` : seen.length ? `<ul style="margin:0;padding-left:18px;line-height:1.6">${seen.map((s) => `<li>${esc(s.t)}</li>`).join("")}</ul>` : `<p class="muted">${running ? "Waiting for the first signs from the system…" : "Nothing recorded for this test."}</p>`}</div></div>
    <div style="display:flex;flex-wrap:wrap;gap:16px;align-items:flex-end">
      <div class="stack" style="flex:2 1 420px;gap:10px"><h3 style="font-size:16px">Safety rules this test checks</h3><div style="display:flex;flex-wrap:wrap;gap:8px">${rules.length ? rules.map((r) => `<span class="chip ${r.cls}" title="${esc(r.note)}">${r.cls === "ok" ? CHECK : r.cls === "bad" ? CROSS : '<span class="dot pulse"></span>'}${esc(r.text)}</span>`).join("") : '<span class="muted">This test is not about money rules.</span>'}</div></div>
      <details style="flex:1 1 280px;font-size:14px"><summary>Engineer details</summary><div class="mono" style="margin-top:8px;font-size:12px;line-height:1.6">${esc(sc.id)} · ${esc(sc.title)}<br>group ${esc(sc.group || "")} · case ${esc(sc.case || "")} · stack ${esc(sc.stack || "")}<br>checks ${esc((sc.oracle || []).join(" "))}</div></details></div>
  </section>`;
}
function rulesOfRun() {
  const d = derive(), ids = runInfo().selected, set = new Set();
  ids.forEach((id) => (scen(id)?.oracle || []).forEach((c) => set.add(c)));
  const brokenChecks = new Set([...d.breaks.map((e) => e.detail?.check), ...Object.keys(S.doc?.oracle?.breaks_by_check || {})]);
  return [...set].sort((a, b) => Number(a.slice(1)) - Number(b.slice(1))).map((c) => ({check: c, text: ruleWords(c), broken: brokenChecks.has(c)}));
}

/* ------------------------------------------------------------------ stopped */
function viewStopped(i) {
  const {reason, hint} = stopHint();
  const title = hint ? hint.title : "The test couldn’t start";
  return `
  <section class="card hero bad" aria-labelledby="story">
    <div class="grow stack" style="flex:1 1 560px;gap:14px"><span class="pill bad">Stopped before testing began</span>
      <h1 id="story">${esc(title)}, so 0 of ${fmt(i.total)} checks ran.</h1>
      <p class="lead">${esc(hint ? hint.plain : "Something the test needs did not start, so the test stopped safely. The payment code was never tested, so this does not mean it is broken.")}</p></div>
    <div class="side">${hint?.action === "cleanup" && S.clean.state !== "done" ? `<button type="button" class="btn pri" id="clean" ${S.clean.state === "running" ? "disabled" : ""}>${S.clean.state === "running" ? "Cleaning up…" : "Clean up"}</button><button type="button" class="btn" id="again" ${S.clean.state === "running" ? "disabled" : ""}>Start again</button>` : `<button type="button" class="btn pri" id="again">Start again</button>`}<a class="btn" href="#engineers">Show engineer details</a>${S.doc?.manifest?.evidence?.checks ? `<a class="btn" target="_blank" rel="noopener" href="/api/runs/${encodeURIComponent(S.run)}/evidence">Evidence report</a>` : ""}
      <p class="dim" style="font-size:13px;line-height:1.5">Is real money at risk? <b style="color:#0F172A">No.</b> Nothing was sent anywhere. This is a test lab with pretend money.</p></div>
  </section>
  ${hint?.action === "cleanup" ? cleanPanel() : ""}
  <section class="grid3" aria-label="Explanation">
    ${hint?.why ? `<div class="card stack"><h3>Why this usually happens</h3><ul style="margin:0;padding-left:20px;line-height:1.6;color:#334155">${hint.why.map((w) => `<li>${esc(w)}</li>`).join("")}</ul></div>` : ""}
    <div class="card stack"><h3>What to try</h3><ol style="margin:0;padding-left:20px;line-height:1.6;color:#334155">${(hint?.try || ["Start the test again", "Still stopped? Send the engineer details to the team"]).map((w) => `<li>${esc(w)}</li>`).join("")}</ol></div>
    <div class="card stack"><h3>What happened, exactly</h3><p class="muted" style="line-height:1.55">${esc(reason || "No reason was recorded.")}</p></div>
  </section>
  ${hint?.node ? journeyMap("stopped") : ""}
  <section id="engineers" class="card stack" aria-labelledby="eng"><div style="display:flex;flex-wrap:wrap;align-items:center;gap:12px"><h2 id="eng">Engineer details</h2><span class="dim">Only needed if trying again does not help</span></div>
    <pre class="code">${esc((S.diag || reason || "No diagnostics were saved for this run.").slice(0, 6000))}</pre>
    <div style="display:flex;flex-wrap:wrap;gap:8px">${(S.doc.logs || []).map((f) => `<a class="btn sm" target="_blank" rel="noopener" href="/api/runs/${encodeURIComponent(S.run)}/log/${encodeURIComponent(f)}">${esc(f)}</a>`).join("")}</div></section>`;
}

function cleanPanel() {
  const c = S.clean, log = (S.doc?.logs || []).filter((f) => f.startsWith("cleanup-"));
  if (c.ask) return `<section class="card stack" role="alertdialog" aria-labelledby="cl-h" style="border-color:#C7D2FE;background:#F5F7FF"><h2 id="cl-h">Clean up the leftover test system?</h2>
    <p class="lead" style="font-size:16px">This switches off every part of the test system that is still running from before and deletes its pretend data. Nothing outside the test lab is touched.</p>
    <div style="display:flex;flex-wrap:wrap;gap:10px"><button type="button" class="btn pri" id="clean-yes">Yes, clean up</button><button type="button" class="btn" id="clean-no">Cancel</button></div></section>`;
  if (c.state === "running") return `<section class="card" style="display:flex;align-items:center;gap:14px"><span class="dot pulse" style="color:#4F46E5;width:12px;height:12px;border-radius:6px"></span><div><h3>Cleaning up…</h3><p class="muted">Switching the leftover test system off. This usually takes under a minute.</p></div></section>`;
  if (c.state === "done") return `<section class="card" style="display:flex;flex-wrap:wrap;align-items:center;gap:14px;border-color:#BBF7D0;background:#F0FDF4"><span style="width:32px;height:32px;border-radius:16px;background:#DCFCE7;display:flex;align-items:center;justify-content:center">${CHECK}</span><div style="flex:1 1 320px"><h3>All clean</h3><p class="muted">Nothing is left running. You can start the test again.</p></div><button type="button" class="btn pri" id="again">Start again</button></section>`;
  if (c.state === "failed" || c.err) return `<section class="card stack" style="border-color:#F3C4C4;background:#FFFBFB"><h3>The clean-up did not finish</h3><p class="muted">${esc(c.err || "Something was still in the way.")} The log below says what happened; you can try Clean up again.</p>
    <div style="display:flex;flex-wrap:wrap;gap:8px">${log.map((f) => `<a class="btn sm" target="_blank" rel="noopener" href="/api/runs/${encodeURIComponent(S.run)}/log/${encodeURIComponent(f)}">${esc(f)}</a>`).join("")}</div></section>`;
  return "";
}
function pollClean(id) {
  clearTimeout(pollClean.t);
  pollClean.t = setTimeout(async () => {
    if (S.run !== id) return;
    const c = await api(`/api/runs/${encodeURIComponent(id)}/cleanup`).catch(() => ({state: "failed"}));
    S.clean.state = c.state; S.clean.auto = !!c.auto;
    if (c.state === "running") pollClean(id);
    else { S.doc = await api(`/api/runs/${encodeURIComponent(id)}`).catch(() => S.doc); toast(c.state === "done" ? "All clean" : "The clean-up did not finish"); render(); }
  }, 2000);
}
async function startClean() {
  S.clean.ask = false; S.clean.err = null;
  try { const c = await api(`/api/runs/${encodeURIComponent(S.run)}/cleanup`, {}); S.clean.state = c.state; S.clean.auto = false; pollClean(S.run); }
  catch (e) { S.clean.err = e.message; S.clean.state = "failed"; }
  render();
}
function againBody() {
  const m = S.doc?.manifest || {}, f = m.filters || {};
  const split = (v) => (v ? String(v).split(",").map((x) => x.trim()).filter(Boolean) : undefined);
  const body = {profile: m.profile || undefined, suites: split(f.suite), scenarios: split(f.scenario), preset: m.preset?.name || undefined};
  return body.profile || body.suites || body.scenarios || body.preset ? body : null;
}
function replayBody(id) {
  const m = S.doc?.manifest || {};
  const body = {scenarios: [id], seed: m.seed ?? undefined, preset: m.preset?.name || undefined};
  return body;
}
async function startReplayMany(ids) {
  location.hash = "#/now"; return labPost("play", {scenarios: ids});
  try { const r = await api("/api/runs", {...replayBody(ids[0]), scenarios: ids, step: false}); toast(`Replaying ${plural(ids.length, "failed check")}…`); setTimeout(async () => { await loadRuns(); location.hash = `#/now?run=${encodeURIComponent(r.run)}`; }, 700); }
  catch (e) { toast(`It could not start: ${e.message}`); }
}
async function stepRun(what) {
  S.stepSent = {run: S.run, what, at: S.events.length};
  render(true);
  try { await api(`/api/runs/${encodeURIComponent(S.run)}/${what}`, {}); toast(what === "next" ? "Running the next batch…" : "Auto-play is on: the rest runs straight through"); }
  catch (e) { S.stepSent = null; toast(e.message); render(true); }
}
// Step mode: the runner says "waiting_next" (with the checks that come next) and waits; next_go / auto_play / group_started end the wait.
function cleanButton() {
  const c = S.clean.state;
  if (c === "running") return `<button type="button" class="btn" disabled>${S.clean.auto ? "Cleaning up by itself…" : "Cleaning up…"}</button>`;
  if (c === "done") return `<span class="dim" style="font-size:12.5px">✓ Cleaned up${S.clean.auto ? " by itself" : ""}</span> <button type="button" class="btn" id="clean-now" title="Switch the system off and remove what this run started">Clean up again</button>`;
  return `<button type="button" class="btn" id="clean-now" title="Switch the system off and remove what this run started">Clean up</button>${c === "failed" ? ' <span class="err" style="font-size:12.5px">The last clean-up did not finish</span>' : ""}`;
}
function stepBanner(i) {
  if (!i.running || !S.doc?.manifest?.step) return "";
  const {wait, auto} = stepWait();
  if (auto || !wait) return "";
  const ids = wait.detail?.scenarios || [], sent = S.stepSent && S.stepSent.run === S.run && S.stepSent.at >= S.events.indexOf(wait);
  const names = ids.slice(0, 4).map((id) => esc(scen(id)?.plain_title || id)).join(", ") + (ids.length > 4 ? ` and ${ids.length - 4} more` : "");
  return `<section class="card" style="display:flex;flex-wrap:wrap;align-items:center;gap:14px;padding:16px 20px;border-color:#C7D2FE;background:#EEF2FF">
    <div class="grow stack" style="gap:4px;min-width:260px"><div class="eyebrow" style="color:#4338CA">Waiting for you</div>
      <div style="font-size:15px"><b>Next: ${ids.length ? plural(ids.length, "check") : "getting the system ready"}</b>${names ? ` — ${names}` : ""}</div>
      <div class="dim" style="font-size:12.5px">The system stays on while it waits. After 30 minutes without an answer the test stops and switches it off.</div></div>
    <button type="button" class="btn pri" id="step-next" ${sent ? "disabled" : ""}>${sent && S.stepSent.what === "next" ? "Starting…" : "▶ Run next"}</button>
    <button type="button" class="btn" id="step-auto" ${sent ? "disabled" : ""}>⏩ Auto-play the rest</button></section>`;
}
function stepWait() {
  let wait = null, auto = false;
  for (let k = S.events.length - 1; k >= 0; k--) {
    const e = S.events[k];
    if (e.kind !== "meta") continue;
    if (e.event === "auto_play") { auto = true; break; }
    if (e.event === "next_go" || e.event === "group_started" || e.event === "run_finished") break;
    if (e.event === "waiting_next") { wait = e; break; }
  }
  return {wait, auto};
}
function labClick(what) {
  const L = S.lab; if (!L) return;
  if (what === "all") { S.selPinned = false; labPost("all", {scenarios: labChecks(labKind())}); }
  else if (what === "replay-failed") { const ids = labChecks(labKind()).filter((id) => labState(id) === "bad"); if (ids.length) { S.selPinned = false; labPost("play", {scenarios: ids}); } }
  else labPost(what, {});
}
async function labPost(what, body = {}) {
  try { await api(`/api/lab/${what}`, body); await pollLab(); }
  catch (e) { toast(e.message); }
}
async function startReplay(id) {
  S.sel = id; S.selPinned = false; location.hash = "#/now"; return labPost("play", {scenarios: [id]});
  try { const r = await api("/api/runs", replayBody(id)); toast(`Replaying “${scen(id)?.plain_title || id}”…`); setTimeout(async () => { await loadRuns(); location.hash = `#/now?run=${encodeURIComponent(r.run)}`; }, 700); }
  catch (e) { toast(`It could not start: ${e.message}`); }
}
async function startAgain() {
  const body = againBody();
  if (!body) { location.hash = "#/start"; return; }
  try { const r = await api("/api/runs", body); toast("The test is starting again…"); setTimeout(async () => { await loadRuns(); location.hash = `#/now?run=${encodeURIComponent(r.run)}`; }, 700); }
  catch (e) { toast(`It could not start: ${e.message}`); }
}

/* ------------------------------------------------------------------ screen: start a test */
function viewStart() {
  const st = S.start, kinds = S.meta.kinds || [], days = S.meta.days || [];
  if (!st.kind && kinds.length) st.kind = kinds[Math.min(1, kinds.length - 1)].id;
  if (st.day === null && days.length) st.day = "";
  const kind = kinds.find((k) => k.id === st.kind), day = days.find((d) => d.preset === st.day);
  const pinned = (S.meta.profile_runners || {})[kind?.profile] || (S.meta.preset_runners || {})[st.day];
  const blocked = pinned && pinned !== S.meta.runner;
  const count = selectionCount(kind);
  const P = S.meta.parameters || {}, r = st.resolved;
  const summary = `${kind ? kind.title : "Your choice"}${day ? ` · ${day.title}: ${day.text}` : ""}.`;
  return `
  <section class="stack" style="gap:8px"><h1>Start a test</h1><p class="lead">Answer two questions. We set everything else up for you.</p></section>
  <section class="card stack" aria-labelledby="q1" style="gap:16px"><div style="display:flex;align-items:center;gap:12px"><span class="num">1</span><h2 id="q1">What do you want to check?</h2></div>
    <div class="choices" role="radiogroup" aria-labelledby="q1" style="grid-template-columns:repeat(auto-fit,minmax(210px,1fr))">${kinds.map((k) => {
      const n = selectionCount(k); return `<button type="button" class="choice" role="radio" aria-checked="${k.id === st.kind}" data-kind="${esc(k.id)}"><span style="font-size:16px;font-weight:700">${esc(k.title)}</span><span class="muted" style="font-size:14px;line-height:1.5">${esc(k.text || "")}</span><span class="dim" style="margin-top:auto;font-size:13px">${plural(n, "check")}</span></button>`; }).join("")}</div></section>
  <section class="card stack" aria-labelledby="q2" style="gap:16px"><div style="display:flex;flex-wrap:wrap;align-items:center;gap:12px"><span class="num">2</span><h2 id="q2">How busy should the day be?</h2><span class="dim">Only some checks use this. The bars show payments arriving each second.</span></div>
    <div class="choices" role="radiogroup" aria-labelledby="q2" style="grid-template-columns:repeat(auto-fit,minmax(170px,1fr))">
      <button type="button" class="choice" role="radio" aria-checked="${!st.day}" data-day=""><div class="bars" aria-hidden="true">${[4, 4, 4, 4, 4, 4, 4, 4, 4, 4].map((v) => `<span style="height:${v * 2.4}px;background:${!st.day ? "#4F46E5" : "#C7D2FE"}"></span>`).join("")}</div><span style="font-size:16px;font-weight:700">Just the checks</span><span class="muted" style="font-size:14px">Each check sends its own few payments</span></button>
      ${days.map((d) => `<button type="button" class="choice" role="radio" aria-checked="${d.preset === st.day}" data-day="${esc(d.preset)}"><div class="bars" aria-hidden="true">${(d.shape || []).map((v) => `<span style="height:${Math.max(6, v * 2.4)}px;background:${d.preset === st.day ? "#4F46E5" : v > 12 ? "#F59E0B" : "#A5B4FC"}"></span>`).join("")}</div><span style="font-size:16px;font-weight:700">${esc(d.title)}</span><span class="muted" style="font-size:14px;line-height:1.45">${esc(d.text || "")}</span></button>`).join("")}</div>
    ${st.day ? `<details class="soft"><summary>Fine-tune the numbers (for engineers)</summary>${st.err ? `<p class="err" role="alert" style="margin-top:10px">${esc(st.err)}</p>` : ""}
      <div class="form" style="margin-top:14px">${Object.entries(P).map(([k, spec]) => `<label>${esc(spec.help || k)} <span class="dim mono" style="font-size:11px">${esc(k)}${spec.unit ? " · " + esc(spec.unit) : ""}</span>
        ${spec.options ? `<select class="in" data-param="${esc(k)}">${spec.options.map((o) => `<option ${String(o) === String(st.sets[k] ?? r?.values?.[k] ?? spec.default) ? "selected" : ""}>${esc(o)}</option>`).join("")}</select>`
          : `<input type="${spec.type === "str" ? "text" : "number"}" data-param="${esc(k)}" value="${esc(st.sets[k] ?? r?.values?.[k] ?? spec.default)}" ${spec.min != null ? `min="${spec.min}"` : ""} ${spec.max != null ? `max="${spec.max}"` : ""} step="${spec.type === "float" ? "any" : 1}">`}</label>`).join("")}</div>
      <div class="dim" style="margin-top:12px;font-size:13px">Safety limits cannot be changed: ${Object.entries(S.meta.limits || {}).map(([k, l]) => `${esc(k)} = ${esc(l.value)}`).join(" · ")}</div></details>` : ""}
  </section>
  <section class="summary" aria-label="Your test"><div class="stack" style="flex:1 1 560px;gap:6px"><div class="eyebrow" style="color:#C7D2FE">Your test</div><div style="font-size:22px;line-height:1.4;font-weight:600">${esc(summary)}</div>
      <div style="font-size:15px;color:#C7D2FE">${plural(count, "check")} · you can watch it live and follow any payment${blocked ? ` · <b style="color:#FDE68A">runs only on the ${esc(pinned)} computer</b>` : ""}</div></div>
    <div class="stack" style="flex:0 1 260px;gap:10px"><button type="button" class="btn" id="go" style="background:#fff;color:#1E1B4B;border-color:#fff;min-height:52px;font-size:16px" ${blocked || !count ? "disabled" : ""}>${st.practice ? "Show the plan" : "Start the test"}</button>
      <label style="display:flex;align-items:center;gap:8px;font-size:14px;color:#C7D2FE"><input type="checkbox" id="practice" ${st.practice ? "checked" : ""} style="width:18px;height:18px">Practice run: only show the plan</label></div></section>
  <section class="card stack" aria-labelledby="q3" style="gap:14px"><div style="display:flex;flex-wrap:wrap;align-items:center;gap:12px"><span class="num">3</span><h2 id="q3">How should it run?</h2></div>
    <div class="choices" role="radiogroup" aria-labelledby="q3" style="grid-template-columns:repeat(auto-fit,minmax(240px,1fr))">
      <button type="button" class="choice" role="radio" aria-checked="${st.step}" data-mode="step"><span style="font-size:16px;font-weight:700">Step by step</span><span class="muted" style="font-size:14px;line-height:1.5">It waits before each batch of checks until you press <b>Run next</b>. Some checks run together in one script, so a batch can hold a few.</span></button>
      <button type="button" class="choice" role="radio" aria-checked="${!st.step}" data-mode="auto"><span style="font-size:16px;font-weight:700">Auto-play</span><span class="muted" style="font-size:14px;line-height:1.5">Runs every check straight through. You can switch a step-by-step run to auto-play at any time.</span></button>
    </div>
    <label class="stack" style="gap:6px;font-size:14px;font-weight:600">Name this test <span class="dim" style="font-weight:400">(optional; otherwise it gets a name like “Full check · Swift Otter”)</span>
      <input type="text" id="runname" maxlength="80" value="${esc(st.name)}" placeholder="e.g. Before the Tuesday release" style="max-width:460px"></label>
  </section>`;
}
function selectionCount(k) {
  if (!k) return 0;
  if (k.scenarios) return labChecks(k).length;
  return (S.cat?.scenarios || []).filter((s) => s.implemented && (!k.suites || k.suites.includes(s.suite)) && (!k.profile || s.profiles.includes(k.profile))).length;
}
let resolveT = null;
function resolveDay() {
  clearTimeout(resolveT);
  resolveT = setTimeout(async () => {
    if (!S.start.day) return;
    const q = new URLSearchParams({preset: S.start.day});
    for (const [k, v] of Object.entries(S.start.sets)) q.append("set", `${k}=${v}`);
    const r = await fetch(`/api/resolve?${q}`).then((x) => x.json()).catch(() => ({error: "not reachable"}));
    if (r.error) S.start.err = r.error; else { S.start.err = null; S.start.resolved = r; }
    render();
  }, 250);
}
async function startRun() {
  const k = (S.meta.kinds || []).find((x) => x.id === S.start.kind);
  const body = {profile: k?.profile, suites: k?.suites, scenarios: k?.scenarios, preset: S.start.day || undefined, sets: S.start.day ? S.start.sets : {}, dry_run: S.start.practice,
                step: !S.start.practice && S.start.step, name: S.start.name.trim() || undefined};
  if (!S.start.practice) {   // a real test runs in the lab: it warms up first, then plays every chosen check
    S.labKind = S.start.kind; S.sel = null; S.selPinned = false;
    const ids = labChecks(k);
    try { await api("/api/lab/all", {scenarios: ids, preset: body.preset, sets: body.sets, step: body.step, name: body.name}); toast("Warming up, then the test starts…"); location.hash = "#/now"; pollLab(); }
    catch (e) { toast(`It could not start: ${e.message}`); }
    return;
  }
  try { const r = await api("/api/runs", body); toast("Making the plan…"); setTimeout(async () => { await loadRuns(); location.hash = `#/run?run=${encodeURIComponent(r.run)}`; }, 700); }
  catch (e) { toast(`It could not start: ${e.message}`); }
}

/* ------------------------------------------------------------------ screen: follow a payment */
function viewFollow() {
  if (!S.run || !S.doc) return noRun();
  const d = derive(), all = [...d.txns.values()];
  if (!all.length) return `<section class="stack" style="gap:8px"><h1>Follow one payment</h1><p class="lead">No payments were recorded in this run${S.live ? " yet" : ""}.</p></section>`;
  const q = S.follow.q.toLowerCase();
  const list = all.filter((t) => !q || `${t.txn} ${t.state || ""} ${scen(t.scenario)?.plain_title || ""}`.toLowerCase().includes(q));
  if (!S.follow.txn || !d.txns.has(S.follow.txn)) S.follow.txn = (all.find((t) => t.state === "COMPLETED") || all[0]).txn;
  const T = d.txns.get(S.follow.txn), sc = scen(T.scenario);
  const e0 = ms(T.events[0]), took = (ms(T.events[T.events.length - 1]) - e0) / 1000;
  const fin = T.state, good = /COMPLETED|SETTLED/.test(fin || ""), bad = /FAILED|REJECTED/.test(fin || "");
  const steps = T.events.map((e) => ({e, s: say(e)})).filter((x, k, a) => x.s && !(k && a[k - 1].s && a[k - 1].s.t === x.s.t));
  const bankNode = limitNodeId(), bankCalls = T.events.filter((e) => e.kind === "call" && (!bankNode || nodeOf(e.component) === bankNode)).length;
  const rules = (sc?.oracle || []).map((c) => ({text: ruleWords(c), broken: d.breaks.some((b) => b.detail?.check === c)}));
  return `
  <section style="display:flex;flex-wrap:wrap;align-items:flex-end;gap:16px 24px"><div class="stack" style="flex:1 1 520px;gap:8px"><h1>Follow one payment</h1><p class="lead">Pick any payment from this test and see every step it took, in order, with proof from each part of the system.</p></div>
    <label style="flex:0 1 380px;display:flex;flex-direction:column;gap:6px;font-size:13px;color:var(--muted)">Find a payment<input type="search" id="fq" value="${esc(S.follow.q)}" placeholder="payment number, state or test"></label></section>
  <section class="card" style="display:flex;flex-wrap:wrap;gap:24px;align-items:center">
    <span style="flex:none;width:56px;height:56px;border-radius:16px;display:flex;align-items:center;justify-content:center;background:${good ? "#DCFCE7" : bad ? "#FEE2E2" : "#EEF2FF"}">${good ? CHECK.replace('width="16" height="16"', 'width="28" height="28"') : bad ? CROSS.replace('width="14" height="14"', 'width="24" height="24"') : '<span class="dot pulse" style="color:#4F46E5;width:14px;height:14px;border-radius:7px"></span>'}</span>
    <div class="stack" style="flex:1 1 420px;gap:4px"><h2>Payment ${esc(short(T.txn))} ${fin ? `is ${esc(stateWords(fin))}` : "is on its way"}.</h2>
      <p class="muted">${plural(steps.length, "step")} in ${dur(took)}${sc ? `. Part of the test “${esc(sc.plain_title)}”` : ""}.</p></div>
    <div style="display:flex;gap:12px;flex-wrap:wrap">${[[steps.length, "steps"], [bankCalls, bankCalls === 1 ? "time sent to the bank" : "times sent to the bank"], ...(rules.length ? [[`${rules.filter((r) => !r.broken).length} of ${rules.length}`, "rules kept"]] : [])].map(([v, k]) => `<div class="soft" style="padding:10px 14px;border-radius:12px"><div style="font-size:20px;font-weight:700">${esc(v)}</div><div class="dim" style="font-size:12px">${esc(k)}</div></div>`).join("")}</div>
    <label style="flex:1 1 100%;display:flex;align-items:center;gap:10px;font-size:13px;color:var(--muted)">Other payments<select class="in" id="txnpick" style="flex:1">${list.slice(0, 300).map((t) => `<option value="${esc(t.txn)}" ${t.txn === T.txn ? "selected" : ""}>${esc(short(t.txn))} · ${esc(stateWords(t.state) || "on its way")}${t.scenario ? " · " + esc(scen(t.scenario)?.plain_title || t.scenario) : ""}</option>`).join("")}</select></label>
  </section>
  <section class="card stack" aria-labelledby="st-h"><h2 id="st-h">Step by step</h2>
    <ol style="list-style:none;margin:0;padding:0;display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:14px">${steps.slice(0, 24).map(({e, s}, k) => `<li class="soft stack" style="gap:8px;padding:16px">
      <div style="display:flex;align-items:center;justify-content:space-between"><span class="num">${k + 1}</span><span class="dim" style="font-size:13px">${dur((ms(e) - e0) / 1000)}</span></div>
      <div style="font-size:15px;font-weight:700;line-height:1.4">${esc(s.t)}</div><div class="dim" style="font-size:13px">${esc(plainNode(nodeOf(e.component)))}</div></li>`).join("")}</ol></section>
  ${journeyMap("follow")}
  <section class="row"><div class="card stack" style="flex:1 1 520px"><h2>Did this payment follow the rules?</h2>
      ${rules.length ? `<ul style="list-style:none;margin:0;padding:0;display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:10px">${rules.map((r) => `<li style="display:flex;gap:10px;align-items:flex-start">${r.broken ? CROSS : CHECK}${esc(r.text)}</li>`).join("")}</ul>` : `<p class="muted">${sc ? "This payment’s test is not about money rules." : "This payment could not be linked to one test, so no rules are listed for it. The referee still checked every rule for the whole run."}</p>`}</div>
    <details class="card" style="flex:1 1 360px"><summary style="font-size:17px">Engineer details</summary><pre class="code" style="margin-top:12px">${esc(T.events.map((e) => `${dur((ms(e) - e0) / 1000).padStart(8)}  ${e.component}  ${e.event}${e.state ? " → " + e.state : ""}`).join("\n"))}</pre></details></section>`;
}

/* ------------------------------------------------------------------ screen: report card */
function viewReport() {
  if (!S.run || !S.doc) return noRun();
  const i = runInfo();
  if (!S.doc.results) return `<section class="card hero"><div class="grow stack" style="gap:12px"><span class="pill dim">${i.running ? "Still running" : "No results"}</span><h1>${i.running ? "The report card appears when the test finishes." : "This run has no results."}</h1>
    <p class="lead">${i.running ? "Watch it live on What’s happening." : esc(i.empty || "A practice run only makes a plan.")}</p></div><div class="side"><a class="btn pri" href="#/now?run=${encodeURIComponent(S.run)}">What’s happening</a></div></section>${coverage()}`;
  const res = S.doc.results.filter((r) => r.selected !== false && r.status !== "planned");
  const passed = res.filter((r) => r.status === "passed" || r.status === "flaky").length, total = res.length;
  const fails = res.filter((r) => r.status === "failed"), notrun = res.filter((r) => r.status === "not-run");
  const extraFails = S.doc.results.filter((r) => r.selected === false && r.status === "failed");
  const extraRan = S.doc.results.filter((r) => r.selected === false && ["passed", "failed", "flaky"].includes(r.status)).length;
  const rules = rulesOfRun(), broken = rules.filter((r) => r.broken);
  const pct = total ? passed / total : 0, C = 2 * Math.PI * 70;
  const good = i.verdict === "PASS";
  const groups = {};
  res.forEach((r) => { const g = groups[r.suite] || (groups[r.suite] = {n: 0, p: 0, f: 0}); g.n++; if (r.status === "passed" || r.status === "flaky") g.p++; if (r.status === "failed") g.f++; });
  return `
  <section class="card hero" aria-labelledby="grade">
    <div style="flex:none;position:relative;width:168px;height:168px"><svg aria-hidden="true" width="168" height="168" viewBox="0 0 168 168"><circle cx="84" cy="84" r="70" fill="none" stroke="#EEF1F6" stroke-width="16"/><circle cx="84" cy="84" r="70" fill="none" stroke="${good ? "#16A34A" : pct > 0.9 ? "#16A34A" : "#F59E0B"}" stroke-width="16" stroke-linecap="round" stroke-dasharray="${(C * pct).toFixed(1)} ${C.toFixed(1)}" transform="rotate(-90 84 84)"/></svg>
      <div style="position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center"><div style="font-size:36px;font-weight:700">${fmt(passed)}</div><div class="dim" style="font-size:14px">of ${fmt(total)} passed</div></div></div>
    <div class="grow stack" style="flex:1 1 480px;gap:12px"><span class="pill ${good ? "ok" : broken.length ? "bad" : "warn"}">${good ? "All good" : broken.length ? "A safety rule was broken" : `${plural(fails.length + notrun.length + extraFails.length, "thing")} to look at`}</span>
      <h1 id="grade">${good ? "The payment system passed every check." : broken.length ? "A safety rule was broken. This needs attention." : passed === total && extraFails.length ? "Your checks passed, but checks that ran alongside need a look." : "The payment system did well, but some checks need a look."}</h1>
      <p class="lead">${broken.length ? `The referee found ${plural(broken.length, "broken rule")}: ${esc(broken.map((r) => r.text.toLowerCase()).join("; "))}.` : `Every safety rule held: <b>${esc(rules.slice(0, 2).map((r) => r.text.toLowerCase()).join(" and ") || "no money rule was involved")}</b>.`}${fails.length && !broken.length ? " The checks that failed did not lose or double any money." : ""}</p>
      <div class="dim" style="font-size:14px">${esc((i.m.started || "").replace("T", " ").slice(0, 16))} · ${i.m.preset ? esc(dayTitle(i.m.preset.name)) + " · " : ""}${esc(i.m.profile || "")}</div></div>
    <div class="side"><a class="btn pri" href="#/start">Run it again</a><a class="btn" href="#/now?run=${encodeURIComponent(S.run)}">What happened</a></div>
  </section>
  ${fails.length || notrun.length || extraFails.length ? `<section class="card stack" aria-labelledby="fix-h"><h2 id="fix-h">${plural(fails.length + notrun.length + extraFails.length, "thing")} to look at</h2>${extraRan ? `<p class="muted">${plural(extraRan, "more check")} ran alongside the ones you chose, because they share a step. They are not counted in the ${fmt(total)}, but a problem in them still shows here.</p>` : ""}<div class="grid3" style="grid-template-columns:repeat(auto-fit,minmax(380px,1fr))">
    ${[...fails, ...notrun, ...extraFails].slice(0, 12).map((r) => { const sc = scen(r.id) || {}; return `<div class="fix">${r.selected === false ? '<span class="pill dim" style="font-size:12px;padding:2px 10px">Ran alongside your checks</span>' : ""}<div style="display:flex;align-items:center;gap:10px"><span style="width:28px;height:28px;border-radius:14px;background:#FEE2E2;display:flex;align-items:center;justify-content:center;flex:none">${CROSS}</span><div style="font-size:16px;font-weight:700">${esc(sc.plain_title || r.title || r.id)}</div></div>
      <p style="line-height:1.55;color:#334155">${r.status === "not-run" ? "It never ran: " : "It did not work: "}${esc(brief(r.reason) || "no reason recorded")}</p>
      <p class="muted" style="font-size:14px"><b>Money safe?</b> ${broken.some((b) => (sc.oracle || []).includes(b.check)) ? "Check: a safety rule this test watches was broken." : "Yes. The referee found no broken safety rule for it."}</p>
      <details style="font-size:13px;color:var(--muted)"><summary>Engineer details</summary><div class="mono" style="margin-top:6px;white-space:pre-wrap;word-break:break-word">${r.reason && r.reason.length > 180 ? esc(r.reason) + "<br><br>" : ""}${esc(r.id)} · ${esc(r.group || "")} · re-run: ./harness/run.sh --scenario ${esc(r.id)} --seed ${esc(i.m.seed ?? 4711)}</div></details></div>`; }).join("")}</div></section>` : ""}
  <section class="row"><div class="card stack" style="flex:3 1 600px;gap:16px"><h2>How each kind of check went</h2>${Object.entries(groups).map(([s, g]) => `<div class="stack" style="gap:6px">
      <div style="display:flex;justify-content:space-between;gap:12px;font-size:15px"><span><b>${esc(suiteName(s))}</b> <span class="muted">· ${esc(((S.meta.suites || {})[s] || {}).plain || "")}</span></span><span style="font-weight:600;color:${g.f ? "#B91C1C" : g.p === g.n ? "#166534" : "#92400E"}">${g.p} of ${g.n}</span></div>
      <div class="bar thin"><span style="width:${(100 * g.p / g.n).toFixed(1)}%;background:#16A34A"></span><span style="width:${(100 * g.f / g.n).toFixed(1)}%;background:#DC2626"></span></div></div>`).join("")}</div>
    <div class="card stack" style="flex:2 1 380px;gap:12px;background:${broken.length ? "#FFFBFB" : "#F0FDF4"};border-color:${broken.length ? "#F3C4C4" : "#BBF7D0"}"><h2>Safety rules: ${broken.length ? `${plural(broken.length, "rule")} broken` : `all ${rules.length} kept`}</h2>
      <p style="font-size:14px;color:${broken.length ? "#991B1B" : "#166534"}">The referee checked these after every round. Breaking even one fails the whole test.</p>
      <ul style="list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:9px;font-size:15px">${rules.map((r) => `<li style="display:flex;gap:10px">${r.broken ? CROSS : CHECK}${esc(r.text)}</li>`).join("") || '<li class="muted">No money rule was involved in this run.</li>'}</ul></div></section>
  ${coverage()}`;
}
function imagesNote() {
  const imgs = Object.entries(S.doc?.manifest?.images || {});
  if (!imgs.length) return "";
  const rows = imgs.flatMap(([stack, rs]) => rs.map((r) => ({stack, ...r}))), floating = [...new Set(rows.filter((r) => r.floating).map((r) => r.image))];
  return `<details style="flex:1 1 100%"><summary>Engineer details: images tested${floating.length ? ` (${floating.length} with a tag that can change)` : ""}</summary>
    ${floating.length ? `<p class="muted" style="margin:10px 0">These tags can point to a different image on another day, so the same settings may test something else: <b>${floating.map(esc).join(", ")}</b>. The exact image of this run is listed below.</p>` : ""}
    <table class="t" style="margin-top:8px"><tr><th>Part</th><th>Image</th><th>Exact id</th></tr>${rows.map((r) => `<tr><td>${esc(r.part)}</td><td class="mono">${esc(r.image)}${r.floating ? ' <span class="pill warn" style="padding:1px 8px;font-size:11px">can change</span>' : ""}</td><td class="mono" style="word-break:break-all">${esc((r.id || "").slice(0, 80))}</td></tr>`).join("")}</table></details>`;
}
function coverage() {
  const cov = S.cat.coverage || [], covered = cov.filter((c) => c.implemented.length).length;
  const files = [...(S.doc?.files || []).map((f) => [f, `/api/runs/${encodeURIComponent(S.run)}/file/${encodeURIComponent(f)}`]), ...(S.doc?.logs || []).map((f) => [f, `/api/runs/${encodeURIComponent(S.run)}/log/${encodeURIComponent(f)}`])];
  return `<section class="card" style="display:flex;flex-wrap:wrap;gap:20px;align-items:center"><div class="stack" style="flex:1 1 480px;gap:6px"><h2>How much of the plan we test</h2>
      <p class="muted" style="line-height:1.55">The handbook lists ${cov.length} ways things can go wrong. We have a check for ${covered} of them. The other ${cov.length - covered} are planned, so we know exactly what is not covered yet.</p></div>
    <div class="stack" style="flex:1 1 360px;gap:8px"><div class="bar"><span style="width:${cov.length ? (100 * covered / cov.length).toFixed(1) : 0}%;background:#4F46E5"></span></div><div style="display:flex;justify-content:space-between;font-size:14px" class="muted"><span><b style="color:#0F172A">${covered}</b> covered</span><span><b style="color:#0F172A">${cov.length - covered}</b> planned</span></div></div>
    ${imagesNote()}
    ${files.length ? `<details style="flex:1 1 100%"><summary>Engineer details: files and logs</summary><div style="margin-top:10px;display:flex;flex-wrap:wrap;gap:8px">${files.map(([f, u]) => `<a class="btn sm" target="_blank" rel="noopener" href="${u}">${esc(f)}</a>`).join("")}</div></details>` : ""}</section>`;
}

/* ------------------------------------------------------------------ render and events */

/* ------------------------------------------------------------------ the lab: prep, play, one thing at a time */
const LAB_LOOK = {
  cold: ["Not ready", "#64748B", "#EEF1F5", false], cleaning: ["Cleaning up…", "#1D4ED8", "#DBEAFE", true],
  warming: ["Warming up…", "#B45309", "#FEF3C7", true], ready: ["Ready", "#15803D", "#DCFCE7", false], error: ["Problem", "#B91C1C", "#FEE2E2", false],
};
async function pollLab() {
  clearTimeout(pollLab.t);
  let L = null;
  try { L = await api("/api/lab"); } catch (_) { /* the server is restarting: try again */ }
  if (L) {
    const before = S.lab, key = (x) => x && JSON.stringify([x.state, x.busy, x.active, x.session.length, x.message, x.error, x.running, x.live_done, x.results]);
    S.lab = L;
    renderLabBar();
    if (before && before.active && before.active !== L.active) loadRuns().catch(() => {});
    if (before && before.busy && !L.busy) S.selPinned = false;   // the job is over: the next one is followed again
    if (key(before) !== key(L) && (S.screen === "now" || S.screen === "start")) render(true);
  }
  const fast = !L || L.busy || ["warming", "cleaning"].includes(L.state);
  pollLab.t = setTimeout(pollLab, fast ? 1000 : 5000);
}
function labWord() {
  const L = S.lab; if (!L) return "";
  const [w] = LAB_LOOK[L.state] || LAB_LOOK.cold;
  return L.state === "ready" && L.busy ? "Ready · playing" : w;
}
function renderLabBar() {
  const el = $("#labbar"), L = S.lab; if (!el || !L) return;
  const [, ink, bg, spin] = LAB_LOOK[L.state] || LAB_LOOK.cold, secs = Math.max(0, Math.round(Date.now() / 1000 - L.since));
  const clock = spin ? ` · ${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}` : "";
  const busy = L.busy || !!L.outside, title = L.error ? `${L.message} ${L.error}` : L.message;
  el.innerHTML = `<span class="labchip" style="color:${ink};background:${bg}" title="${esc(title)}">${spin ? '<span class="spin" aria-hidden="true"></span>' : `<span class="dot" style="background:${ink}"></span>`}${esc(labWord())}${clock}${L.state === "cold" && L.leftover ? " · leftovers found" : ""}</span>
    ${L.outside ? `<a class="btn sm" href="#/run?run=${encodeURIComponent(L.outside)}">Running outside the lab</a>` : busy ? `<button type="button" class="btn sm" data-lab="stop">Stop</button>` : `<button type="button" class="btn sm pri" data-lab="prep" title="Clean up, then start the system and load its settings">${L.state === "ready" ? "Prep again" : "Prep"}</button>`}
    <button type="button" class="btn sm" data-lab="clean" ${busy || (L.state === "cold" && !L.leftover) ? "disabled" : ""} title="Switch the system off and remove its pretend data">Clean up</button>`;
}
setInterval(() => { if (S.lab && LAB_LOOK[S.lab.state]?.[3]) renderLabBar(); }, 1000);   // the warm-up clock

function labKind() {
  const kinds = S.meta.kinds || [];
  if (!S.labKind) S.labKind = (kinds[Math.min(1, kinds.length - 1)] || {}).id || "";
  return kinds.find((k) => k.id === S.labKind) || null;
}
function labChecks(k) {
  if (k && k.scenarios) { const ok = new Set((S.cat?.scenarios || []).filter((s) => s.implemented).map((s) => s.id)); return k.scenarios.filter((id) => ok.has(id)); }   // a test plan keeps its own order
  const rank = {};
  for (const [g, d] of Object.entries(S.cat?.groups || {})) rank[g] = d.order ?? 999;
  const stackRank = Object.keys(S.cat?.stacks || {});
  return (S.cat?.scenarios || []).filter((s) => s.implemented && (!k || ((!k.suites || k.suites.includes(s.suite)) && (!k.profile || s.profiles.includes(k.profile)))))
    .sort((a, b) => (stackRank.indexOf(a.stack) - stackRank.indexOf(b.stack)) || ((rank[a.group] ?? 999) - (rank[b.group] ?? 999)) || a.id.localeCompare(b.id)).map((s) => s.id);
}
function labState(id) {
  const L = S.lab;
  if (L.active && L.running.includes(id)) return "run";
  if (L.active && L.live_done[id]) return L.live_done[id] === "failed" ? "bad" : "ok";
  const r = L.results[id];
  if (!r) return "never";
  if (r.status === "queued") return L.busy ? "queued" : "never";
  return r.status === "failed" ? "bad" : ["passed", "flaky"].includes(r.status) ? "ok" : "skip";
}
function labMates(id) {   // the checks that run with it: one script runs its group's checks together
  const g = scen(id)?.group;
  return (S.cat?.scenarios || []).filter((s) => s.implemented && s.group === g && s.id !== id).map((s) => s.id);
}
function isWarmupCheck(id) { const s = scen(id); return s && S.cat?.stacks?.[s.stack]?.setup && S.cat.groups?.[s.group]?.command === S.cat.stacks[s.stack].setup; }
async function labOpen(run, sel) {
  if (labOpen.busy === (run || "-")) return;
  labOpen.busy = run || "-";
  const pinned = S.selPinned, keepSel = sel ?? S.sel;
  try {
    if (!run) { if (S.es) { S.es.close(); S.es = null; } Object.assign(S, {run: null, doc: null, events: [], live: false, starting: false}); S.rev++; }
    else await openRun(run);
  } finally {
    Object.assign(S, {sel: keepSel, selPinned: pinned}); labOpen.busy = null;
    if (S.screen === "now") render(true);
  }
}
function viewLab() {
  const L = S.lab;
  if (!L) return '<section class="card labtop"><span class="spin" style="color:#4F46E5" aria-hidden="true"></span><div>Asking the lab what is running… <span class="dim">(if this stays, the console server may be busy or need a restart)</span></div></section>';
  const k = labKind(), order = labChecks(k);
  const following = L.active && !S.selPinned;   // something runs and no other check was picked: show it live
  if (following) { const cur = L.running[L.running.length - 1]; if (cur && order.includes(cur)) S.sel = cur; }
  if (!S.sel || !order.includes(S.sel)) S.sel = order.find((id) => labState(id) === "bad") || order[0];
  // the run whose events show the selected check: the live one while following it, else the one that last played it
  const want = following || (L.active && (L.running.includes(S.sel) || L.live_done[S.sel])) ? L.active : (L.results[S.sel]?.run || null);
  if (want !== S.run && !labOpen.busy) labOpen(want, S.sel);
  const states = Object.fromEntries(order.map((id) => [id, labState(id)]));
  const busy = L.busy || !!L.outside, failed = order.filter((id) => states[id] === "bad"), played = order.filter((id) => ["ok", "bad"].includes(states[id]));
  const off = (x) => (x ? "disabled" : "");
  const evLink = (id) => (L.results[id]?.evidence ? `/api/runs/${encodeURIComponent(L.results[id].run)}/evidence/${encodeURIComponent(id)}` : null);
  const hint = L.error ? (S.meta.stop_hints || []).find((h) => { try { return new RegExp(h.match, "i").test(L.error); } catch (_) { return false; } }) : null;
  const [, ink, bg] = LAB_LOOK[L.state] || LAB_LOOK.cold;
  const outside = L.outside ? `<div class="lab-err" style="background:#EEF2FF;border-color:#C7D2FE"><b>A test started outside the lab is running.</b> The lab waits for it before it prepares, plays or cleans up anything. <a href="#/run?run=${encodeURIComponent(L.outside)}">Watch it live</a></div>` : "";
  const msg = outside + (L.state === "error" ? `<div class="lab-err"><b>${esc(hint ? hint.title : L.message)}</b> ${esc(hint ? hint.plain : "")}<div class="dim mono" style="font-size:11.5px;margin-top:4px">${esc(brief(L.error || "", 300))}</div>${hint?.try ? `<div style="font-size:13px;margin-top:4px">Try: ${hint.try.map(esc).join(" · ")}</div>` : ""}</div>`
    : `<div style="font-size:14px">${esc(L.message)}</div>`);
  const top = `<section class="card labtop">
    <div class="grow stack" style="gap:8px;min-width:280px">
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap"><span class="labchip" style="color:${ink};background:${bg}">${LAB_LOOK[L.state]?.[3] ? '<span class="spin" aria-hidden="true"></span>' : `<span class="dot" style="background:${ink}"></span>`}${esc(labWord())}</span>
        <label class="dim" style="font-size:13px">Test list <select id="labkind" ${off(busy)}>${(S.meta.kinds || []).map((x) => `<option value="${esc(x.id)}" ${x.id === S.labKind ? "selected" : ""}>${esc(x.title)}</option>`).join("")}</select></label>
        <span class="dim" style="font-size:13px">${plural(order.length, "check")} · ${played.length} played${failed.length ? ` · <b style="color:#B91C1C">${failed.length} did not work</b>` : ""}</span></div>
      ${msg}
    </div>
    <div class="lab-actions">
      <button type="button" class="btn pri" data-lab="all" ${off(busy || !order.length)} title="Warm up if needed, then play every check in the list, in order; cleans up after">▶ Run all</button>
      <button type="button" class="btn" data-lab="stop" ${off(!busy)}>■ Stop</button>
      <button type="button" class="btn" data-lab="replay-failed" ${off(busy || !failed.length)}>↻ Replay ${failed.length || ""} failed</button>
      <a class="btn${L.session.length ? "" : " is-off"}" ${L.session.length ? 'target="_blank" rel="noopener" href="/api/lab/evidence"' : 'aria-disabled="true"'}>Evidence report</a>
    </div></section>`;
  const tools = (id, st) => {
    const ev = evLink(id);
    const main = st === "run" ? `<button type="button" class="ic-btn stop" data-lab="stop" title="Stop">■</button>`
      : `<button type="button" class="ic-btn${busy ? " is-off" : ""}" data-lab-play="${esc(id)}" ${off(busy)} title="${st === "never" ? "Play" : "Replay"}${isWarmupCheck(id) ? " (warms up again)" : ""}">${st === "never" ? "▶" : "↻"}</button>`;
    return `${main}${ev ? `<a class="ic-btn ev" target="_blank" rel="noopener" href="${ev}" title="Evidence">Evidence</a>` : ""}`;
  };
  const panel = (id, st) => {
    const mates = labMates(id), ev = evLink(id);
    return `<div class="check-panel">
      ${st === "run" ? `<button type="button" class="btn" data-lab="stop">■ Stop</button>`
        : `<button type="button" class="btn pri" data-lab-play="${esc(id)}" ${off(busy)}>${st === "never" ? "▶ Play" : "↻ Replay"}</button>`}
      ${ev ? `<a class="btn" target="_blank" rel="noopener" href="${ev}">Evidence</a>` : `<span class="btn is-off" aria-disabled="true">Evidence</span>`}
      <span class="dim" style="font-size:12px;flex:1 1 200px">${busy && st !== "run" ? "Something is running: wait for it, or press Stop." : isWarmupCheck(id) ? "Part of the warm-up: playing it warms up again." : mates.length ? `Runs together with ${plural(mates.length, "other check")} (they share one script).` : L.state === "ready" ? "Plays on the warm system." : "Warms up first, then plays."}</span></div>`;
  };
  const note = (id) => (states[id] === "queued" ? "" : L.results[id]?.status === "not-run" ? "did not run" : "");
  return viewHome(runInfo(), {order, states, top, tools, panel, note, planHead: ""});
}

const VIEWS = {now: viewLab, run: viewNow, start: viewStart, follow: viewFollow, report: viewReport};
function render(live = false) {
  if (!S.meta) return;
  if (live && document.activeElement && ["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName)) return;
  const y = window.scrollY;
  $("#nav").innerHTML = TABS.map(([k, t]) => `<a class="tab" href="#/${k}${S.run && k !== "start" ? `?run=${encodeURIComponent(S.run)}` : ""}" ${S.screen === k ? 'aria-current="page"' : ""}>${t}</a>`).join("");
  const keep = {};   // live updates redraw the screen: keep where each list was scrolled to
  if (document.querySelectorAll) for (const el of document.querySelectorAll("[data-keep]")) keep[el.dataset.keep] = el.scrollTop;
  try { $("#view").innerHTML = VIEWS[S.screen](); } catch (e) { console.error(e); $("#view").innerHTML = `<div class="card err">This screen could not be drawn: ${esc(e.message)}</div>`; }
  if (live) window.scrollTo(0, y);
  if (document.querySelectorAll) for (const el of document.querySelectorAll("[data-keep]")) if (keep[el.dataset.keep] != null) el.scrollTop = keep[el.dataset.keep];
  if (S.screen === "now" && S.sel && S._shownSel !== S.sel) {   // bring a newly selected check into view in the plan list
    S._shownSel = S.sel;
    const el = document.querySelector && document.querySelector(".plan-item.sel");
    if (el && el.scrollIntoView) el.scrollIntoView({block: "nearest"});
  }
}
document.addEventListener("click", (ev) => {
  const t = ev.target.closest("[data-lab],[data-lab-play],[data-mode],[data-replay-failed],#step-next,#step-auto,#clean-now,[data-replay],[data-node],[data-words],[data-step],[data-kind],[data-day],[data-sel],[data-dtab],[data-con],#go,#stop,#clean,#clean-yes,#clean-no,#again");
  if (!t) return;
  if (t.dataset.lab) labClick(t.dataset.lab);
  else if (t.dataset.labPlay) { if (t.disabled) return; S.sel = t.dataset.labPlay; S.selPinned = false; labPost("play", {scenarios: [t.dataset.labPlay]}); }
  else if (t.dataset.mode) { S.start.step = t.dataset.mode === "step"; render(true); }
  else if (t.dataset.replayFailed != null) startReplayMany(JSON.parse(t.dataset.replayFailed));
  else if (t.id === "step-next" || t.id === "step-auto") stepRun(t.id === "step-next" ? "next" : "auto");
  else if (t.id === "clean-now") startClean();
  else if (t.dataset.replay) startReplay(t.dataset.replay);
  else if (t.dataset.node) { S.node = S.node === t.dataset.node && S.screen === "now" ? null : t.dataset.node; render(true); }
  else if (t.dataset.sel) { S.sel = t.dataset.sel; S.selPinned = S.screen === "now" ? !!(S.lab?.active && !S.lab.running.includes(S.sel)) : S.live && S.sel !== runInfo().current?.id; S.step = null; S.node = null; render(true); }
  else if (t.dataset.dtab) { S.node = t.dataset.dtab === "node" ? (S.node || [...(S.testNodes || [])].find((n) => node(n)?.role !== "oracle") || (S.meta.topology.nodes || [])[0]?.id) : null; render(true); }
  else if (t.dataset.con) { if (t.dataset.con === "pause") { S.paused = !S.paused; S.pausedEvents = S.paused ? [...S.events] : null; } else S.con = t.dataset.con; render(true); }
  else if (t.dataset.words) { S.simple = t.dataset.words === "simple"; render(true); }
  else if (t.dataset.step != null) { S.step = Number(t.dataset.step); S.node = null; render(true); }
  else if (t.dataset.kind) { S.start.kind = t.dataset.kind; render(true); }
  else if (t.dataset.day != null) { S.start.day = t.dataset.day; S.start.sets = {}; S.start.resolved = null; resolveDay(); render(true); }
  else if (t.id === "go") startRun();
  else if (t.id === "clean") { S.clean.ask = true; render(true); }
  else if (t.id === "clean-yes") startClean();
  else if (t.id === "clean-no") { S.clean.ask = false; render(true); }
  else if (t.id === "again") startAgain();
  else if (t.id === "stop") { S.stopping = S.run; render(true); api(`/api/runs/${encodeURIComponent(S.run)}/stop`, {}).then(() => toast("Stopping the test. The system is switched off again before it ends.")).catch((e) => toast(e.message)); }
});
document.addEventListener("keydown", (ev) => {
  const g = ev.target.closest && ev.target.closest(".tnode");
  if (g && (ev.key === "Enter" || ev.key === " ")) { ev.preventDefault(); g.dispatchEvent(new MouseEvent("click", {bubbles: true})); }
});
document.addEventListener("change", (ev) => {
  const t = ev.target;
  if (t.id === "practice") { S.start.practice = t.checked; render(true); }
  else if (t.id === "txnpick") { S.follow.txn = t.value; S.node = null; render(true); }
  else if (t.id === "runpick") { location.hash = `#/${S.screen === "now" || S.screen === "start" ? "run" : S.screen}?run=${encodeURIComponent(t.value)}`; }
  else if (t.id === "labkind") { S.labKind = t.value; S.sel = null; S.selPinned = false; render(true); }
  else if (t.dataset.param) {
    const k = t.dataset.param, base = S.start.resolved?.values?.[k];
    if (String(base) === t.value) delete S.start.sets[k]; else S.start.sets[k] = t.value;
    resolveDay();
  }
});
document.addEventListener("input", (ev) => {
  if (ev.target.id === "runname") { S.start.name = ev.target.value; return; }
  if (ev.target.id === "fq") { S.follow.q = ev.target.value; clearTimeout(ev.target._t); ev.target._t = setTimeout(() => { render(true); const f = $("#fq"); if (f) { f.focus(); f.setSelectionRange(f.value.length, f.value.length); } }, 250); }
});
function route() {
  const [p, q] = (location.hash.replace(/^#\/?/, "") || "now").split("?");
  const params = new URLSearchParams(q || "");
  return {screen: VIEWS[p] ? p : "now", run: params.get("run"), txn: params.get("txn")};
}
async function onRoute() {
  const r = route(), changed = r.screen !== S.screen;
  S.screen = r.screen; if (r.txn) S.follow.txn = r.txn;
  if (r.run && r.run !== S.run && S.screen !== "now") await openRun(r.run); else render();
  if (changed) { window.scrollTo(0, 0); $("#view").focus({preventScroll: true}); }
}
async function init() {
  try { [S.meta, S.cat, S.presets] = await Promise.all([api("/api/meta"), api("/api/catalogue"), api("/api/presets")]); }
  catch (e) { $("#view").innerHTML = `<div class="card err">The console cannot reach its server: ${esc(e.message)}</div>`; return; }
  S.stopping = S.meta.stopping || null; document.title = S.meta.title; $("#brand-title").textContent = S.meta.title; $("#brand-sub").textContent = S.meta.subtitle || "";
  $("#foot-left").textContent = `${S.meta.target} · ${S.meta.runner ? S.meta.runner + " computer" : "this computer"}`;
  await loadRuns();
  window.addEventListener("hashchange", onRoute);
  const r = route(); S.screen = r.screen; if (r.txn) S.follow.txn = r.txn;
  pollLab();   // not awaited: the page is drawn at once and the lab's state fills in when it arrives
  if (r.run && S.screen !== "now") { await openRun(r.run); $("#runpick").value = r.run; } else render();   // the lab starts with nothing open
  setInterval(() => { if (!S.live) loadRuns().catch(() => {}); }, 6000);
}
init();
