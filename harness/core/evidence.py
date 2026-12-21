"""Evidence for a finished run: one page per check (evidence/<ID>.html) and all of them in one report
(evidence-report.html). Generic core: every name comes from the catalogue, the target's plain words and the run.

A check's evidence is what an auditor needs to believe its verdict without rerunning it: what the check is and what it
expects, what happened (result, reason, timing), the events the system recorded while it ran (attributed in the trace),
the safety rules the referee judged afterwards, the part of the driver's log that belongs to it, the exact versions it
ran on, and the command that reproduces it. Log excerpts are scrubbed the same way as the trace (tokens, JWTs, PEM
blocks, long base64, password arguments), so nothing here holds a credential.
"""
import collections
import datetime as dt
import html
import json
import pathlib
import re

import tracer

PASSWORD_ARG_RE = re.compile(r"(?i)((?:(?<=\s)|^)(?:-p|--password)(?:\s+|=)|\b[A-Za-z_]*password\s*[=:]\s*|(?:(?<=\s)|^)-u\s+[^\s:]+:)(\S+)")
MAX_LOG_LINES = 80
STATUS_WORDS = {"passed": ("Passed", "#15803D", "#DCFCE7"), "failed": ("Failed", "#B91C1C", "#FEE2E2"),
                "flaky": ("Passed on retry", "#B45309", "#FEF3C7"), "not-run": ("Did not run", "#475569", "#EEF1F5"),
                "planned": ("Planned", "#475569", "#EEF1F5")}


def scrub_line(line):
    return PASSWORD_ARG_RE.sub(lambda m: m.group(1) + "[redacted]", tracer.scrub_str(line.rstrip("\n")))


def load_plain(target):
    """The target's plain words, if it has them (console.plain beside target.yaml)."""
    try:
        import yaml
        name = ((target.cfg.get("console") or {}).get("plain")) or "plain.yaml"
        p = target.dir / name
        return (yaml.safe_load(p.read_text()) or {}).get("scenarios") or {} if p.exists() else {}
    except Exception:   # evidence never fails a run
        return {}


