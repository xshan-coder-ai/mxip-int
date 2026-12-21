/* Classic engineer console (the first console; the plain-language one is harness/console/app.js): six screens over the console API (core/console.py). No dependencies, no build step.
   Everything target-specific (title, suites, topology, metrics, fault levels, parameters, limits) comes from
   /api/meta; runs are replayed from trace.jsonl or followed live over Server-Sent Events. */
"use strict";

const S = {
  meta: null, cat: null, presets: [], runs: [], run: null, runDoc: null,
  events: [], live: false, es: null, screen: "main",
  sel: new Set(), filt: {suites: new Set(), q: "", profile: "", env: "", impl: "all", cls: ""},
  setup: {preset: "P1", sets: {}, resolved: null, err: null},
  chaos: {level: "", picked: null}, life: {txn: null, q: "", t: null, playing: false, speed: 10},
  res: {status: "", q: ""}, rev: 0,
};

const SCREENS = [
  ["Run", [["main", "Overview", '<circle cx="5" cy="6" r="2"/><circle cx="19" cy="6" r="2"/><circle cx="12" cy="18" r="2"/><path d="M7 6h10M6 8l5 8M18 8l-5 8"/>'],
           ["stress", "Live monitor", '<path d="M3 12h4l3 7 4-14 3 7h4"/>']]],
  ["Configure", [["setup", "Stress setup", '<path d="M4 6h9M17 6h3M4 12h3M11 12h9M4 18h11M19 18h1"/><circle cx="15" cy="6" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="17" cy="18" r="2"/>'],
                 ["chaos", "Failure injection", '<path d="M13 3L4 14h7l-1 7 9-11h-7z"/>']]],
  ["Analyse", [["lifecycle", "Lifecycle", '<circle cx="6" cy="19" r="2"/><circle cx="18" cy="5" r="2"/><path d="M12 19h4.5a3.5 3.5 0 000-7h-9a3.5 3.5 0 010-7H12"/>'],
               ["results", "Results", '<path d="M9 11l3 3 8-8"/><path d="M20 12v6a2 2 0 01-2 2H6a2 2 0 01-2-2V6a2 2 0 012-2h9"/>']]],
];
const TITLES = Object.fromEntries(SCREENS.flatMap(([, xs]) => xs.map(([k, t]) => [k, t])));
const STATUS_BADGE = {passed: "b-ok", failed: "b-bad", flaky: "b-warn", "not-run": "b-dim", planned: "b-info", skipped: "b-dim"};
const VERDICT_BADGE = {PASS: "b-ok", FAIL: "b-bad", VOID: "b-warn"};
const PALETTE = ["#7C8CFF", "#3DD68C", "#F5B44A", "#5CC8FF", "#C792EA", "#FF6B6B", "#9AA4B2"];

/* ------------------------------------------------------------------ helpers */
const $ = (sel, root = document) => root.querySelector(sel);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const fmt = (n) => (n == null || Number.isNaN(n) ? "—" : Number(n).toLocaleString("en-US"));
const ms = (ev) => ev._ms ?? (ev._ms = Date.parse(ev.ts));
const badge = (txt, cls) => `<span class="badge ${cls}">${esc(txt)}</span>`;
const suiteLabel = (s) => { const v = (S.meta.suites || {})[s]; return (v && v.name) || v || s; };
const nodeOf = (comp) => (S.meta.components || {})[comp] || comp;
const dur = (s) => (s == null ? "—" : s < 60 ? `${s.toFixed(s < 10 ? 2 : 0)} s` : `${Math.floor(s / 60)} m ${Math.round(s % 60)} s`);

async function api(path, opts = {}) {
  const init = {headers: {}};
  if (opts.body !== undefined) {
    init.method = "POST";
    init.headers["Content-Type"] = "application/json";
    init.headers["X-Harness-Token"] = S.meta.token;
    init.body = JSON.stringify(opts.body);
  }
  const r = await fetch(path, init);
  const data = await r.json().catch(() => ({error: `HTTP ${r.status}`}));
  if (!r.ok && !opts.soft) throw new Error(data.error || `HTTP ${r.status}`);
  return data;
}

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.style.display = "block";
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.style.display = "none"), 4200);
}

