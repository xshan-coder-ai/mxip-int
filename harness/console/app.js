/* Test lab console: the plain-language console over the console API (core/console.py). No dependencies, no build.
   Every word about the system under test comes from the target: /api/meta (title, parts of the system, state words,
   event sentences, stop hints, kinds of test and day, safety rules) and /api/catalogue (each test's plain title, why,
   steps). Runs are replayed from trace.jsonl or followed live over Server-Sent Events. The classic engineer console
   lives at /classic/. */
"use strict";

const S = {
  meta: null, cat: null, presets: [], runs: [], run: null, doc: null, events: [], live: false, es: null, rev: 0,
  screen: "now", node: null, simple: true, step: null, diag: "", clean: {state: "none", ask: false, err: null},
  start: {kind: null, day: null, sets: {}, practice: true, resolved: null, err: null},
  follow: {txn: null, q: ""},
};
const TABS = [["now", "What’s happening"], ["start", "Start a test"], ["follow", "Follow a payment"], ["report", "Report card"]];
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
function derive() {
  if (derive.rev === S.rev && derive.run === S.run) return derive.d;
  const ev = S.events, d = {byNode: {}, lastNode: {}, txns: new Map(), cases: {}, order: [], oracle: [], breaks: [], faults: [], samples: {},
                           t0: ev.length ? ms(ev[0]) : null, t1: ev.length ? ms(ev[ev.length - 1]) : null, preflight: null, finished: null};
  let running = null;
  for (const e of ev) {
    const n = nodeOf(e.component);
    if (e.event === "case_started") running = e.scenario; else if (/^case_/.test(e.event || "") && e.scenario === running) running = null;
    if (e.kind !== "meta" && e.kind !== "step" && e.kind !== "sample") { d.byNode[n] = (d.byNode[n] || 0) + 1; d.lastNode[n] = e; }
    if (e.txn) {
      let t = d.txns.get(e.txn);
      if (!t) d.txns.set(e.txn, (t = {txn: e.txn, events: [], state: null, scenario: null}));
      t.events.push(e); if (e.state) t.state = e.state; if (e.scenario) t.scenario = e.scenario; else if (!t.scenario && running) t.scenario = running;
    }
    if (e.scenario && /^case_/.test(e.event)) {
      const c = d.cases[e.scenario] || (d.cases[e.scenario] = {id: e.scenario});
      if (e.event === "case_started") { c.started = ms(e); d.order.push(e.scenario); } else { c.ended = ms(e); c.result = e.event.slice(5); c.reason = e.detail?.reason; }
    }
    if (e.kind === "oracle") d.oracle.push(e);
    if (e.event === "break") d.breaks.push(e);
    if (e.kind === "fault") d.faults.push(e);
    if (e.kind === "sample") (d.samples[e.event] = d.samples[e.event] || []).push(e);
    if (e.event === "preflight_failed") d.preflight = e;
    if (e.event === "run_finished") d.finished = e;
  }
  derive.rev = S.rev; derive.run = S.run; derive.d = d;
  return d;
}

function runInfo() {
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
  const hay = `${reason}\n${S.diag}`;
  const hint = (S.meta.stop_hints || []).find((h) => { try { return new RegExp(h.match, "i").test(hay); } catch (_) { return false; } });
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
  return `${when} · ${what}`;
}
async function openRun(id) {
  if (S.es) { S.es.close(); S.es = null; }
  Object.assign(S, {run: id || null, events: [], doc: null, live: false, node: null, step: null, diag: "", clean: {state: "none", ask: false, err: null}});
  S.follow.txn = null; S.rev++;
  if (!id) return render();
  try { S.doc = await api(`/api/runs/${encodeURIComponent(id)}`); } catch (e) { S.doc = null; toast(`That run was not found`); return render(); }
  if (S.doc.live || S.doc.manifest?.state === "running") { S.live = true; follow(id); }
  else {
    const tr = await api(`/api/runs/${encodeURIComponent(id)}/trace`).catch(() => ({events: []}));
    S.events = (tr.events || []).sort((a, b) => ms(a) - ms(b));
    const diag = (S.doc.logs || []).find((f) => /diagnostics|preflight/.test(f));
    if (diag) S.diag = await fetch(`/api/runs/${encodeURIComponent(id)}/log/${encodeURIComponent(diag)}`).then((r) => (r.ok ? r.text() : "")).catch(() => "");
    const c = await api(`/api/runs/${encodeURIComponent(id)}/cleanup`).catch(() => null);
    if (c && c.state !== "none") { S.clean.state = c.state; if (c.state === "running") pollClean(id); }
  }
  S.rev++; render();
}
function follow(id) {
  const es = new EventSource(`/api/runs/${encodeURIComponent(id)}/events`);
  S.es = es; let pending = false;
  es.addEventListener("trace", (e) => {
    try { S.events.push(JSON.parse(e.data)); } catch (_) { return; }
    S.rev++;
    if (!pending) { pending = true; setTimeout(() => { pending = false; if (S.screen !== "start") render(true); }, 500); }
  });
  es.addEventListener("end", async () => { es.close(); S.es = null; S.live = false; toast("The test has finished"); await loadRuns(); await openRun(id); });
}