def read_trace(out_dir):
    p = out_dir / "trace.jsonl"
    out = []
    if p.exists():
        for line in p.read_text().splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def log_excerpt(out_dir, res, scenario, catalogue_groups, iteration=1):
    """The lines of the group's log that belong to this check: headers groups from the first line naming its case to
    the first line naming another; selftest groups the block ending in its "== <title>:" line; otherwise the tail."""
    g = res.get("group")
    if not g:
        return None, []
    p = out_dir / "logs" / f"{iteration}-{g}.log"
    if not p.exists():
        return None, []
    lines = p.read_text(errors="replace").splitlines()
    gdef = (catalogue_groups or {}).get(g) or {}
    mode, case = gdef.get("report", "headers"), str(res.get("case") or "")
    pick = lines[-40:]
    if mode == "selftest":
        title = (gdef.get("cases") or {}).get(case, case)
        end = next((i for i, x in enumerate(lines) if x.strip().startswith(f"== {title}:")), None)
        if end is not None:
            start = max((i + 1 for i, x in enumerate(lines[:end]) if re.match(r"^== .+: (PASS|FAIL)\s*$", x.strip())), default=0)
            pick = lines[start:end + 1]
    elif mode == "headers" and case:
        import lint
        labels = lint.case_labels(case)
        hit = lambda x: any(re.search(rf"(?<![A-Za-z0-9]){re.escape(lab)}(?![A-Za-z0-9])", x) for lab in labels)
        start = next((i for i, x in enumerate(lines) if hit(x)), None)
        if start is not None:
            others = [c for c in gdef.get("_cases", []) if c != case]
            other_labels = [lab for c in others for lab in lint.case_labels(c)]
            nxt = next((i for i in range(start + 1, len(lines))
                        if any(re.search(rf"(?<![A-Za-z0-9]){re.escape(lab)}(?![A-Za-z0-9])", lines[i]) for lab in other_labels)
                        and not hit(lines[i])), len(lines))
            pick = lines[start:nxt]
    if len(pick) > MAX_LOG_LINES:
        pick = pick[:MAX_LOG_LINES // 2] + [f"… {len(pick) - MAX_LOG_LINES} lines left out (full log: {p.name}) …"] + pick[-MAX_LOG_LINES // 2:]
    return p.name, [scrub_line(x) for x in pick]


def ms(e):
    try:
        return dt.datetime.fromisoformat(e["ts"].replace("Z", "+00:00")).timestamp() * 1000
    except (KeyError, ValueError, AttributeError):
        return None


def check_doc(sid, s, res, plain, trace, oracle_runs, manifest, out_dir, groups):
    """Everything known about one check, as plain data."""
    words = plain.get(sid) or {}
    evs = [e for e in trace if e.get("scenario") == sid and e.get("kind") not in ("meta", "step")]
    steps = [e for e in trace if e.get("scenario") == sid and e.get("kind") == "step"]
    started = next((ms(e) for e in steps if e.get("event") == "case_started"), None)
    ended = next((ms(e) for e in reversed(steps) if str(e.get("event", "")).startswith("case_") and e.get("event") != "case_started"), None)
    by_part = collections.Counter((e.get("component") or "?", e.get("kind") or "?") for e in evs)
    txns = collections.OrderedDict()
    for e in evs:
        if e.get("txn"):
            t = txns.setdefault(e["txn"], [])
            label = e.get("state") or e.get("event")
            if label and (not t or t[-1] != label):
                t.append(label)
    rules = (s.get("then") or {}).get("oracle") or []
    judged = []
    for o in oracle_runs:
        if sid in (o.get("judges") or []):
            hits = [b for b in o.get("breaks", []) if b["check"] in rules]
            judged.append({"oracle": o.get("group"), "stack": o.get("stack"), "clean": not hits,
                           "breaks": [{"check": b["check"], "text": tracer.scrub_str(b["text"])} for b in hits]})
    log_name, log = log_excerpt(out_dir, res, sid, groups)
    seed = manifest.get("seed")
    return {
        "id": sid, "title": words.get("title") or s.get("title") or sid, "suite": s.get("suite"),
        "why": words.get("why") or "", "steps": words.get("steps") or [],
        "expects": s.get("then") or {}, "status": res.get("status", "not-run"),
        "reason": tracer.scrub_str(res.get("reason") or ""), "group": res.get("group"), "case": res.get("case"),
        "started": started, "ended": ended, "seconds": round((ended - started) / 1000, 1) if started and ended else None,
        "events": len(evs), "by_part": [{"part": p, "kind": k, "count": n} for (p, k), n in by_part.most_common()],
        "transactions": [{"txn": t, "path": path} for t, path in list(txns.items())[:10]], "transactions_total": len(txns),
        "rules": rules, "judged": judged, "log": log, "log_file": log_name,
        "reproduce": f"./harness/run.sh --scenario {sid}" + (f" --seed {seed}" if seed is not None else "")
                     + (f" --preset {manifest['preset']['name']}" if (manifest.get("preset") or {}).get("name") else ""),
    }


# ------------------------------------------------------------------ html
CSS = """body{font-family:Inter,system-ui,sans-serif;color:#0F172A;margin:0;background:#F6F7FB;line-height:1.5}
main{max-width:980px;margin:0 auto;padding:28px 22px}h1{font-size:24px;margin:0 0 4px}h2{font-size:19px;margin:0 0 6px}
h3{font-size:13px;text-transform:uppercase;letter-spacing:.06em;color:#64748B;margin:18px 0 6px}
.card{background:#fff;border:1px solid #E3E6ED;border-radius:14px;padding:20px 22px;margin:16px 0}
.pill{display:inline-block;border-radius:999px;padding:2px 10px;font-size:12.5px;font-weight:700}
.dim{color:#64748B;font-size:13px}table{border-collapse:collapse;width:100%;font-size:13.5px}
td,th{border-bottom:1px solid #EEF1F5;padding:6px 8px;text-align:left;vertical-align:top}th{color:#64748B;font-weight:600}
pre{background:#0F172A;color:#E2E8F0;border-radius:10px;padding:12px 14px;font-size:12px;overflow:auto;white-space:pre-wrap}
code{background:#EEF1F5;border-radius:6px;padding:1px 6px;font-size:12.5px}a{color:#4338CA}
.kv{display:grid;grid-template-columns:170px 1fr;gap:4px 12px;font-size:13.5px}.kv b{color:#475569;font-weight:600}
@media print{body{background:#fff}.card{break-inside:avoid}}"""


def e(x):
    return html.escape("" if x is None else str(x))


def when(t):
    return dt.datetime.fromtimestamp(t / 1000, dt.timezone.utc).strftime("%H:%M:%S UTC") if t else "—"


def pill(status):
    w, ink, bg = STATUS_WORDS.get(status, STATUS_WORDS["not-run"])
    return f'<span class="pill" style="color:{ink};background:{bg}">{e(w)}</span>'


def check_html(c, anchor=False):
    steps = "".join(f"<li><b>{e(x[0])}</b>{(' — ' + e(x[1])) if len(x) > 1 else ''}</li>" for x in c["steps"] if x)
    parts = "".join(f"<tr><td>{e(p['part'])}</td><td>{e(p['kind'])}</td><td>{p['count']}</td></tr>" for p in c["by_part"])
    txns = "".join(f"<tr><td><code>{e(t['txn'])}</code></td><td>{e(' → '.join(t['path']))}</td></tr>" for t in c["transactions"])
    judged = "".join(f"<li>{'✓ clean' if j['clean'] else '✕ broken'} — referee <code>{e(j['oracle'])}</code> on {e(j['stack'])}"
                     + "".join(f"<br><span class='dim'>{e(b['check'])}: {e(b['text'])}</span>" for b in j["breaks"]) + "</li>" for j in c["judged"])
    exp = ", ".join(f"{k}: {json.dumps(v)}" for k, v in c["expects"].items()) or "—"
    return f"""<section class="card"{f' id="{e(c["id"])}"' if anchor else ''}>
  <div style="display:flex;justify-content:space-between;gap:12px;align-items:baseline;flex-wrap:wrap">
    <h2>{e(c["title"])}</h2>{pill(c["status"])}</div>
  <div class="dim"><code>{e(c["id"])}</code> · {e(c["suite"] or "")} · driver group <code>{e(c["group"] or "—")}</code>, case <code>{e(c["case"] or "—")}</code></div>
  {f'<p>{e(c["why"])}</p>' if c["why"] else ''}
  <h3>Result</h3><div class="kv"><b>Outcome</b><span>{pill(c["status"])}</span>
    <b>Reason</b><span>{e(c["reason"]) or "—"}</span><b>Started / ended</b><span>{when(c["started"])} / {when(c["ended"])}{f' ({c["seconds"]} s)' if c["seconds"] is not None else ''}</span>
    <b>Expected</b><span>{e(exp)}</span></div>
  {f'<h3>Steps</h3><ol>{steps}</ol>' if steps else ''}
  <h3>Safety rules judged by the referee</h3>{f'<ul>{judged}</ul>' if judged else ('<p class="dim">' + ('Rules ' + e(", ".join(c["rules"])) + ': not judged in this run.' if c["rules"] else 'This check is not about money rules.') + '</p>')}
  <h3>What the system recorded while it ran</h3>
  <p class="dim">{c["events"]} events attributed to this check, {c["transactions_total"]} payments.</p>
  {f'<table><tr><th>Part</th><th>Kind</th><th>Events</th></tr>{parts}</table>' if parts else ''}
  {f'<h3>Payments (first {len(c["transactions"])})</h3><table><tr><th>Payment</th><th>What happened, in order</th></tr>{txns}</table>' if txns else ''}
  <h3>Driver log{f' — {e(c["log_file"])}' if c["log_file"] else ''}</h3>{f'<pre>{e(chr(10).join(c["log"]))}</pre>' if c["log"] else '<p class="dim">No log lines for this check.</p>'}
  <h3>Reproduce</h3><pre>{e(c["reproduce"])}</pre>
</section>"""


def run_html(manifest):
    imgs = "".join(f"<tr><td>{e(st)}</td><td>{e(r['part'])}</td><td><code>{e(r['image'])}</code>{' ⚠ floating' if r.get('floating') else ''}</td>"
                   f"<td><code>{e((r.get('id') or '')[-24:])}</code></td></tr>"
                   for st, rows in (manifest.get("images") or {}).items() for r in rows)
    return f"""<div class="kv"><b>Run</b><span>{e(manifest.get("name") or manifest.get("run_id"))} <span class="dim">({e(manifest.get("run_id"))})</span></span>
  <b>Started / finished</b><span>{e(manifest.get("started"))} / {e(manifest.get("finished"))}</span>
  <b>Commit</b><span><code>{e((manifest.get("commit") or "")[:12])}</code></span><b>Config</b><span><code>{e(manifest.get("config_hash"))}</code></span>
  <b>Profile / preset</b><span>{e(manifest.get("profile") or "—")} / {e((manifest.get("preset") or {}).get("name") or "—")}</span>
  <b>Seed</b><span>{e(manifest.get("seed"))}</span><b>Trace</b><span>{e((manifest.get("trace") or {}).get("lint"))} (lint)</span></div>
  {f'<h3>Images it ran on</h3><table><tr><th>Stack</th><th>Part</th><th>Image</th><th>Digest</th></tr>{imgs}</table>' if imgs else ''}"""


def page(title, body):
    return f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(title)}</title><style>{CSS}</style></head><body><main>{body}</main></body></html>\n'