function route() {
  const [p, q] = (location.hash.replace(/^#\/?/, "") || "main").split("?");
  const params = new URLSearchParams(q || "");
  return {screen: TITLES[p] ? p : "main", run: params.get("run"), txn: params.get("txn")};
}
function go(screen, extra = {}) {
  const p = new URLSearchParams();
  if (S.run) p.set("run", S.run);
  for (const [k, v] of Object.entries(extra)) if (v) p.set(k, v);
  location.hash = `#/${screen}?${p}`;
}

/* ------------------------------------------------------------------ derived data */
function derive() {
  if (derive._rev === S.rev && derive._run === S.run) return derive._d;
  const evs = S.events;
  const d = {byNode: {}, byKind: {}, txns: new Map(), faults: [], oracle: [], cases: [], groups: [], samples: {},
             t0: evs.length ? ms(evs[0]) : null, t1: evs.length ? ms(evs[evs.length - 1]) : null, runStarted: null, runFinished: null};
  for (const ev of evs) {
    const n = nodeOf(ev.component);
    d.byNode[n] = (d.byNode[n] || 0) + 1;
    d.byKind[ev.kind] = (d.byKind[ev.kind] || 0) + 1;
    if (ev.txn) {
      let t = d.txns.get(ev.txn);
      if (!t) d.txns.set(ev.txn, (t = {txn: ev.txn, e2e: ev.e2e, events: [], scenario: null, state: null}));
      t.events.push(ev);
      if (ev.state) t.state = ev.state;
      if (ev.scenario) t.scenario = ev.scenario;
    }
    if (ev.kind === "fault") d.faults.push(ev);
    if (ev.kind === "oracle") d.oracle.push(ev);
    if (ev.kind === "sample") (d.samples[ev.event] = d.samples[ev.event] || []).push(ev);
    if (ev.event === "case_started" || /^case_(passed|failed|flaky)$/.test(ev.event)) d.cases.push(ev);
    if (ev.event === "group_started" || ev.event === "group_finished") d.groups.push(ev);
    if (ev.event === "run_started") d.runStarted = ev;
    if (ev.event === "run_finished") d.runFinished = ev;
  }
  derive._rev = S.rev; derive._run = S.run; derive._d = d;
  return d;
}

function runState() {
  const m = S.runDoc?.manifest || {};
  const d = derive();
  const plan = (m.plan || []).flatMap((p) => p.groups.map((g) => `${p.stack}/${g.group}`));
  const done = new Set([...d.groups.filter((e) => e.event === "group_finished"),
                        ...d.oracle.filter((e) => /^oracle_(clean|failed)$/.test(e.event))].map((e) => `${e.stack}/${e.group}`));
  const started = d.groups.filter((e) => e.event === "group_started");
  const lastCase = [...d.cases].reverse().find((e) => e.event === "case_started");
  const verdict = m.verdict || d.runFinished?.detail?.verdict;
  return {m, plan, done: done.size, current: started.length ? started[started.length - 1] : null, lastCase,
          verdict, running: S.live || m.state === "running", dry: S.runDoc && !S.runDoc.results && !S.live && m.state !== "running"};
}

function scenarioById(id) { return (S.cat?.scenarios || []).find((s) => s.id === id); }

/* ------------------------------------------------------------------ loading */
async function loadRuns() {
  S.runs = await api("/api/runs");
  const pick = $("#runpick");
  const opts = S.runs.map((r) => `<option value="${esc(r.id)}">${esc(r.id)} · ${esc(r.state === "running" ? "running" : r.verdict || (r.dry_run ? "plan" : r.state))}</option>`);
  pick.innerHTML = opts.length ? opts.join("") : '<option value="">no runs yet</option>';
  if (S.run) pick.value = S.run;
}

async function openRun(id) {
  if (S.es) { S.es.close(); S.es = null; }
  S.run = id || null; S.events = []; S.runDoc = null; S.live = false; S.rev++;
  S.life = {...S.life, txn: null, t: null, playing: false};
  if (!id) return render();
  S.runDoc = await api(`/api/runs/${encodeURIComponent(id)}`, {soft: true});
  if (S.runDoc.error) { S.runDoc = null; toast(`Run ${id} not found`); return render(); }
  const running = S.runDoc.live || S.runDoc.manifest?.state === "running";
  if (running) {
    S.live = true;
    follow(id);
  } else {
    const tr = await api(`/api/runs/${encodeURIComponent(id)}/trace`, {soft: true});
    S.events = (tr.events || []).sort((a, b) => ms(a) - ms(b));
    if (tr.truncated) toast("Showing the first 50,000 trace events");
  }
  S.rev++;
  render();
}

function follow(id) {
  const es = new EventSource(`/api/runs/${encodeURIComponent(id)}/events`);
  S.es = es;
  let pending = false;
  es.addEventListener("trace", (e) => {
    try { S.events.push(JSON.parse(e.data)); } catch (_) { return; }
    S.rev++;
    if (!pending) { pending = true; setTimeout(() => { pending = false; renderLive(); }, 400); }
  });
  es.addEventListener("end", async () => {
    es.close(); S.es = null; S.live = false;
    toast(`Run ${id} finished`);
    await loadRuns();
    await openRun(id);
  });
  es.onerror = () => { /* the browser reconnects on its own */ };
}

function renderLive() {
  if (["main", "stress", "lifecycle", "chaos"].includes(S.screen)) render(true);
  renderRunCard();
}

/* ------------------------------------------------------------------ chrome */
function renderNav() {
  $("#nav").innerHTML = SCREENS.map(([h, xs]) => `<div class="navh">${h}</div>` + xs.map(([k, t, icon]) =>
    `<a class="nv" href="#/${k}${S.run ? `?run=${encodeURIComponent(S.run)}` : ""}" ${S.screen === k ? 'aria-current="page"' : ""}>` +
    `<svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${icon}</svg>${t}</a>`).join("")).join("");
  $("#crumb-screen").textContent = TITLES[S.screen];
  $("#topact").innerHTML = (S.live ? `<span class="badge b-ok"><svg class="pulse" width="8" height="8"><circle cx="4" cy="4" r="4" fill="#3DD68C"/></svg>Live</span>` : "") +
    `<button class="btn" id="refresh" type="button">Refresh</button><a class="btn pri" href="#/setup">New run</a>`;
  $("#refresh").onclick = async () => { await loadRuns(); await openRun(S.run); };
}

function renderRunCard() {
  const el = $("#runcard");
  if (!S.run || !S.runDoc) { el.innerHTML = '<div class="dim">No run selected</div>'; return; }
  const st = runState();
  const pct = st.plan.length ? Math.round((100 * st.done) / st.plan.length) : (st.verdict ? 100 : 0);
  const head = st.running ? `<svg class="pulse" width="8" height="8"><circle cx="4" cy="4" r="4" fill="#3DD68C"/></svg> Run in progress`
    : st.verdict ? `Run finished · ${badge(st.verdict, VERDICT_BADGE[st.verdict] || "b-dim")}` : st.dry ? "Dry run (plan only)" : "Run";
  const now = st.lastCase ? `${st.lastCase.scenario || ""} · ${st.lastCase.case || ""}` : st.current ? `group ${st.current.group}` : "";
  el.innerHTML = `<div class="muted" style="display:flex;gap:8px;align-items:center">${head}</div>
    <div class="mono" style="margin-top:6px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(now || S.run)}</div>
    <div class="bar" style="margin-top:8px"><span style="width:${pct}%;background:var(--accent)"></span></div>
    <div class="dim" style="margin-top:6px">${st.done} / ${st.plan.length} groups · ${fmt(S.events.length)} events</div>`;
}

/* ------------------------------------------------------------------ charts */
function lineChart(series, {w = 560, h = 200, limit = null, unit = "", t0 = null, t1 = null} = {}) {
  const pts = series.flatMap((s) => s.points);
  if (!pts.length) return '<div class="empty">No samples in this run</div>';
  const x0 = t0 ?? Math.min(...pts.map((p) => p[0])), x1 = Math.max(t1 ?? 0, ...pts.map((p) => p[0]), x0 + 1);
  const ymax = Math.max(1, ...pts.map((p) => p[1]), limit ?? 0) * 1.1;
  const L = 40, R = 8, T = 8, B = 20, iw = w - L - R, ih = h - T - B;
  const X = (t) => L + ((t - x0) / (x1 - x0)) * iw, Y = (v) => T + ih - (v / ymax) * ih;
  let out = `<svg class="chart" viewBox="0 0 ${w} ${h}" role="img" aria-label="chart">`;
  for (let i = 0; i <= 4; i++) {
    const v = (ymax / 4) * i;
    out += `<line class="ax" x1="${L}" x2="${w - R}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${L - 6}" y="${Y(v) + 3}" text-anchor="end">${fmt(Math.round(v))}</text>`;
  }
  for (let i = 0; i <= 4; i++) {
    const t = x0 + ((x1 - x0) / 4) * i;
    const s = (t - x0) / 1000;
    out += `<text x="${X(t)}" y="${h - 5}" text-anchor="${i === 0 ? "start" : i === 4 ? "end" : "middle"}">${s >= 60 ? `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}` : `${Math.round(s)} s`}</text>`;
  }
  if (limit != null) out += `<line x1="${L}" x2="${w - R}" y1="${Y(limit)}" y2="${Y(limit)}" stroke="#FF6B6B" stroke-dasharray="5 4"/><text x="${w - R}" y="${Y(limit) - 4}" text-anchor="end" fill="#FF6B6B">limit ${limit}</text>`;
  series.forEach((s, i) => {
    const c = s.color || PALETTE[i % PALETTE.length];
    const d = s.points.map((p, j) => `${j ? "L" : "M"}${X(p[0]).toFixed(1)} ${Y(p[1]).toFixed(1)}`).join("");
    out += `<path d="${d}" fill="none" stroke="${c}" stroke-width="1.8"/>`;
    if (limit != null) s.points.filter((p) => p[1] > limit).forEach((p) => (out += `<circle cx="${X(p[0])}" cy="${Y(p[1])}" r="3" fill="#FF6B6B"/>`));
  });
  return out + "</svg>" + (series.length > 1 || unit ? `<div class="legend">${series.map((s, i) => `<span><i style="background:${s.color || PALETTE[i % PALETTE.length]}"></i>${esc(s.name)}</span>`).join("")}${unit ? `<span class="dim">${esc(unit)}</span>` : ""}</div>` : "");
}

function bucketRate(evs, filter, bucketMs, t0, t1) {
  const n = Math.max(1, Math.ceil((t1 - t0) / bucketMs));
  const counts = new Array(n).fill(0);
  for (const e of evs) if (filter(e)) counts[Math.min(n - 1, Math.floor((ms(e) - t0) / bucketMs))]++;
  return counts.map((c, i) => [t0 + i * bucketMs, c / (bucketMs / 1000)]);
}

function metricSeries(m) {
  const evs = (derive().samples[m.event] || []);
  const groups = {};
  for (const e of evs) {
    const det = e.detail || {};
    const v = Number(det[m.field]);
    if (Number.isNaN(v)) continue;
    const key = m.series ? String(det[m.series] ?? "?") : m.title;
    (groups[key] = groups[key] || []).push([ms(e), v]);
  }
  return Object.entries(groups).sort((a, b) => b[1].length - a[1].length).slice(0, 7).map(([name, points]) => ({name, points}));
}

/* ------------------------------------------------------------------ topology */
function shortestPath(from, to) {
  const edges = S.meta.topology.edges || [];
  const adj = {};
  edges.forEach((e, i) => { (adj[e.from] = adj[e.from] || []).push([e.to, i]); (adj[e.to] = adj[e.to] || []).push([e.from, i]); });
  const prev = {[from]: null}, q = [from];
  while (q.length) {
    const n = q.shift();
    if (n === to) break;
    for (const [m, i] of adj[n] || []) if (!(m in prev)) { prev[m] = [n, i]; q.push(m); }
  }
  if (!(to in prev)) return [];
  const out = [];
  for (let n = to; prev[n]; n = prev[n][0]) out.push(prev[n][1]);
  return out;
}

function topology(evs, {stats = {}, height = 360} = {}) {
  const t = S.meta.topology;
  if (!t.nodes?.length) return '<div class="empty">This target declares no topology (console.topology in target.yaml)</div>';
  const xs = t.nodes.map((n) => n.x), ys = t.nodes.map((n) => n.y);
  const cols = Math.max(...xs) + 1, rows = Math.max(...ys) + 1;
  const W = 1000, H = Math.max(height, rows * 92), nw = 150, nh = 52;
  const px = (n) => 20 + (n.x * (W - nw - 40)) / Math.max(1, cols - 1), py = (n) => 16 + (n.y * (H - nh - 32)) / Math.max(1, rows - 1);
  const byId = Object.fromEntries(t.nodes.map((n) => [n.id, n]));
  const hotNodes = new Set(), hotEdges = new Set(), faultNodes = new Set(), faultEdges = new Set();
  for (const ev of evs) {
    const n = nodeOf(ev.component);
    if (byId[n]) hotNodes.add(n);
    const a = ev.from && nodeOf(ev.from), b = ev.to && nodeOf(ev.to);
    const path = a && b && byId[a] && byId[b] ? shortestPath(a, b) : [];
    path.forEach((i) => (ev.kind === "fault" ? faultEdges : hotEdges).add(i));
    if (ev.kind === "fault") { if (byId[n]) faultNodes.add(n); if (b && byId[b]) faultNodes.add(b); }
  }
  let svg = `<svg class="topo" viewBox="0 0 ${W} ${H}" role="img" aria-label="System topology">`;
  (t.edges || []).forEach((e, i) => {
    const a = byId[e.from], b = byId[e.to];
    if (!a || !b) return;
    let x1, y1, x2, y2, d;
    if (a.x !== b.x) {                         // side to side, a horizontal S-curve
      const l = a.x < b.x ? [a, b] : [b, a];
      x1 = px(l[0]) + nw; y1 = py(l[0]) + nh / 2; x2 = px(l[1]); y2 = py(l[1]) + nh / 2;
      d = `M${x1} ${y1} C${(x1 + x2) / 2} ${y1} ${(x1 + x2) / 2} ${y2} ${x2} ${y2}`;
    } else {                                   // same column: bottom to top
      const u = a.y < b.y ? [a, b] : [b, a];
      x1 = px(u[0]) + nw / 2; y1 = py(u[0]) + nh; x2 = px(u[1]) + nw / 2; y2 = py(u[1]);
      d = `M${x1} ${y1} L${x2} ${y2}`;
    }
    const cls = faultEdges.has(i) ? "edge hot faulty" : hotEdges.has(i) ? "edge hot" : "edge";
    svg += `<path class="${cls}" d="${d}"/>`;
    if (e.label) svg += `<text class="elabel" x="${(x1 + x2) / 2}" y="${(y1 + y2) / 2 - 5}" text-anchor="middle">${esc(e.label)}</text>`;
  });
  for (const n of t.nodes) {
    const cls = ["node", n.role === "mock" ? "mock" : "", hotNodes.has(n.id) ? "hot" : "", faultNodes.has(n.id) || n.role === "fault" && faultNodes.size ? "fault" : ""].join(" ");
    const s = stats[n.id];
    svg += `<g class="${cls}" transform="translate(${px(n)},${py(n)})"><rect width="${nw}" height="${nh}" rx="9"/>
      <text x="12" y="21">${esc(n.label)}</text><text class="s" x="12" y="39">${esc(s ?? n.role ?? "")}</text></g>`;
  }
  return svg + "</svg>";
}

function nodeStats(evs) {
  const out = {};
  for (const ev of evs) {
    const n = nodeOf(ev.component);
    out[n] = (out[n] || 0) + 1;
  }
  return Object.fromEntries(Object.entries(out).map(([k, v]) => [k, `${fmt(v)} events`]));
}

function eventLine(ev, t0) {
  const rel = t0 != null ? ((ms(ev) - t0) / 1000).toFixed(3) : ev.ts.slice(11, 23);
  const what = [ev.event, ev.txn && `txn ${ev.txn}`, ev.state && `→ ${ev.state}`, ev.scenario && `· ${ev.scenario}`,
                ev.detail && ev.kind !== "sample" ? Object.entries(ev.detail).slice(0, 3).map(([k, v]) => `${k}=${typeof v === "object" ? JSON.stringify(v).slice(0, 40) : v}`).join(" ") : ""]
    .filter(Boolean).join(" ");
  return `<div><span class="dim">${esc(rel)}</span><span class="c">${esc(ev.component)}</span><span>${esc(what)}</span></div>`;
}

/* ------------------------------------------------------------------ screens */
function noRun() {
  return `<div class="card"><div class="empty">No run selected. Start one from <a href="#/setup">Stress setup</a>, or run
    <span class="mono">./harness/run.sh --watch --profile ci</span>; any report directory under
    <span class="mono">${esc(S.meta.reports)}</span> appears in the run list.</div></div>`;
}

function viewMain() {
  if (!S.runDoc) return noRun() + recentRuns();
  const st = runState(), d = derive(), m = st.m;
  const results = S.runDoc.results || [];
  const count = (k) => results.filter((r) => r.status === k).length;
  const sel = (m.selected || []).length;
  const header = st.running ? badge("Running", "b-ok") : st.verdict ? badge(st.verdict, VERDICT_BADGE[st.verdict]) : badge(st.dry ? "Plan" : m.state || "—", "b-dim");
  const sc = st.lastCase && scenarioById(st.lastCase.scenario);
  const now = st.running
    ? `<div class="sub">Now running <b class="mono">${esc(st.lastCase?.scenario || st.current?.group || "setup")}</b>${sc ? ` · ${esc(sc.title)}` : ""} · group ${st.done + 1} of ${st.plan.length}</div>`
    : `<div class="sub">${esc(m.profile ? `profile ${m.profile}` : "")} ${m.preset ? `· preset ${esc(m.preset.name)}` : ""} · ${sel} scenarios · commit <span class="mono">${esc((m.commit || "").slice(0, 10))}</span> · seed ${esc(m.seed ?? "—")}${m.empty ? ` · ${esc(m.empty)}` : ""}</div>`;
  const suites = {};
  for (const id of m.selected || []) {
    const s = scenarioById(id);
    if (!s) continue;
    const r = results.find((x) => x.id === id);
    const o = (suites[s.suite] = suites[s.suite] || {n: 0, passed: 0, failed: 0, planned: 0});
    o.n++;
    if (r) o[r.status === "flaky" ? "passed" : r.status] = (o[r.status === "flaky" ? "passed" : r.status] || 0) + 1;
    else if (d.cases.some((e) => e.scenario === id && e.event === "case_passed")) o.passed++;
    else if (d.cases.some((e) => e.scenario === id && e.event === "case_failed")) o.failed++;
  }
  const lim = (S.meta.metrics || []).find((x) => x.limit);
  let limTile = "";
  if (lim) {
    const pts = metricSeries(lim).flatMap((s) => s.points.map((p) => p[1]));
    const L = S.meta.limits[lim.limit]?.value;
    const mx = pts.length ? Math.max(...pts) : null;
    limTile = kpi(lim.title, pts.length ? pts[pts.length - 1] : "—", `/ ${lim.limit} ${L ?? ""}`, mx == null ? "no samples" : `max ${mx}${L != null && mx > L ? " · above the limit" : ""}`, L != null && mx > L ? "var(--bad)" : null);
  }
  const breakEvents = d.oracle.filter((e) => e.event === "break").length;
  const breaks = breakEvents || Object.values(S.runDoc.oracle?.breaks_by_check || {}).reduce((n, xs) => n + xs.length, 0);
  const recent = S.events.filter((e) => e.kind !== "sample").slice(-60).reverse();
  const windowEvs = S.live ? S.events.filter((e) => ms(e) > Date.now() - 10000) : S.events;
  return `
  <div class="card"><div class="card-h"><h1>Run <span class="mono">${esc(S.run)}</span></h1>${header}
    <div class="r">${st.running ? `<button class="btn danger" id="stop" type="button">Stop run</button>` : ""}<a class="btn" href="#/results?run=${encodeURIComponent(S.run)}">Results</a></div></div>${now}
    <div class="g4" style="margin-top:14px">${Object.entries(suites).map(([k, o]) => `<div><div style="display:flex;font-size:12px"><span class="muted">${esc(suiteLabel(k))}</span><span class="dim" style="margin-left:auto">${o.passed}/${o.n}</span></div>
      <div class="bar" style="margin-top:6px"><span style="width:${(100 * o.passed) / o.n}%;background:var(--ok)"></span><span style="width:${(100 * (o.failed || 0)) / o.n}%;background:var(--bad)"></span><span style="width:${(100 * (o.planned || 0)) / o.n}%;background:#2B3A52"></span></div></div>`).join("") || '<div class="dim">No scenarios selected</div>'}</div></div>
  <div class="g4">
    ${kpi("Passed", S.runDoc.results ? count("passed") + count("flaky") : d.cases.filter((e) => e.event === "case_passed").length, `/ ${sel}`, `${count("failed") || d.cases.filter((e) => e.event === "case_failed").length} failed · ${count("planned")} planned`, count("failed") ? "var(--bad)" : null)}
    ${kpi("Trace events", fmt(S.events.length), "", Object.entries(d.byKind).map(([k, v]) => `${k} ${fmt(v)}`).join(" · ") || "none yet")}
    ${limTile}
    ${kpi("Oracle", breaks ? breaks : "clean", breaks ? "breaks" : "", `${d.oracle.filter((e) => /oracle_(clean|failed)/.test(e.event)).length} oracle runs`, breaks ? "var(--bad)" : "var(--ok)")}
  </div>
  <div class="card"><div class="card-h"><h2>Live topology</h2><span class="dim" style="font-size:12px">${S.live ? "lines light up for traffic in the last 10 s" : "whole run: every hop that carried an event"}</span>
    <div class="r legend"><span><i style="background:var(--accent)"></i>traffic</span><span><i style="background:var(--bad)"></i>fault</span><span><i style="background:#2A3442"></i>idle</span></div></div>
    ${topology(windowEvs, {stats: nodeStats(S.events)})}</div>
  <div class="g2">
    <div class="card"><div class="card-h"><h2>Event stream</h2><span class="dim mono" style="font-size:12px">${S.live ? "live.jsonl" : "trace.jsonl"} · samples hidden</span></div>
      <div class="stream">${recent.map((e) => eventLine(e, d.t0)).join("") || '<div class="empty" style="display:block">No events yet</div>'}</div></div>
    <div class="card"><div class="card-h"><h2>Faults in this run</h2><a class="r" href="#/chaos?run=${encodeURIComponent(S.run)}">Failure injection</a></div>${faultList(d)}</div>
  </div>${sourcesCard()}${recentRuns()}`;
}

function kpi(k, v, small, note, color) {
  return `<div class="card kpi"><div class="k">${esc(k)}</div><div class="v" ${color ? `style="color:${color}"` : ""}>${esc(v)}<small>${esc(small || "")}</small></div><div class="n">${esc(note || "")}</div></div>`;
}

function sourceStatus() {
  /* Per trace source: events so far and the last read error. Finished runs: the manifest's trace stats; live runs:
     events counted by source and source_error events. A source that cannot be read never fails the run, so the
     console says so instead of showing an empty panel as "nothing happened". */
  const stats = S.runDoc?.manifest?.trace?.sources || {};
  const counts = {}, errors = {}, ok = {};
  for (const e of S.events) {
    counts[e.source] = (counts[e.source] || 0) + 1;
    if (e.event === "source_error" && e.detail?.source) { errors[e.detail.source] = e.detail.error; ok[e.detail.source] = false; }
    if (e.event === "source_ok" && e.detail?.source) ok[e.detail.source] = true;
  }
  return (S.meta.sources || []).map((src) => {
    const st = stats[src.name];
    const n = st ? st.events : counts[src.name] || 0;
    // the latest read decides: an error from while the stack was starting is history once a read succeeds
    const readable = st ? st.last === "ok" || (st.reads > 0 && st.last == null) : ok[src.name] === true;
    const err = st ? (st.errors || [])[(st.errors || []).length - 1] : errors[src.name];
    return {...src, events: n, readable, error: n || readable ? null : err || null, recovered: !n && readable && !!err};
  });
}

function sourcesCard() {
  const rows = sourceStatus();
  if (!rows.length) return "";
  const bad = rows.filter((r) => r.error && !r.optional).length;  // only sources whose latest read failed
  return `<div class="card flush"><div class="card-h"><h2>Trace sources</h2>${bad ? badge(`${bad} not readable`, "b-warn") : badge("all read", "b-ok")}
    <span class="r dim" style="font-size:12px">${S.live ? "checkpoint sources fill in at each oracle checkpoint; live ones every few seconds" : "what this run's trace could read"}</span></div>
    <table class="t"><thead><tr><th>Source</th><th>Read</th><th>Events</th><th>Status</th></tr></thead><tbody>${rows.map((r) =>
      `<tr><td class="mono">${esc(r.name)}</td><td class="dim">${esc(r.when)}${r.live ? " + live" : ""}${r.optional ? " · optional" : ""}</td><td>${fmt(r.events)}</td>
       <td>${r.events ? badge("ok", "b-ok") : r.readable ? `${badge("readable, no records yet", "b-dim")}${r.recovered ? ' <span class="dim" style="font-size:12px">failed while the stack was starting</span>' : ""}`
         : r.error ? `${badge(r.optional ? "absent" : S.live ? "not readable yet" : "not readable", r.optional ? "b-dim" : "b-warn")} <span class="dim" style="font-size:12px">${esc(String(r.error).slice(0, 120))}</span>` : badge(S.live ? "waiting" : "no events", "b-dim")}</td></tr>`).join("")}</tbody></table></div>`;
}

function faultList(d) {
  const fsrc = sourceStatus().find((r) => r.kind === "fault");
  if (!d.faults.length && fsrc?.error) return `<div class="empty">The fault source could not be read, so faults in this run are unknown: <span class="mono">${esc(String(fsrc.error).slice(0, 120))}</span></div>`;
  if (!d.faults.length) return '<div class="empty">No fault events captured (fault proxy changes, mock modes)</div>';
  return `<table class="t"><thead><tr><th>t+</th><th>Where</th><th>Change</th><th>Scenario</th></tr></thead><tbody>${d.faults.slice(-12).map((f) =>
    `<tr><td class="mono">${((ms(f) - d.t0) / 1000).toFixed(1)}</td><td>${esc(f.to || f.component)}</td><td>${esc(f.event)}${f.detail?.toxics ? ` <span class="dim">${esc(JSON.stringify(f.detail.toxics).slice(0, 80))}</span>` : ""}</td><td class="mono">${esc(f.scenario || "—")}</td></tr>`).join("")}</tbody></table>`;
}

function recentRuns() {
  if (!S.runs.length) return "";
  return `<div class="card flush"><div class="card-h"><h2>Runs</h2><span class="dim" style="font-size:12px">${esc(S.meta.reports)}</span></div>
  <div class="scroll" style="max-height:300px"><table class="t"><thead><tr><th>Run</th><th>State</th><th>Profile / preset</th><th>Scenarios</th><th>Started</th></tr></thead><tbody>
  ${S.runs.slice(0, 40).map((r) => `<tr><td><a class="mono" href="#/main?run=${encodeURIComponent(r.id)}">${esc(r.id)}</a></td>
    <td>${r.state === "running" ? badge("running", "b-ok") : r.verdict ? badge(r.verdict, VERDICT_BADGE[r.verdict] || "b-dim") : badge(r.dry_run ? "plan" : r.state, "b-dim")}</td>
    <td>${esc([r.profile, r.preset].filter(Boolean).join(" · ") || "—")}</td><td>${r.selected}</td><td class="dim">${esc((r.started || "").replace("T", " ").slice(0, 19))}</td></tr>`).join("")}</tbody></table></div></div>`;
}

function viewStress() {
  if (!S.runDoc) return noRun();
  const d = derive(), m = S.runDoc.manifest || {};
  const p = m.preset;
  const t0 = d.t0, t1 = d.t1;
  const rows = p ? Object.entries(p.values).filter(([k]) => p.origins[k] !== "default") : [];
  const rate = t0 != null ? [
    {name: "calls/s", points: bucketRate(S.events, (e) => e.kind === "call", 5000, t0, t1), color: PALETTE[0]},
    {name: "state changes/s", points: bucketRate(S.events, (e) => e.kind === "state", 5000, t0, t1), color: PALETTE[1]},
  ] : [];
  const comps = {};
  for (const e of S.events) if (e.kind === "call") { const k = `${e.from || "?"} → ${e.to || e.component}`; comps[k] = comps[k] || {n: 0, events: {}}; comps[k].n++; comps[k].events[e.event] = (comps[k].events[e.event] || 0) + 1; }
  const metrics = (S.meta.metrics || []).map((mt) => {
    const series = metricSeries(mt);
    const L = mt.limit ? S.meta.limits[mt.limit]?.value : null;
    const vals = series.flatMap((s) => s.points.map((x) => x[1]));
    const breaches = L != null ? vals.filter((v) => v > L).length : 0;
    return `<div class="card"><div class="card-h"><h2>${esc(mt.title)}</h2>${mt.limit ? `<span class="dim" style="font-size:12px">fails above ${esc(mt.limit)} = ${esc(L)}</span>` : ""}
      <div class="r">${vals.length ? (breaches ? badge(`${breaches} samples above the limit · max ${Math.max(...vals)}`, "b-bad") : badge(`max ${Math.max(...vals)}`, "b-dim")) : ""}</div></div>
      ${lineChart(series, {limit: L, unit: mt.unit, t0, t1})}</div>`;
  }).join("");
  const oracleRuns = d.oracle.filter((e) => /oracle_(clean|failed)/.test(e.event));
  const breaks = d.oracle.filter((e) => e.event === "break");
  return `
  <div class="card"><div class="card-h"><h1>Live stress monitor</h1>${breaks.length ? badge("Invariant break", "b-bad") : ""}</div>
    <div class="sub">${p ? `Preset <b>${esc(p.name)}</b>${p.base && p.base !== p.name ? ` (base ${esc(p.base)})` : ""} · ${rows.length} values differ from the defaults` : "No preset on this run: drivers used their own defaults"} · ${t0 != null ? `${dur((t1 - t0) / 1000)} of trace` : "no events yet"}</div>
    ${rows.length ? `<table class="t" style="margin-top:12px"><thead><tr><th>Parameter</th><th>Value</th><th>Origin</th></tr></thead><tbody>${rows.map(([k, v]) =>
      `<tr><td class="mono">${esc(k)}</td><td>${esc(v)} <span class="dim">${esc(S.meta.parameters[k]?.unit || "")}</span></td><td><span class="origin o-${originCls(p.origins[k])}"></span> ${esc(p.origins[k])}</td></tr>`).join("")}</tbody></table>` : ""}
    ${p?.env ? `<details style="margin-top:10px"><summary class="muted" style="cursor:pointer;font-size:12px">Driver environment</summary><pre class="code">${esc(Object.entries(p.env).map(([k, v]) => `${k}=${v}`).join("\n"))}</pre></details>` : ""}</div>
  <div class="card"><div class="card-h"><h2>Traffic seen by the mocks and the ledger</h2><span class="dim" style="font-size:12px">5 s buckets</span></div>${lineChart(rate, {t0, t1, w: 1240, h: 240})}</div>
  <div class="g2">${metrics || '<div class="card"><div class="empty">This target declares no metrics (console.metrics)</div></div>'}</div>
  <div class="g2">
    <div class="card flush"><div class="card-h"><h2>Calls by hop</h2></div><table class="t"><thead><tr><th>Hop</th><th>Calls</th><th>Operations</th></tr></thead><tbody>
      ${Object.entries(comps).sort((a, b) => b[1].n - a[1].n).map(([k, v]) => `<tr><td class="mono">${esc(k)}</td><td>${fmt(v.n)}</td><td class="dim">${esc(Object.entries(v.events).map(([e, n]) => `${e} ${n}`).join(" · "))}</td></tr>`).join("") || '<tr><td colspan="3" class="dim">No calls captured</td></tr>'}</tbody></table></div>
    <div class="card"><div class="card-h"><h2>Pass criteria</h2></div>
      <div class="sub" style="margin-top:0">One invariant break fails the run and is never waived; nothing here can lower a check or a limit.</div>
      <table class="t" style="margin-top:10px"><tbody>
        <tr><td>${oracleRuns.length && !breaks.length ? "✓" : breaks.length ? "✗" : "…"}</td><td>Oracle clean on every run (${oracleRuns.length} so far)</td></tr>
        ${(S.meta.metrics || []).filter((x) => x.limit).map((x) => { const vals = metricSeries(x).flatMap((s) => s.points.map((q) => q[1])); const L = S.meta.limits[x.limit]?.value; const ok = vals.every((v) => v <= L);
          return `<tr><td>${vals.length ? (ok ? "✓" : "✗") : "…"}</td><td>${esc(x.title)} never above ${esc(x.limit)} = ${esc(L)}</td></tr>`; }).join("")}
        ${breaks.map((b) => `<tr><td class="err">✗</td><td>${esc(b.detail?.check || "")} ${esc(b.detail?.text || "")}</td></tr>`).join("")}
      </tbody></table></div>
  </div>`;
}
const originCls = (o) => (o || "default").split(":")[0];

/* ---------------------------- setup */
function viewSetup() {
  const P = S.meta.parameters, st = S.setup;
  const builtins = S.presets.filter((p) => p.builtin), mine = S.presets.filter((p) => !p.builtin);
  const r = st.resolved;
  const groups = {};
  for (const [k, spec] of Object.entries(P)) (groups[spec.group || "other"] = groups[spec.group || "other"] || []).push([k, spec]);
  const field = ([k, spec]) => {
    const v = st.sets[k] ?? r?.values?.[k] ?? spec.default;
    const origin = st.sets[k] !== undefined ? "set" : r?.origins?.[k] || "default";
    const input = spec.options
      ? `<select class="in" data-k="${esc(k)}" id="f-${esc(k)}">${spec.options.map((o) => `<option ${String(o) === String(v) ? "selected" : ""}>${esc(o)}</option>`).join("")}</select>`
      : spec.type === "bool" ? `<select class="in" data-k="${esc(k)}" id="f-${esc(k)}"><option ${v ? "selected" : ""}>true</option><option ${!v ? "selected" : ""}>false</option></select>`
      : `<input type="${spec.type === "str" ? "text" : "number"}" data-k="${esc(k)}" id="f-${esc(k)}" value="${esc(v)}" ${spec.min != null ? `min="${spec.min}"` : ""} ${spec.max != null ? `max="${spec.max}"` : ""} step="${spec.type === "float" ? "any" : 1}">`;
    return `<div class="field ${origin === "set" ? "changed" : ""}"><label for="f-${esc(k)}"><span class="origin o-${originCls(origin)}" title="${esc(origin)}"></span><span class="mono">${esc(k)}</span>${spec.unit ? `<span class="dim">${esc(spec.unit)}</span>` : ""}</label>${input}
      <div class="hint">${esc(origin)}${spec.min != null ? ` · ${spec.min}–${spec.max}` : ""}${spec.help ? ` · ${esc(spec.help)}` : ""}</div></div>`;
  };
  const setArgs = Object.entries(st.sets).map(([k, v]) => `--set ${k}=${v}`).join(" ");
  const ids = [...S.sel];
  const cmd = `./harness/run.sh --watch${st.preset ? ` --preset "${st.preset}"` : ""}${setArgs ? " " + setArgs : ""}${ids.length ? ` --scenario ${ids.join(",")}` : ""}`;
  const yaml = r ? `name: <your name>\nbase: ${r.base}\noverrides:\n${Object.entries(r.values).filter(([k]) => r.origins[k] === "set" || r.origins[k]?.startsWith("preset")).map(([k, v]) => `  ${k}: ${v}`).join("\n") || "  {}"}` : "";
  return `
  <div class="card"><div class="card-h"><h1>Stress setup</h1><div class="r"><button class="btn" id="reset" type="button">Reset to preset</button></div></div>
    <div class="sub">Start from a preset, change any value by hand, and save the result as your own preset. Platform limits are inputs only: no preset or override can change them.</div></div>
  <div class="row">
    <div class="col" style="flex:0 1 280px">
      <div class="card"><div class="card-h"><h2>Built-in presets</h2><span class="r dim" style="font-size:12px">read-only</span></div>
        <div class="plist">${builtins.map((p) => presetItem(p)).join("")}</div></div>
      <div class="card"><div class="card-h"><h2>My presets</h2></div>
        <div class="plist">${mine.map((p) => presetItem(p)).join("") || '<div class="dim" style="font-size:12px">None saved yet</div>'}</div></div>
    </div>
    <div class="col grow">
      <div class="card"><div class="card-h"><h2>Active preset · ${esc(r?.name || st.preset || "defaults")}</h2>${Object.keys(st.sets).length ? badge(`modified · ${Object.keys(st.sets).length}`, "b-warn") : ""}
        <div class="r legend"><span><span class="origin o-default"></span> default</span><span><span class="origin o-base"></span> built-in</span><span><span class="origin o-preset"></span> saved preset</span><span><span class="origin o-set"></span> --set</span></div></div>
        ${st.err ? `<div class="err" role="alert">${esc(st.err)}</div>` : ""}
        ${Object.entries(groups).map(([g, fs]) => `<h3 style="margin:14px 0 8px;text-transform:capitalize">${esc(g)}</h3><div class="form">${fs.map(field).join("")}</div>`).join("")}
      </div>
      <div class="g2">
        <div class="card"><div class="card-h"><h2>Platform limits</h2><span class="r dim" style="font-size:12px">never changed by a run</span></div>
          <table class="t"><tbody>${Object.entries(S.meta.limits).map(([k, l]) => `<tr><td class="mono">${esc(k)}</td><td>${esc(l.value)}</td><td class="dim">${esc(l.source)}</td></tr>`).join("")}</tbody></table></div>
        <div class="card"><div class="card-h"><h2>Save as preset</h2></div>
          <form id="saveform" class="col" style="gap:8px">
            <label class="muted" for="pname" style="font-size:12px">Preset name</label><input type="text" id="pname" required maxlength="40" placeholder="P2 · slower partner">
            <label class="muted" for="pdesc" style="font-size:12px">What it proves (optional)</label><input type="text" id="pdesc" maxlength="200">
            <div><button class="btn pri" type="submit" ${r?.base ? "" : "disabled"}>Save preset</button></div>
            <div class="dim" style="font-size:12px">Saved under presets/ in the target with its base, author and config hash; only values that differ from the base are stored.</div>
          </form>
          <h3 style="margin:12px 0 6px">File preview</h3><pre class="code">${esc(yaml)}</pre></div>
      </div>
    </div>
  </div>
  ${catalogueCard(cmd)}`;
}

function presetItem(p) {
  return `<button class="pitem" type="button" data-preset="${esc(p.name)}" aria-pressed="${S.setup.preset === p.name}">
    <div style="display:flex;gap:8px"><span class="k">${esc(p.name)}</span><span>${esc(p.title || "")}</span></div><div class="d">${esc(p.description || "")}</div>
    ${p.builtin ? "" : `<div class="d dim">base ${esc(p.base)} · ${esc(p.saved_by || "")} · ${esc((p.saved_at || "").slice(0, 10))}</div>`}</button>`;
}

function filteredScenarios() {
  const f = S.filt, q = f.q.toLowerCase();
  return S.cat.scenarios.filter((s) => (!f.suites.size || f.suites.has(s.suite)) && (!f.profile || s.profiles.includes(f.profile)) &&
    (!f.env || s.env === f.env) && (f.impl === "all" || (f.impl === "yes") === s.implemented) && (!f.cls || (s.classes || []).includes(f.cls)) &&
    (!q || [s.id, s.title, ...(s.tags || []), ...(s.aliases || [])].join(" ").toLowerCase().includes(q)));
}

function catalogueCard(cmd) {
  const f = S.filt, list = filteredScenarios();
  const suites = [...new Set(S.cat.scenarios.map((s) => s.suite))];
  const envs = [...new Set(S.cat.scenarios.map((s) => s.env))];
  const allSel = list.length && list.every((s) => !s.implemented || S.sel.has(s.id));
  return `<div class="card flush"><div class="card-h"><h2>Scenario catalogue</h2><span class="dim" style="font-size:12px">${list.length} of ${S.cat.scenarios.length} · ${S.sel.size} selected</span>
    <div class="r"><label class="muted" style="font-size:12px"><input type="checkbox" id="dry" checked> dry run</label><button class="btn pri" id="runsel" type="button">Run ${S.sel.size ? `${S.sel.size} selected` : "preset scenarios"}</button></div></div>
    <div style="padding:0 16px 12px;display:flex;gap:8px;flex-wrap:wrap;align-items:center">
      ${suites.map((s) => `<button type="button" class="chip" data-suite="${esc(s)}" aria-pressed="${f.suites.has(s)}">${esc(suiteLabel(s))}</button>`).join("")}
      <label class="sr" for="fprof">Profile</label><select class="in" id="fprof"><option value="">any profile</option>${S.meta.profiles.map((p) => `<option ${f.profile === p ? "selected" : ""}>${p}</option>`).join("")}</select>
      <label class="sr" for="fenv">Environment</label><select class="in" id="fenv"><option value="">any env</option>${envs.map((p) => `<option ${f.env === p ? "selected" : ""}>${esc(p)}</option>`).join("")}</select>
      <label class="sr" for="fcls">Change class</label><select class="in" id="fcls"><option value="">any class</option>${Object.entries(S.cat.classes).map(([k, t]) => `<option value="${esc(k)}" ${f.cls === k ? "selected" : ""}>${esc(t)}</option>`).join("")}</select>
      <label class="sr" for="fimpl">Implemented</label><select class="in" id="fimpl">${[["all", "implemented and planned"], ["yes", "implemented"], ["no", "planned"]].map(([v, t]) => `<option value="${v}" ${f.impl === v ? "selected" : ""}>${t}</option>`).join("")}</select>
      <label class="sr" for="fq">Search</label><input type="search" id="fq" placeholder="id, title, tag" value="${esc(f.q)}" style="flex:1;min-width:160px">
    </div>
    <div style="padding:0 16px 10px"><pre class="code">${esc(cmd)}</pre></div>
    <div class="scroll"><table class="t"><thead><tr><th><input type="checkbox" id="selall" aria-label="Select all shown" ${allSel ? "checked" : ""}></th><th>Scenario</th><th>Suite</th><th>Env</th><th>Profiles</th><th>Oracle</th><th>State</th></tr></thead><tbody>
    ${list.map((s) => `<tr class="${S.sel.has(s.id) ? "sel" : ""}"><td><input type="checkbox" data-sid="${esc(s.id)}" aria-label="Select ${esc(s.id)}" ${S.sel.has(s.id) ? "checked" : ""} ${s.implemented ? "" : "disabled"}></td>
      <td><span class="mono">${esc(s.id)}</span><div class="dim" style="font-size:12px">${esc(s.title)}</div></td><td>${esc(suiteLabel(s.suite))}</td><td>${esc(s.env)}${s.stack ? `<div class="dim" style="font-size:11px">${esc(s.stack)}</div>` : ""}</td>
      <td>${esc(s.profiles.join(", "))}</td><td class="mono" style="font-size:12px">${esc((s.oracle || []).join(" "))}</td>
      <td>${s.implemented ? badge("implemented", "b-ok") : `${badge("planned", "b-info")}<div class="dim" style="font-size:11px">${esc(s.gap || "")}</div>`}</td></tr>`).join("")}</tbody></table></div></div>`;
}

let resolveTimer = null;
function scheduleResolve() {
  clearTimeout(resolveTimer);
  resolveTimer = setTimeout(async () => {
    const q = new URLSearchParams();
    if (S.setup.preset) q.set("preset", S.setup.preset);
    for (const [k, v] of Object.entries(S.setup.sets)) q.append("set", `${k}=${v}`);
    const r = await api(`/api/resolve?${q}`, {soft: true});
    if (r.error) { S.setup.err = r.error; } else { S.setup.err = null; S.setup.resolved = r; }
    render();
  }, 250);
}

async function startRun(body) {
  try {
    const r = await api("/api/runs", {body});
    toast(`Started run ${r.run}`);
    S.run = r.run;
    await loadRuns();
    setTimeout(async () => { await openRun(r.run); go("main"); }, 600);
  } catch (e) { toast(`Not started: ${e.message}`); }
}

function bindSetup() {
  document.querySelectorAll("[data-preset]").forEach((b) => (b.onclick = () => { S.setup.preset = b.dataset.preset; S.setup.sets = {}; scheduleResolve(); }));
  document.querySelectorAll(".field [data-k]").forEach((el) => (el.onchange = () => {
    const k = el.dataset.k, base = S.setup.resolved?.values?.[k];
    if (String(base) === el.value) delete S.setup.sets[k]; else S.setup.sets[k] = el.value;
    scheduleResolve();
  }));
  $("#reset").onclick = () => { S.setup.sets = {}; scheduleResolve(); };
  $("#saveform").onsubmit = async (e) => {
    e.preventDefault();
    const r = S.setup.resolved;
    const sets = {...S.setup.sets};
    const cur = S.presets.find((p) => p.name === S.setup.preset);
    if (cur && !cur.builtin) Object.entries(cur.values || {}).forEach(([k, v]) => { if (!(k in sets)) sets[k] = v; });
    try {
      const out = await api("/api/presets", {body: {name: $("#pname").value, description: $("#pdesc").value, base: r.base, sets}});
      toast(`Saved ${out.saved}`);
      S.presets = await api("/api/presets");
      S.setup.preset = $("#pname").value.trim(); S.setup.sets = {};
      scheduleResolve();
    } catch (err) { toast(`Not saved: ${err.message}`); }
  };
  bindCatalogue(() => {
    const body = {preset: S.setup.preset || undefined, sets: S.setup.sets, scenarios: [...S.sel], dry_run: $("#dry").checked};
    if (!body.scenarios.length && !body.preset) return toast("Select scenarios or a preset first");
    startRun(body);
  });
}

function bindCatalogue(onRun) {
  document.querySelectorAll("[data-suite]").forEach((b) => (b.onclick = () => { const s = b.dataset.suite; S.filt.suites.has(s) ? S.filt.suites.delete(s) : S.filt.suites.add(s); render(); }));
  [["fprof", "profile"], ["fenv", "env"], ["fcls", "cls"], ["fimpl", "impl"]].forEach(([id, k]) => { const el = $("#" + id); if (el) el.onchange = () => { S.filt[k] = el.value; render(); }; });
  const q = $("#fq");
  if (q) q.oninput = () => { S.filt.q = q.value; clearTimeout(q._t); q._t = setTimeout(() => { render(); const n = $("#fq"); n.focus(); n.setSelectionRange(n.value.length, n.value.length); }, 200); };
  document.querySelectorAll("[data-sid]").forEach((c) => (c.onchange = () => { c.checked ? S.sel.add(c.dataset.sid) : S.sel.delete(c.dataset.sid); render(); }));
  const all = $("#selall");
  if (all) all.onchange = () => { filteredScenarios().filter((s) => s.implemented).forEach((s) => (all.checked ? S.sel.add(s.id) : S.sel.delete(s.id))); render(); };
  const rs = $("#runsel");
  if (rs) rs.onclick = onRun;
}

/* ---------------------------- chaos */
function viewChaos() {
  const levels = S.meta.fault_levels || {};
  const xs = S.cat.scenarios.filter((s) => s.suite === "chaos" || s.fault_level).filter((s) => !S.chaos.level || s.fault_level === S.chaos.level);
  const d = S.runDoc ? derive() : null;
  const runner = S.meta.runner;
  const pinned = S.meta.profile_runners || {};
  const canRun = (s) => s.implemented && !(s.profiles.length === 1 && pinned[s.profiles[0]] && pinned[s.profiles[0]] !== runner);
  const pick = S.chaos.picked != null && d ? d.faults[S.chaos.picked] : null;
  const prop = pick ? S.events.filter((e) => ms(e) >= ms(pick) && ms(e) <= ms(pick) + 60000 && e.kind !== "sample").slice(0, 40) : [];
  return `
  <div class="card"><div class="card-h"><h1>Failure injection</h1></div>
    <div class="sub">Faults enter at ${Object.keys(levels).length} levels, through the scenarios that own them: the harness runs those scenarios and never injects a fault on its own, so every fault has a check that judges it. Lab and staging only.</div>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px"><button class="chip" type="button" data-level="" aria-pressed="${!S.chaos.level}">all levels</button>
      ${Object.entries(levels).map(([k, t]) => `<button class="chip" type="button" data-level="${esc(k)}" aria-pressed="${S.chaos.level === k}" title="${esc(t)}">${esc(k)} · ${esc(t)}</button>`).join("")}</div></div>
  <div class="row">
    <div class="col" style="flex:3 1 600px">
      <div class="card flush"><div class="card-h"><h2>Experiments</h2><span class="dim" style="font-size:12px">${xs.length} scenarios · ${S.sel.size} queued</span>
        <div class="r"><label class="muted" style="font-size:12px"><input type="checkbox" id="cdry" checked> dry run</label><button class="btn pri" id="crun" type="button" ${S.sel.size ? "" : "disabled"}>Run queued</button></div></div>
        <div class="scroll" style="max-height:620px"><table class="t"><thead><tr><th>Level</th><th>Experiment</th><th>Expect (oracle)</th><th>Where</th><th></th></tr></thead><tbody>
        ${xs.map((s) => {
          const pin = s.profiles.map((p) => pinned[p]).filter(Boolean)[0];
          return `<tr><td>${esc(s.fault_level || "—")}</td><td><span class="mono">${esc(s.id)}</span><div class="dim" style="font-size:12px">${esc(s.title)}</div>${s.implemented ? "" : `<div style="font-size:11px" class="dim">planned: ${esc(s.gap)}</div>`}</td>
          <td class="mono" style="font-size:12px">${esc((s.oracle || []).join(" "))}</td><td>${esc(s.env)}${pin ? `<div class="dim" style="font-size:11px">${esc(s.profiles.join(", "))} · ${esc(pin)} runner</div>` : ""}</td>
          <td>${canRun(s) ? `<button class="btn sm" type="button" data-queue="${esc(s.id)}">${S.sel.has(s.id) ? "Queued ✓" : "Queue"}</button>` : s.implemented ? `<span class="dim" style="font-size:12px">${esc(pin)} only</span>` : badge("planned", "b-info")}</td></tr>`; }).join("")}
        </tbody></table></div></div>
    </div>
    <div class="col" style="flex:2 1 380px">
      <div class="card"><div class="card-h"><h2>Faults in run ${S.run ? `<span class="mono">${esc(S.run)}</span>` : ""}</h2></div>
        ${!d ? '<div class="empty">Select a run to see its faults</div>' : !d.faults.length ? '<div class="empty">No fault events in this run</div>' :
          `<table class="t"><tbody>${d.faults.map((f, i) => `<tr class="${S.chaos.picked === i ? "sel" : ""}"><td class="mono">${((ms(f) - d.t0) / 1000).toFixed(1)} s</td><td>${esc(f.level || "")} ${esc(f.to || f.component)}</td><td>${esc(f.event)}</td><td><button class="btn sm" type="button" data-fault="${i}">Propagation</button></td></tr>`).join("")}</tbody></table>`}</div>
      <div class="card"><div class="card-h"><h2>Propagation</h2><span class="dim" style="font-size:12px">60 s after the fault</span></div>
        ${pick ? `<div class="stream">${prop.map((e) => eventLine(e, ms(pick))).join("")}</div>${topology(prop, {height: 300})}` : '<div class="empty">Pick a fault to follow how the platform answered it</div>'}</div>
    </div>
  </div>`;
}

function bindChaos() {
  document.querySelectorAll("[data-level]").forEach((b) => (b.onclick = () => { S.chaos.level = b.dataset.level; render(); }));
  document.querySelectorAll("[data-queue]").forEach((b) => (b.onclick = () => { const id = b.dataset.queue; S.sel.has(id) ? S.sel.delete(id) : S.sel.add(id); render(); }));
  document.querySelectorAll("[data-fault]").forEach((b) => (b.onclick = () => { S.chaos.picked = Number(b.dataset.fault); render(); }));
  const r = $("#crun");
  if (r) r.onclick = () => startRun({scenarios: [...S.sel], dry_run: $("#cdry").checked});
}

/* ---------------------------- lifecycle */
function viewLifecycle() {
  if (!S.runDoc) return noRun();
  const d = derive();
  const txns = [...d.txns.values()];
  const q = S.life.q.toLowerCase();
  const shown = txns.filter((t) => !q || `${t.txn} ${t.e2e || ""} ${t.scenario || ""} ${t.state || ""}`.toLowerCase().includes(q)).slice(0, 200);
  const T = S.life.txn && d.txns.get(S.life.txn);
  const t0 = d.t0, t1 = d.t1;
  const cur = S.life.t ?? t1;
  const windowEvs = S.events.filter((e) => ms(e) <= cur && ms(e) > cur - 5000);
  let detail;
  if (T) {
    const e0 = ms(T.events[0]);
    const sc = T.scenario && scenarioById(T.scenario);
    const breaks = d.oracle.filter((e) => e.event === "break");
    detail = `<div class="card"><div class="card-h"><h2>Transaction <span class="mono">${esc(T.txn)}</span></h2><div class="r"><button class="btn sm" id="clearTxn" type="button">Whole run</button></div></div>
      <div class="g4">${[["e2e id", T.e2e || "—"], ["Scenario", T.scenario || "—"], ["Final state", T.state || "—"], ["End to end", dur((ms(T.events[T.events.length - 1]) - e0) / 1000)]].map(([k, v]) =>
        `<div><div class="dim" style="font-size:12px">${k}</div><div class="mono">${esc(v)}</div></div>`).join("")}</div>
      <div class="steps" style="margin-top:14px">${T.events.map((e) => `<div class="step ${e.kind === "fault" ? "bad" : e.state === "UNKNOWN" ? "warn" : "ok"}"><div class="n">${esc(e.state || e.event)}</div><div class="t">${((ms(e) - e0) / 1000).toFixed(3)} s</div><div class="d">${esc(e.component)}</div></div>`).join("")}</div></div>
      <div class="g2"><div class="card flush"><div class="card-h"><h2>Events</h2></div><div class="scroll"><table class="t"><thead><tr><th>t+ (s)</th><th>Component</th><th>Event</th><th>Detail</th></tr></thead><tbody>
        ${T.events.map((e) => `<tr><td class="mono">${((ms(e) - e0) / 1000).toFixed(3)}</td><td>${esc(e.component)}</td><td>${esc(e.event)}${e.state ? ` → ${esc(e.state)}` : ""}</td><td class="dim mono" style="font-size:11px">${esc(e.detail ? JSON.stringify(e.detail).slice(0, 140) : "")}</td></tr>`).join("")}</tbody></table></div></div>
        <div class="card"><div class="card-h"><h2>Invariants for this payment</h2></div>${sc ? `<table class="t"><tbody>${(sc.oracle || []).map((c) => { const b = breaks.find((x) => x.detail?.check === c);
          return `<tr><td>${b ? '<span class="err">✗</span>' : S.runDoc.oracle ? "✓" : "…"}</td><td class="mono">${esc(c)}</td><td class="dim">${b ? esc(b.detail?.text || "") : "no break in this run"}</td></tr>`; }).join("")}</tbody></table>
          <div class="dim" style="font-size:12px;margin-top:8px">Checks of ${esc(sc.id)}; the oracle judges the whole run, so a break anywhere fails it.</div>` : '<div class="empty">No scenario attributed to this transaction</div>'}
          ${topology(T.events, {height: 300})}</div></div>`;
  }
  return `
  <div class="card"><div class="card-h"><h1>Payment lifecycle</h1></div><div class="sub">Follow one payment through every component, with the evidence behind each step, or replay the whole run on the topology.</div></div>
  <div class="row">
    <div class="col" style="flex:0 1 320px"><div class="card flush"><div class="card-h"><h2>Transactions</h2><span class="dim r" style="font-size:12px">${fmt(txns.length)}</span></div>
      <div style="padding:0 16px 10px"><label class="sr" for="tq">Find a transaction</label><input type="search" id="tq" placeholder="txn, e2e id, scenario, state" value="${esc(S.life.q)}" style="width:100%"></div>
      <div class="scroll" style="max-height:640px"><table class="t"><tbody>${shown.map((t) => `<tr class="${S.life.txn === t.txn ? "sel" : ""}"><td><a href="#" data-txn="${esc(t.txn)}" class="mono">${esc(t.txn)}</a><div class="dim" style="font-size:11px">${esc(t.scenario || "")}</div></td><td>${esc(t.state || "")}</td><td class="dim">${t.events.length}</td></tr>`).join("") || '<tr><td class="dim">No transactions in the trace</td></tr>'}</tbody></table></div></div></div>
    <div class="col grow">${detail || `<div class="card"><div class="card-h"><h2>Replay</h2><div class="r scrub">
        <button class="btn sm" id="play" type="button" ${t0 == null || S.live ? "disabled" : ""}>${S.life.playing ? "Pause" : "Play"}</button>
        <label class="sr" for="speed">Speed</label><select class="in" id="speed">${[1, 10, 60, 600].map((x) => `<option value="${x}" ${S.life.speed === x ? "selected" : ""}>${x}×</option>`).join("")}</select></div></div>
        ${t0 == null ? '<div class="empty">No events</div>' : `<div class="scrub"><span class="mono dim">${dur((cur - t0) / 1000)}</span><label class="sr" for="scrub">Time</label><input type="range" id="scrub" min="${t0}" max="${t1}" value="${cur}" step="100" ${S.live ? "disabled" : ""}><span class="mono dim">${dur((t1 - t0) / 1000)}</span></div>`}
        ${topology(windowEvs, {stats: nodeStats(S.events.filter((e) => ms(e) <= cur))})}
        <div class="dim" style="font-size:12px">${S.live ? "Live: following the run" : "Lines show the hops of the 5 s before the cursor"}</div></div>
      <div class="card"><div class="card-h"><h2>Events at the cursor</h2></div><div class="stream">${windowEvs.slice(-40).reverse().map((e) => eventLine(e, t0)).join("") || '<div class="empty" style="display:block">Nothing in this window</div>'}</div></div>`}</div>
  </div>`;
}

let playTimer = null;
function bindLifecycle() {
  const tq = $("#tq");
  if (tq) tq.oninput = () => { S.life.q = tq.value; clearTimeout(tq._t); tq._t = setTimeout(() => { render(); const n = $("#tq"); n.focus(); n.setSelectionRange(n.value.length, n.value.length); }, 200); };
  document.querySelectorAll("[data-txn]").forEach((a) => (a.onclick = (e) => { e.preventDefault(); S.life.txn = a.dataset.txn; render(); }));
  const c = $("#clearTxn");
  if (c) c.onclick = () => { S.life.txn = null; render(); };
  const sc = $("#scrub");
  if (sc) sc.oninput = () => { S.life.t = Number(sc.value); S.life.playing = false; render(); };
  const sp = $("#speed");
  if (sp) sp.onchange = () => { S.life.speed = Number(sp.value); };
  const pl = $("#play");
  if (pl) pl.onclick = () => {
    S.life.playing = !S.life.playing;
    clearInterval(playTimer);
    if (S.life.playing) {
      const d = derive();
      if (S.life.t == null || S.life.t >= d.t1) S.life.t = d.t0;
      playTimer = setInterval(() => {
        if (!S.life.playing || S.screen !== "lifecycle") return clearInterval(playTimer);
        S.life.t = Math.min(derive().t1, S.life.t + 250 * S.life.speed);
        if (S.life.t >= derive().t1) S.life.playing = false;
        render();
      }, 250);
    }
    render();
  };
}

/* ---------------------------- results */
function viewResults() {
  if (!S.runDoc) return noRun();
  const doc = S.runDoc, m = doc.manifest || {};
  if (!doc.results) return `<div class="card"><div class="card-h"><h1>Results</h1>${badge(m.state === "running" ? "running" : "plan only", "b-dim")}</div>
    <div class="sub">${m.state === "running" ? "Results appear when the run finishes." : `A dry run or an empty selection has no results${m.empty ? `: ${esc(m.empty)}` : ""}.`}</div>
    ${(m.plan || []).length ? `<pre class="code" style="margin-top:10px">${esc(m.plan.map((p) => `stack ${p.stack}\n` + p.groups.map((g) => `  ${g.group}  ${g.command}`).join("\n")).join("\n"))}</pre>` : ""}</div>${coverageCard()}`;
  const rs = doc.results.filter((r) => r.selected !== false);
  const counts = {};
  rs.forEach((r) => (counts[r.status] = (counts[r.status] || 0) + 1));
  const total = rs.length;
  const passed = (counts.passed || 0) + (counts.flaky || 0);
  const suites = {};
  rs.forEach((r) => { const o = (suites[r.suite] = suites[r.suite] || {n: 0, p: 0, f: 0, pl: 0}); o.n++; if (r.status === "passed" || r.status === "flaky") o.p++; if (r.status === "failed") o.f++; if (r.status === "planned") o.pl++; });
  const q = S.res.q.toLowerCase();
  const list = rs.filter((r) => (!S.res.status || r.status === S.res.status) && (!q || `${r.id} ${r.title} ${r.reason}`.toLowerCase().includes(q)));
  const breaks = doc.oracle?.breaks_by_check || {};
  const fails = rs.filter((r) => r.status === "failed");
  const ju = doc.junit;
  const ring = (() => {
    const segs = [["passed", "var(--ok)"], ["flaky", "var(--warn)"], ["failed", "var(--bad)"], ["not-run", "#4A5568"], ["planned", "#2B3A52"]];
    let a = 0, out = "";
    const C = 2 * Math.PI * 42;
    for (const [k, col] of segs) { const n = counts[k] || 0; if (!n) continue; const len = (n / total) * C; out += `<circle r="42" cx="50" cy="50" fill="none" stroke="${col}" stroke-width="12" stroke-dasharray="${len} ${C - len}" stroke-dashoffset="${-a}" transform="rotate(-90 50 50)"/>`; a += len; }
    return `<svg width="120" height="120" viewBox="0 0 100 100" role="img" aria-label="${passed} of ${total} passed">${out}<text x="50" y="48" text-anchor="middle" fill="#E6EAF0" font-size="15" font-weight="600">${total ? Math.round((100 * passed) / total) : 0}%</text><text x="50" y="63" text-anchor="middle" fill="#7D8899" font-size="9">${passed} / ${total}</text></svg>`;
  })();
  return `
  <div class="card"><div class="card-h"><h1>Results and coverage</h1>${badge(m.verdict || "—", VERDICT_BADGE[m.verdict] || "b-dim")}${fails.length ? `<span class="muted">${fails.length} failed</span>` : ""}
    <div class="r">${doc.files.map((f) => `<a class="btn sm" href="/api/runs/${encodeURIComponent(doc.id)}/file/${encodeURIComponent(f)}" target="_blank" rel="noopener">${esc(f)}</a>`).join("")}</div></div>
    <div class="sub">${total} scenarios · ${esc(m.profile ? `profile ${m.profile}` : "")} ${m.preset ? `· preset ${esc(m.preset.name)}` : ""} · config <span class="mono">${esc(m.config_hash || "")}</span> · ${esc((m.started || "").replace("T", " ").slice(0, 19))} → ${esc((m.finished || "").replace("T", " ").slice(11, 19))}</div>
    ${m.void ? `<div class="err" style="margin-top:8px">VOID: ${esc(m.void)}</div>` : ""}
    ${(doc.logs || []).length ? `<div style="margin-top:10px;display:flex;gap:6px;flex-wrap:wrap;align-items:center"><span class="dim" style="font-size:12px">Logs</span>${doc.logs.map((f) => `<a class="btn sm${/diagnostics|preflight/.test(f) ? " pri" : ""}" href="/api/runs/${encodeURIComponent(doc.id)}/log/${encodeURIComponent(f)}" target="_blank" rel="noopener">${esc(f)}</a>`).join("")}</div>` : ""}</div>
  <div class="row">
    <div class="card" style="flex:1 1 300px;display:flex;gap:18px;align-items:center">${ring}<table class="t" style="width:auto"><tbody>${["passed", "flaky", "failed", "not-run", "planned"].map((k) => `<tr><td>${badge(k, STATUS_BADGE[k])}</td><td>${counts[k] || 0}</td></tr>`).join("")}</tbody></table></div>
    <div class="card" style="flex:2 1 420px"><div class="card-h"><h2>Suites</h2></div>${Object.entries(suites).map(([k, o]) => `<div style="margin-bottom:10px"><div style="display:flex;font-size:13px"><span>${esc(suiteLabel(k))}</span><span class="dim" style="margin-left:auto">${o.p} / ${o.n - o.pl}${o.pl ? ` · ${o.pl} planned` : ""}</span></div>
      <div class="bar" style="margin-top:5px"><span style="width:${(100 * o.p) / o.n}%;background:var(--ok)"></span><span style="width:${(100 * o.f) / o.n}%;background:var(--bad)"></span><span style="width:${(100 * o.pl) / o.n}%;background:#2B3A52"></span></div></div>`).join("")}</div>
  </div>
  ${fails.length || Object.keys(breaks).length ? `<div class="card"><div class="card-h"><h2>Failures to fix</h2></div><table class="t"><tbody>
    ${Object.entries(breaks).map(([c, bs]) => `<tr><td class="mono err">${esc(c)}</td><td colspan="2">${esc(bs.map((b) => b.text).join(" · ").slice(0, 300))}</td><td class="dim">${esc(bs.map((b) => `${b.stack}/${b.oracle}`).join(", "))}</td></tr>`).join("")}
    ${fails.map((r) => `<tr><td class="mono">${esc(r.id)}</td><td>${esc(r.title || "")}</td><td class="dim">${esc(r.reason || "")}</td><td class="mono" style="font-size:12px">./harness/run.sh --scenario ${esc(r.id)} --seed ${esc(m.seed ?? 4711)}</td></tr>`).join("")}</tbody></table></div>` : ""}
  <div class="card flush"><div class="card-h"><h2>Scenario results</h2><div class="r">${["", "passed", "failed", "flaky", "not-run", "planned"].map((s) => `<button class="chip" type="button" data-rs="${s}" aria-pressed="${S.res.status === s}">${s || "all"}${s ? ` ${counts[s] || 0}` : ""}</button>`).join("")}
    <label class="sr" for="rq">Search results</label><input type="search" id="rq" placeholder="search" value="${esc(S.res.q)}"></div></div>
    <div class="scroll"><table class="t"><thead><tr><th>Scenario</th><th>Suite</th><th>Group / case</th><th>Oracle</th><th>Env</th><th>Status</th></tr></thead><tbody>
    ${list.map((r) => `<tr><td><span class="mono">${esc(r.id)}</span><div class="dim" style="font-size:12px">${esc(r.title || "")}</div></td><td>${esc(suiteLabel(r.suite))}</td><td class="mono" style="font-size:12px">${esc(r.group || "—")}${r.case ? ` · ${esc(r.case)}` : ""}</td>
      <td class="mono" style="font-size:12px">${esc((r.oracle || []).join(" "))}</td><td>${esc(r.env || "")}</td><td>${badge(r.status, STATUS_BADGE[r.status] || "b-dim")}${r.reason ? `<div class="dim" style="font-size:11px">${esc(r.reason)}</div>` : ""}</td></tr>`).join("")}</tbody></table></div></div>
  <div class="g2">
    <div class="card"><div class="card-h"><h2>JUnit</h2><span class="dim mono" style="font-size:12px">${esc(ju?.name || "junit.xml")}</span></div>
      ${ju && !ju.error ? `<div class="g4">${Object.entries(ju.counts).map(([k, v]) => `<div>${badge(k, STATUS_BADGE[k] || "b-dim")} <b>${v}</b></div>`).join("")}<div class="dim">${ju.tests} test cases</div></div>
        ${ju.cases.filter((c) => c.status === "failed").slice(0, 20).map((c) => `<div style="margin-top:8px;font-size:12px"><span class="mono err">${esc(c.name)}</span> <span class="dim">${esc(c.message)}</span></div>`).join("")}` : `<div class="empty">${esc(ju?.error || "No junit.xml")}</div>`}</div>
    <div class="card"><div class="card-h"><h2>Oracle</h2>${doc.oracle ? badge(doc.oracle.clean ? "clean" : "breaks", doc.oracle.clean ? "b-ok" : "b-bad") : ""}</div>
      ${doc.oracle?.runs?.length ? `<table class="t"><thead><tr><th>Stack</th><th>Oracle</th><th>Breaks</th><th>Judges</th></tr></thead><tbody>${doc.oracle.runs.map((o) => `<tr><td>${esc(o.stack)}</td><td class="mono">${esc(o.group)}</td><td>${o.breaks}</td><td class="dim">${(o.judges || []).length} scenarios</td></tr>`).join("")}</tbody></table>` : '<div class="empty">No oracle run in this selection</div>'}</div>
  </div>
  ${doc.baseline ? `<div class="card"><div class="card-h"><h2>Baseline diff</h2></div>${mdBlock(doc.baseline)}</div>` : ""}
  ${coverageCard()}`;
}

function mdBlock(md) {
  const lines = md.split("\n").filter((l) => !l.startsWith("# "));
  const table = lines.filter((l) => l.startsWith("|"));
  const text = lines.filter((l) => !l.startsWith("|") && l.trim()).join(" ");
  if (table.length < 3) return `<div class="muted">${esc(text)}</div>`;
  const cells = (l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
  return `<div class="muted" style="margin-bottom:8px">${esc(text)}</div><div class="scroll" style="max-height:300px"><table class="t"><thead><tr>${cells(table[0]).map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>${table.slice(2).map((l) => `<tr>${cells(l).map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}

function coverageCard() {
  const cov = S.cat.coverage;
  const covered = cov.filter((c) => c.implemented.length).length;
  return `<div class="card flush"><div class="card-h"><h2>Coverage matrix</h2><span class="dim" style="font-size:12px">handbook items mapped to scenarios</span><span class="r">${badge(`${covered} / ${cov.length} covered`, covered === cov.length ? "b-ok" : "b-acc")}</span></div>
    <div class="scroll"><table class="t"><thead><tr><th>Item</th><th>Failure case</th><th>Implemented</th><th>Planned</th><th>Coverage</th></tr></thead><tbody>
    ${cov.map((c) => `<tr><td class="mono">${esc(c.item)}</td><td>${esc(c.title)}</td><td class="mono" style="font-size:12px">${esc(c.implemented.join(" · ") || "—")}</td><td class="mono dim" style="font-size:12px">${esc(c.planned.join(" · ") || "—")}</td>
      <td>${c.implemented.length ? badge("covered", "b-ok") : `${badge("gap", "b-warn")}<div class="dim" style="font-size:11px">${esc(c.gap || "")}</div>`}</td></tr>`).join("")}</tbody></table></div></div>`;
}

function bindResults() {
  document.querySelectorAll("[data-rs]").forEach((b) => (b.onclick = () => { S.res.status = b.dataset.rs; render(); }));
  const q = $("#rq");
  if (q) q.oninput = () => { S.res.q = q.value; clearTimeout(q._t); q._t = setTimeout(() => { render(); const n = $("#rq"); n.focus(); n.setSelectionRange(n.value.length, n.value.length); }, 200); };
}

function bindMain() {
  const s = $("#stop");
  if (s) s.onclick = async () => { try { await api(`/api/runs/${encodeURIComponent(S.run)}/stop`, {body: {}}); toast("Stop sent"); } catch (e) { toast(e.message); } };
}

/* ------------------------------------------------------------------ render */
const VIEWS = {main: [viewMain, bindMain], stress: [viewStress, null], setup: [viewSetup, bindSetup], chaos: [viewChaos, bindChaos],
               lifecycle: [viewLifecycle, bindLifecycle], results: [viewResults, bindResults]};

function render(liveOnly = false) {
  if (!S.meta) return;
  if (liveOnly && document.activeElement && ["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName)) return;
  const scroll = window.scrollY;
  renderNav();
  renderRunCard();
  const [view, bind] = VIEWS[S.screen];
  try {
    $("#view").innerHTML = view();
    if (bind) bind();
  } catch (e) {
    $("#view").innerHTML = `<div class="card"><div class="err">Could not draw this screen: ${esc(e.message)}</div></div>`;
    console.error(e);
  }
  if (liveOnly) window.scrollTo(0, scroll);
}

async function onRoute() {
  const r = route();
  const changedScreen = r.screen !== S.screen;
  S.screen = r.screen;
  if (r.txn) S.life.txn = r.txn;
  if (r.run && r.run !== S.run) { await openRun(r.run); }
  else render();
  if (changedScreen) { window.scrollTo(0, 0); $("#view").focus({preventScroll: true}); }
}

async function init() {
  try {
    [S.meta, S.cat, S.presets] = await Promise.all([api("/api/meta"), api("/api/catalogue"), api("/api/presets")]);
  } catch (e) {
    $("#view").innerHTML = `<div class="card"><div class="err">Console API not reachable: ${esc(e.message)}</div></div>`;
    return;
  }
  document.title = S.meta.title;
  $("#brand-title").textContent = S.meta.title;
  $("#brand-sub").textContent = S.meta.subtitle || "Test and stress console";
  $("#envtext").textContent = `${S.meta.target} · ${S.meta.runner ? `${S.meta.runner} runner` : "local"}`;
  $("#envchip").title = S.meta.sut;
  S.setup.preset = (S.presets.find((p) => p.builtin) || {}).name || "";
  await loadRuns();
  $("#runpick").onchange = (e) => { S.run = e.target.value; go(S.screen); };
  window.addEventListener("hashchange", onRoute);
  const r = route();
  S.screen = r.screen;
  const first = r.run || S.meta.active || (S.runs[0] && S.runs[0].id);
  if (S.setup.preset) scheduleResolve();
  if (first) { S.run = first; await openRun(first); $("#runpick").value = first; } else render();
  setInterval(async () => { if (!S.live) { const n = S.runs.length; await loadRuns(); if (S.runs.length !== n && S.screen === "main") render(true); } }, 8000);
}

init();