/* ------------------------------------------------------------------ journey map */
function journeyMap(scene) {
  const t = S.meta.topology, ns = t.nodes || [];
  if (!ns.length) return "";
  const d = derive(), info = runInfo();
  const cols = Math.max(...ns.map((n) => n.x)) + 1, rows = Math.max(...ns.map((n) => n.y)) + 1;
  const W = 1180, NW = 190, NH = 136, H = 60 + (rows - 1) * 190 + NH;
  const px = (n) => 30 + (cols > 1 ? n.x * ((W - 60 - NW) / (cols - 1)) : 0), py = (n) => 30 + n.y * 190;
  const now = d.t1 || Date.now();
  const hint = scene === "stopped" ? stopHint().hint : null;
  const followTxn = scene === "follow" ? d.txns.get(S.follow.txn) : null;
  const steps = {};
  if (followTxn) { let k = 0; for (const e of followTxn.events) { const n = nodeOf(e.component); if (!steps[n] && node(n)) steps[n] = ++k; } }
  const recent = (id) => { const e = d.lastNode[id]; return e && (now - ms(e)) < 15000; };
  const limit = (S.meta.metrics || []).find((m) => m.limit);
  const status = (n) => {
    if (scene === "stopped") return hint && hint.node === n.id ? "stopped" : (n.role === "oracle" ? "waiting" : "waiting");
    if (scene === "follow") return steps[n.id] ? "done" : n.role === "oracle" ? "watching" : "unused";
    if (n.role === "oracle") return info.running ? "watching" : (d.oracle.length ? "done" : "waiting");
    if (!info.running) return d.byNode[n.id] ? "done" : "waiting";
    if (limit && nodeOf((d.samples[limit.event] || []).slice(-1)[0]?.component || "") === n.id) {
      const v = metricValues(limit).slice(-1)[0], L = S.meta.limits[limit.limit]?.value;
      if (v != null && L && v >= 0.75 * L) return "busy";
    }
    return recent(n.id) ? "working" : "waiting";
  };
  const byId = Object.fromEntries(ns.map((n) => [n.id, n]));
  const hotEdges = new Set();
  const markPath = (a, b) => { const p = pathBetween(a, b); p.forEach((i) => hotEdges.add(i)); };
  const windowEvents = scene === "follow" ? (followTxn?.events || []) : scene === "now" && info.running ? S.events.filter((e) => now - ms(e) < 15000) : scene === "now" ? S.events : [];
  for (const e of windowEvents) {
    const a = e.from && nodeOf(e.from), b = e.to && nodeOf(e.to), c = nodeOf(e.component);
    if (a && b && byId[a] && byId[b]) markPath(a, b);
    else if (byId[c] && byId[c].role !== "oracle") markPath(ns.find((n) => n.role === "client")?.id, c);
  }
  const sel = S.node && byId[S.node] ? S.node : (scene === "stopped" && hint?.node) || (scene === "follow" ? Object.keys(steps)[2] || Object.keys(steps)[0] : null) || ns.find((n) => n.role === "mock")?.id || ns[0].id;
  const pct = (v, of) => (100 * v / of).toFixed(3) + "%";
  let edges = "", labels = "";
  (t.edges || []).forEach((e, i) => {
    const a = byId[e.from], b = byId[e.to]; if (!a || !b) return;
    let dpath;
    if (a.x !== b.x) {
      const [l, r] = a.x < b.x ? [a, b] : [b, a];
      const x1 = px(l) + NW, y1 = py(l) + NH / 2, x2 = px(r), y2 = py(r) + NH / 2, mx = (x1 + x2) / 2;
      dpath = `M${x1} ${y1} C${mx} ${y1} ${mx} ${y2} ${x2} ${y2}`;
      if (e.label && x2 - x1 >= 110) labels += `<span class="jm-label" style="left:${pct(mx, W)};top:${pct((y1 + y2) / 2, H)}">${esc(e.label)}</span>`;
      else if (e.label && x2 - x1 < 110) labels += `<span class="jm-label" style="left:${pct(mx, W)};top:${pct(Math.min(y1, y2) + NH / 2 + 2, H)};transform:translate(-50%,0)">${esc(e.label)}</span>`;
    } else {
      const [u, w] = a.y < b.y ? [a, b] : [b, a];
      const x = px(u) + NW / 2;
      dpath = `M${x} ${py(u) + NH} L${x} ${py(w)}`;
      if (e.label) labels += `<span class="jm-label" style="left:${pct(x, W)};top:${pct((py(u) + NH + py(w)) / 2, H)}">${esc(e.label)}</span>`;
    }
    const broken = scene === "stopped" && hint && (e.from === hint.node || e.to === hint.node);
    const watch = a.role === "oracle" || b.role === "oracle";
    const hot = hotEdges.has(i);
    const cls = broken ? "bad" : hot ? "on" : watch ? "watch" : scene === "now" && info.running ? "" : "off";
    edges += `<path class="jm-edge ${cls}" d="${dpath}" pathLength="100"/>`;
    if (hot && scene === "now" && info.running) edges += `<path class="jm-pk" d="${dpath}" pathLength="100" style="animation-delay:${(-0.4 * i).toFixed(1)}s"/>`;
  });
  const nodesHtml = ns.map((n) => {
    const [label, bg, ink] = STATUS[status(n)];
    const [tint, rink] = ROLE[n.role] || ROLE.system;
    const title = S.simple ? (n.plain || n.label) : n.label, sub = S.simple ? (n.does || "") : (n.plain || "");
    return `<button type="button" class="jm-node${sel === n.id ? " sel" : ""}${scene === "follow" && !steps[n.id] && n.role !== "oracle" ? " dimmed" : ""}" data-node="${esc(n.id)}" aria-pressed="${sel === n.id}"
      aria-label="${esc((n.plain || n.label) + ", " + label + ". " + (n.does || ""))}" style="left:${pct(px(n), W)};top:${pct(py(n), H)};width:${pct(NW, W)};height:${pct(NH, H)}">
      <div style="display:flex;align-items:center;gap:8px"><span class="ic" style="background:${tint}"><svg aria-hidden="true" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="${rink}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="${ICON[n.role] || ICON.system}"/></svg></span>
      <span class="st" style="background:${bg};color:${ink}"><span class="dot ${status(n) === "working" || status(n) === "busy" ? "pulse" : ""}" style="width:6px;height:6px"></span>${label}</span>
      ${steps[n.id] ? `<span class="jm-step">${steps[n.id]}</span>` : ""}</div>
      <div style="display:flex;flex-direction:column;gap:2px;min-width:0"><span class="tt">${esc(title)}</span><span class="ss">${esc(sub)}</span></div></button>`;
  }).join("");
  const sn = byId[sel], [stint, sink] = ROLE[sn.role] || ROLE.system;
  const last = d.lastNode[sel];
  const nowText = scene === "stopped" && hint && hint.node === sel ? hint.plain
    : scene === "follow" ? ((followTxn?.events || []).filter((e) => nodeOf(e.component) === sel).map((e) => say(e)?.t).filter(Boolean).join(". ") || "Not used by this payment.")
    : last ? `${say(last)?.t || "Busy"}${S.live ? ` (${ago(ms(last) + (Date.now() - (d.t1 || Date.now())))})` : ""}.` : (info.running ? "Nothing yet in this test." : "Not used in this run.");
  const facts = scene === "follow" ? [] : [[fmt(d.byNode[sel] || 0), "things it did in this run"], ...(limit && limitNodeId() === sel ? [[`${metricValues(limit).slice(-1)[0] ?? "—"} / ${S.meta.limits[limit.limit]?.value}`, "requests at once now / most allowed"]] : [])];
  const heading = scene === "stopped" ? "Where it stopped" : scene === "follow" ? "The path of this payment" : "How a payment travels through the system";
  const subheading = scene === "stopped" ? "The red box could not start, so the parts after it never got their turn."
    : scene === "follow" ? "The numbers show the order of each step. Click a box to read what happened there."
    : info.running ? "Each box is one part of the system. The moving dots are payments being tested right now." : "Each box is one part of the system. Click one to see what it did in this run.";
  return `<section class="card stack" aria-labelledby="jm-h" style="gap:18px">
    <div style="display:flex;flex-wrap:wrap;align-items:center;gap:12px 20px"><div class="grow" style="flex:1 1 360px"><h2 id="jm-h">${heading}</h2><p class="muted" style="font-size:14px;margin-top:4px">${subheading}</p></div>
      <div class="seg" role="group" aria-label="Words on the map"><button type="button" data-words="simple" aria-pressed="${S.simple}">Simple words</button><button type="button" data-words="tech" aria-pressed="${!S.simple}">Engineer words</button></div></div>
    <div class="jm-wrap"><div class="jm" style="aspect-ratio:${W} / ${H}"><svg aria-hidden="true" viewBox="0 0 ${W} ${H}">${edges}</svg>${labels}${nodesHtml}</div></div>
    <div class="soft grid3" style="gap:18px;padding:20px">
      <div class="stack" style="gap:10px"><div style="display:flex;align-items:center;gap:12px"><span class="ic" style="width:44px;height:44px;border-radius:12px;display:flex;align-items:center;justify-content:center;background:${stint}"><svg aria-hidden="true" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="${sink}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="${ICON[sn.role] || ICON.system}"/></svg></span>
        <div><div style="font-size:18px;font-weight:700">${esc(sn.plain || sn.label)}</div><div class="dim" style="font-size:13px">Engineers call it <b style="color:#334155">${esc(sn.label)}</b></div></div></div>
        <p style="line-height:1.55">${esc(sn.what || sn.does || "")}</p></div>
      <div class="stack" style="gap:10px"><div class="eyebrow">${scene === "follow" ? "For this payment" : scene === "stopped" ? "What happened here" : S.live ? "Right now" : "Last thing it did"}</div><p style="line-height:1.55">${esc(nowText)}</p>
        <div style="display:flex;flex-wrap:wrap;gap:10px">${facts.map(([v, k]) => `<div style="flex:1 1 140px;padding:10px 12px;border-radius:12px;background:#fff;border:1px solid var(--line)"><div style="font-size:20px;font-weight:700">${esc(v)}</div><div class="dim" style="font-size:12px">${esc(k)}</div></div>`).join("")}</div></div></div>
    <div class="legend" style="font-size:13px"><span><span class="sw" style="background:#15803D;border-radius:5px"></span>Working</span><span><span class="sw" style="background:#B45309;border-radius:5px"></span>Busy</span><span><span class="sw" style="background:#B91C1C;border-radius:5px"></span>Stopped</span><span><span class="sw" style="background:#64748B;border-radius:5px"></span>Waiting its turn</span>${scene === "now" && info.running ? '<span><span class="sw" style="background:#4F46E5;border-radius:5px"></span>A payment on its way</span>' : ""}<span style="margin-left:auto">Click any box to see what it does</span></div>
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
function viewNow() {
  if (!S.run || !S.doc) return noRun();
  const i = runInfo();
  if (i.stopped) return viewStopped(i);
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
  const d = i.d;
  const lim = (S.meta.metrics || []).find((m) => m.limit);
  const limVals = lim ? metricValues(lim) : [];
  const L = lim ? S.meta.limits[lim.limit]?.value : null;
  const rules = rulesOfRun();
  const broken = rules.filter((r) => r.broken).length;
  return `
  <section class="card hero" aria-labelledby="story">
    <div class="grow stack" style="flex:1 1 560px;gap:14px">${pill}<h1 id="story">${esc(h1)}</h1><p class="lead">${lead}${i.running && i.left ? ` <b>${plural(i.left, "check")}</b> still to go.` : ""}</p>
      ${i.total ? `<div class="stack" style="gap:8px"><div class="bar"><span style="width:${pct(i.passed)};background:#16A34A"></span><span style="width:${pct(i.failed)};background:#DC2626"></span><span style="width:${pct(i.current ? 1 : 0)};background:#4F46E5"></span></div>
      <div class="legend"><span><span class="sw" style="background:#16A34A"></span><b style="color:#0F172A">${fmt(i.passed)}</b> passed</span><span><span class="sw" style="background:#DC2626"></span><b style="color:#0F172A">${fmt(i.failed)}</b> did not work</span>${!i.running && !i.dry && i.empty == null && i.total - i.passed - i.failed > 0 ? `<span><span class="sw" style="background:#D7DCE5"></span><b style="color:#0F172A">${fmt(i.total - i.passed - i.failed)}</b> did not run</span>` : ""}${i.running ? `<span><span class="sw" style="background:#4F46E5"></span><b style="color:#0F172A">${i.current ? 1 : 0}</b> running</span><span><span class="sw" style="background:#D7DCE5"></span><b style="color:#0F172A">${fmt(i.left)}</b> still to go</span>` : ""}</div></div>` : ""}</div>
    <div class="side">${i.running && cur ? '<a class="btn pri" href="#current">See this test’s steps</a>' : !i.running && !i.dry ? `<a class="btn pri" href="#/report?run=${encodeURIComponent(S.run)}">Open the report card</a>` : ""}
      <a class="btn" href="#/follow?run=${encodeURIComponent(S.run)}">Follow one payment</a>${i.running && S.meta.active === S.run ? (S.stopping === S.run ? '<button type="button" class="btn" disabled>Stopping… switching the system off</button>' : '<button type="button" class="btn" id="stop">Stop the test</button>') : ""}
      <p class="dim" style="font-size:13px;line-height:1.5">Is real money at risk? <b style="color:#0F172A">No.</b> This is a test lab: the bank and the shop are pretend, and so is the money.</p></div>
  </section>
  ${cur ? currentTest(i.current, cur, true) : !i.running && i.lastChosen ? currentTest(i.d.cases[i.lastChosen], scen(i.lastChosen), false) : ""}
  <section class="grid4" aria-label="Key numbers">
    ${kpi("Checks passed", fmt(i.passed), `of ${fmt(i.total)}`, i.failed ? `${plural(i.failed, "check")} did not work` : "None broken so far", i.failed ? "bad" : "ok")}
    ${kpi("Pretend payments", fmt(d.txns.size), "", `${fmt(paymentsSent())} reached the bank; each one followed from start to finish`, "")}
    ${lim ? kpi(lim.title, limVals.length ? fmt(limVals[limVals.length - 1]) : "—", L != null ? `of ${L} allowed` : "", limVals.length ? (Math.max(...limVals) > L ? `Went above the limit (${Math.max(...limVals)})` : `Never above the limit (most: ${Math.max(...limVals)})`) : "Not measured yet", limVals.length && Math.max(...limVals) > L ? "bad" : "ok") : ""}
    ${kpi("Safety rules kept", fmt(rules.length - broken), `of ${fmt(rules.length)}`, broken ? `${plural(broken, "rule")} broken` : d.oracle.some((e) => e.event === "oracle_clean") ? "The referee found nothing wrong" : "The referee checks after each round", broken ? "bad" : "ok")}
  </section>
  ${journeyMap("now")}
  <section class="row" aria-label="Diary">
    <div class="card" style="flex:2 1 560px"><h2 style="margin-bottom:6px">What just happened</h2>${diary(10)}</div>
    <div class="card stack" style="flex:1 1 320px"><h2>${i.running ? "Coming up next" : "In this run"}</h2>${i.running ? comingUp() : runFacts(i)}
      <details class="soft" style="margin-top:auto;padding:12px 14px"><summary>For engineers</summary><div class="mono" style="margin-top:8px;font-size:12px;line-height:1.6;color:#334155">run ${esc(S.run)} · ${esc(i.m.profile || "")}${i.m.preset ? ` · preset ${esc(i.m.preset.name)}` : ""}<br>commit ${esc((i.m.commit || "").slice(0, 10))} · seed ${esc(i.m.seed ?? "")}<br>${fmt(S.events.length)} trace events</div></details></div>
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
    <div class="side">${hint?.action === "cleanup" && S.clean.state !== "done" ? `<button type="button" class="btn pri" id="clean" ${S.clean.state === "running" ? "disabled" : ""}>${S.clean.state === "running" ? "Cleaning up…" : "Clean up"}</button><button type="button" class="btn" id="again" ${S.clean.state === "running" ? "disabled" : ""}>Start again</button>` : `<button type="button" class="btn pri" id="again">Start again</button>`}<a class="btn" href="#engineers">Show engineer details</a>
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
    S.clean.state = c.state;
    if (c.state === "running") pollClean(id);
    else { S.doc = await api(`/api/runs/${encodeURIComponent(id)}`).catch(() => S.doc); toast(c.state === "done" ? "All clean" : "The clean-up did not finish"); render(); }
  }, 2000);
}
async function startClean() {
  S.clean.ask = false; S.clean.err = null;
  try { const c = await api(`/api/runs/${encodeURIComponent(S.run)}/cleanup`, {}); S.clean.state = c.state; pollClean(S.run); }
  catch (e) { S.clean.err = e.message; S.clean.state = "failed"; }
  render();
}
function againBody() {
  const m = S.doc?.manifest || {}, f = m.filters || {};
  const split = (v) => (v ? String(v).split(",").map((x) => x.trim()).filter(Boolean) : undefined);
  const body = {profile: m.profile || undefined, suites: split(f.suite), scenarios: split(f.scenario), preset: m.preset?.name || undefined};
  return body.profile || body.suites || body.scenarios || body.preset ? body : null;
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
      <label style="display:flex;align-items:center;gap:8px;font-size:14px;color:#C7D2FE"><input type="checkbox" id="practice" ${st.practice ? "checked" : ""} style="width:18px;height:18px">Practice run: only show the plan</label></div></section>`;
}
function selectionCount(k) {
  if (!k) return 0;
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
  const body = {profile: k?.profile, suites: k?.suites, preset: S.start.day || undefined, sets: S.start.day ? S.start.sets : {}, dry_run: S.start.practice};
  try { const r = await api("/api/runs", body); toast(S.start.practice ? "Making the plan…" : "The test is starting…"); setTimeout(async () => { await loadRuns(); location.hash = `#/now?run=${encodeURIComponent(r.run)}`; }, 700); }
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
const VIEWS = {now: viewNow, start: viewStart, follow: viewFollow, report: viewReport};
function render(live = false) {
  if (!S.meta) return;
  if (live && document.activeElement && ["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName)) return;
  const y = window.scrollY;
  $("#nav").innerHTML = TABS.map(([k, t]) => `<a class="tab" href="#/${k}${S.run && k !== "start" ? `?run=${encodeURIComponent(S.run)}` : ""}" ${S.screen === k ? 'aria-current="page"' : ""}>${t}</a>`).join("");
  try { $("#view").innerHTML = VIEWS[S.screen](); } catch (e) { console.error(e); $("#view").innerHTML = `<div class="card err">This screen could not be drawn: ${esc(e.message)}</div>`; }
  if (live) window.scrollTo(0, y);
}
document.addEventListener("click", (ev) => {
  const t = ev.target.closest("[data-node],[data-words],[data-step],[data-kind],[data-day],#go,#stop,#clean,#clean-yes,#clean-no,#again");
  if (!t) return;
  if (t.dataset.node) { S.node = t.dataset.node; render(true); }
  else if (t.dataset.words) { S.simple = t.dataset.words === "simple"; render(true); }
  else if (t.dataset.step != null) { S.step = Number(t.dataset.step); render(true); }
  else if (t.dataset.kind) { S.start.kind = t.dataset.kind; render(true); }
  else if (t.dataset.day != null) { S.start.day = t.dataset.day; S.start.sets = {}; S.start.resolved = null; resolveDay(); render(true); }
  else if (t.id === "go") startRun();
  else if (t.id === "clean") { S.clean.ask = true; render(true); }
  else if (t.id === "clean-yes") startClean();
  else if (t.id === "clean-no") { S.clean.ask = false; render(true); }
  else if (t.id === "again") startAgain();
  else if (t.id === "stop") { S.stopping = S.run; render(true); api(`/api/runs/${encodeURIComponent(S.run)}/stop`, {}).then(() => toast("Stopping the test. The system is switched off again before it ends.")).catch((e) => toast(e.message)); }
});
document.addEventListener("change", (ev) => {
  const t = ev.target;
  if (t.id === "practice") { S.start.practice = t.checked; render(true); }
  else if (t.id === "txnpick") { S.follow.txn = t.value; S.node = null; render(true); }
  else if (t.id === "runpick") { location.hash = `#/${S.screen}?run=${encodeURIComponent(t.value)}`; }
  else if (t.dataset.param) {
    const k = t.dataset.param, base = S.start.resolved?.values?.[k];
    if (String(base) === t.value) delete S.start.sets[k]; else S.start.sets[k] = t.value;
    resolveDay();
  }
});
document.addEventListener("input", (ev) => {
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
  if (r.run && r.run !== S.run) await openRun(r.run); else render();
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
  const first = r.run || S.meta.active || S.runs[0]?.id;
  if (first) { await openRun(first); $("#runpick").value = first; } else render();
  setInterval(async () => { if (!S.live) { const n = S.runs.length; await loadRuns().catch(() => {}); if (S.runs.length !== n && S.runs[0]?.state === "running" && S.runs[0].id !== S.run) location.hash = `#/now?run=${encodeURIComponent(S.runs[0].id)}`; } }, 6000);
}
init();