def build(out_dir, manifest, v, catalogue, selected, target):
    """Write evidence/<ID>.html (+ evidence/<ID>.json) for each check of the run and evidence-report.html with all of
    them. Returns the number of checks written."""
    out_dir = pathlib.Path(out_dir)
    plain = load_plain(target)
    trace = read_trace(out_dir)
    groups = dict((catalogue.get("groups") or {}).get("groups") or {})
    for sc in catalogue["scenarios"].values():
        if isinstance(sc, dict) and sc.get("implemented") and sc["driver"]["group"] in groups:
            groups[sc["driver"]["group"]] = dict(groups[sc["driver"]["group"]])
    by_group_cases = collections.defaultdict(list)
    for sc in catalogue["scenarios"].values():
        if isinstance(sc, dict) and sc.get("implemented"):
            by_group_cases[sc["driver"]["group"]].append(str(sc["driver"]["case"]))
    for g, cs in by_group_cases.items():
        if g in groups:
            groups[g]["_cases"] = cs
    ids = [s["id"] for s in selected] + [k for k, r in v["results"].items() if k not in {s["id"] for s in selected}
                                         and r.get("status") in ("passed", "failed", "flaky")]
    by_id = {sc["id"]: sc for sc in catalogue["scenarios"].values() if isinstance(sc, dict) and "id" in sc}
    docs = []
    ev_dir = out_dir / "evidence"
    ev_dir.mkdir(exist_ok=True)
    for sid in ids:
        s = by_id.get(sid) or {"id": sid}
        c = check_doc(sid, s, v["results"].get(sid, {}), plain, trace, v.get("oracle") or [], manifest, out_dir, groups)
        docs.append(c)
        (ev_dir / f"{sid}.json").write_text(json.dumps(c, indent=2))
        (ev_dir / f"{sid}.html").write_text(page(f"Evidence · {c['title']}", f'<p class="dim"><a href="../evidence-report.html">← all evidence for this run</a></p>'
                                                 + f'<div class="card"><h1>Evidence for one check</h1>{run_html(manifest)}</div>' + check_html(c)))
    counts = collections.Counter(c["status"] for c in docs)
    rows = "".join(f'<tr><td><a href="#{e(c["id"])}">{e(c["title"])}</a><br><span class="dim">{e(c["id"])}</span></td><td>{pill(c["status"])}</td>'
                   f'<td>{e(c["reason"][:160]) or "—"}</td><td>{c["events"]}</td></tr>' for c in docs)
    verdict = manifest.get("verdict") or v.get("verdict")
    head = f"""<div class="card"><div class="dim">Evidence report</div><h1>{e(manifest.get("name") or manifest.get("run_id"))}</h1>
  <p><b>Verdict: {e(verdict)}</b> · {", ".join(f"{n} {STATUS_WORDS.get(k, (k,))[0].lower()}" for k, n in counts.most_common())}</p>
  {run_html(manifest)}</div>
<div class="card"><h2>All checks</h2><table><tr><th>Check</th><th>Outcome</th><th>Reason</th><th>Events</th></tr>{rows}</table></div>"""
    (out_dir / "evidence-report.html").write_text(page(f"Evidence · {manifest.get('name') or manifest.get('run_id')}",
                                                       head + "".join(check_html(c, anchor=True) for c in docs)))
    return len(docs)


def session_report(items, title="Evidence for this session"):
    """One page from many runs (the console's lab session): the latest evidence of every check played, with the runs
    it came from. items: [(check doc, manifest of its run)] in play order."""
    counts = collections.Counter(c["status"] for c, _ in items)
    rows = "".join(f'<tr><td><a href="#{e(c["id"])}">{e(c["title"])}</a><br><span class="dim">{e(c["id"])}</span></td><td>{pill(c["status"])}</td>'
                   f'<td>{e(c["reason"][:160]) or "—"}</td><td>{e(m.get("name") or m.get("run_id"))}</td></tr>' for c, m in items)
    runs = {}
    for _, m in items:
        runs.setdefault(m.get("run_id"), m)
    run_cards = "".join(f'<div class="card"><h3 style="margin-top:0">Run</h3>{run_html(m)}</div>' for m in runs.values())
    head = f"""<div class="card"><div class="dim">Evidence report</div><h1>{e(title)}</h1>
  <p><b>{len(items)} checks</b> · {", ".join(f"{n} {STATUS_WORDS.get(k, (k,))[0].lower()}" for k, n in counts.most_common()) or "nothing played yet"}</p>
  <p class="dim">The latest result of each check played in this session, from {len(runs)} run{"s" if len(runs) != 1 else ""}.</p></div>
<div class="card"><h2>All checks</h2><table><tr><th>Check</th><th>Outcome</th><th>Reason</th><th>Run</th></tr>{rows}</table></div>"""
    return page(title, head + "".join(check_html(c, anchor=True) for c, _ in items) + "<h2>Runs</h2>" + run_cards)
