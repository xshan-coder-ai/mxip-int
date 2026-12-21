#!/usr/bin/env python3
"""Harness console server: a stdlib HTTP server for the browser console in harness/console.

Generic core: every label, the topology and the metrics come from the target's `console:` section. Loopback only.
  GET  /                          the console (harness/console/index.html, app.js, app.css)
  GET  /api/meta                  target, labels, topology, metrics, parameters, limits, write token
  GET  /api/catalogue             scenarios, stacks, groups, classes, coverage
  GET  /api/presets               built-in and saved presets
  GET  /api/resolve?preset=&set=  a preset resolved with --set overrides: values, origins, env, or the refusal
  POST /api/presets               save a preset through core/presets.py (built-ins and limits refused there)
  GET  /api/runs                  report directories, newest first
  GET  /api/runs/<id>             manifest, results, oracle, JUnit, coverage, summary, baseline diff
  GET  /api/runs/<id>/trace       events of trace.jsonl (or of the live file while running) for replay
  GET  /api/runs/<id>/events      Server-Sent Events: the run's events as they arrive, then `end`
  GET  /api/runs/<id>/file/<f>    a report file (whitelisted names only)
  GET  /api/runs/<id>/log/<f>     a driver or stack log (logs/*.log)
  POST /api/runs                  start run.sh with validated options (one run at a time)
  POST /api/runs/<id>/stop        stop a run this console started (the runner tears its stacks down)
  GET  /api/runs/<id>/evidence[/<check>]  the evidence report of a finished run, or one check's evidence page
  POST /api/runs/<id>/next|auto   step mode: run the next batch of checks, or play the rest without pausing
  POST /api/runs/<id>/cleanup     run the teardown of that run's stacks (a stack left up); GET it for progress
POST needs the header X-Harness-Token (the token in /api/meta), and every request a loopback Host header.
Usage: harness/core/console.py [--target NAME] [--port 8765] [--reports DIR]   (or harness/run.sh --watch)
"""
import argparse
import gzip
import http.server
import json
import os
import pathlib
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import lint  # noqa: E402
import presets  # noqa: E402

UI = HERE.parent / "console"
STATIC = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/app.css": ("app.css", "text/css; charset=utf-8"),
          # the first, engineer-oriented console, kept beside the plain-language one
          "/classic/": ("classic/index.html", "text/html; charset=utf-8"),
          "/classic/app.js": ("classic/app.js", "text/javascript; charset=utf-8"),
          "/classic/app.css": ("classic/app.css", "text/css; charset=utf-8")}
REPORT_FILES = {"manifest.json", "results.json", "oracle.json", "junit.xml", "summary.md", "coverage-matrix.md",
                "baseline-diff.md", "trace.jsonl", "console.log"}
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,80}$")
LOOPBACK = {"127.0.0.1", "localhost", "::1", "[::1]"}
MAX_TRACE = 500000   # events sent to the browser for one run (a 1 h soak is ~170k); past it, the latest are kept


def load_plain(target, cfg=None):
    """The target's plain words (console.plain, a YAML file beside target.yaml): {"scenarios": {...}, "rules": {...}}."""
    import yaml
    name = ((cfg or target.cfg).get("console") or {}).get("plain")
    if not name:
        return {"scenarios": {}, "rules": {}}
    path = target.dir / name
    doc = yaml.safe_load(path.read_text()) if path.exists() else None
    if not isinstance(doc, dict):
        raise ValueError(f"console.plain: {name} is missing or not a mapping")
    return {"scenarios": doc.get("scenarios") or {}, "rules": doc.get("rules") or {}}


def lint_console(cfg, target=None, scenario_ids=None, checks=None, presets=None):
    """Errors in a target's console section: edges and components naming unknown nodes, metric limits not declared,
    and, given the target, plain words for unknown scenarios or checks, kinds naming unknown suites, days naming
    unknown presets, stop hints with a bad pattern or node."""
    con = cfg.get("console") or {}
    errs = []
    nodes = [n["id"] for n in (con.get("topology") or {}).get("nodes", [])]
    if len(nodes) != len(set(nodes)):
        errs.append("console: duplicate topology node ids")
    for e in (con.get("topology") or {}).get("edges", []):
        for end in ("from", "to"):
            if e.get(end) not in nodes:
                errs.append(f"console: edge {e.get('from')} -> {e.get('to')}: unknown node {e.get(end)!r}")
    zoned = {}
    for z in (con.get("topology") or {}).get("zones", []):
        for n in z.get("nodes", []):
            if n not in nodes:
                errs.append(f"console: zone {z.get('id')!r}: unknown node {n!r}")
            elif n in zoned:
                errs.append(f"console: node {n!r} is in zones {zoned[n]!r} and {z.get('id')!r}")
            else:
                zoned[n] = z.get("id")
    for comp, node in (con.get("components") or {}).items():
        if node not in nodes:
            errs.append(f"console: component {comp!r} maps to unknown node {node!r}")
    for m in con.get("metrics", []):
        if m.get("limit") and m["limit"] not in (cfg.get("limits") or {}):
            errs.append(f"console: metric {m['id']}: limit {m['limit']!r} is not a declared limit")
    for h in con.get("stop_hints", []):
        try:
            re.compile(h["match"])
        except re.error as e:
            errs.append(f"console: stop hint {h.get('title')!r}: bad pattern ({e})")
        if h.get("node") and h["node"] not in nodes:
            errs.append(f"console: stop hint {h.get('title')!r}: unknown node {h['node']!r}")
    if target is not None:
        try:
            plain = load_plain(target, cfg)
        except Exception as e:  # noqa: BLE001
            return errs + [f"console: {e}"]
        if scenario_ids is not None:
            errs += [f"console: plain words for unknown scenario {k!r}" for k in plain["scenarios"] if k not in scenario_ids]
            for k, v in plain["scenarios"].items():
                if not isinstance(v, dict) or not v.get("title"):
                    errs.append(f"console: plain words for {k}: a title is required")
                for st in (v or {}).get("steps") or []:
                    if not (isinstance(st, list) and len(st) == 2):
                        errs.append(f"console: plain words for {k}: each step is [title, should]")
        if checks is not None:
            errs += [f"console: plain words for unknown check {k!r}" for k in plain["rules"] if k not in checks]
        suites = set((con.get("suites") or {}).keys())
        for k in con.get("kinds", []):
            errs += [f"console: kind {k['id']!r}: unknown suite {x!r}" for x in k.get("suites", []) if suites and x not in suites]
        if presets is not None:
            errs += [f"console: day {d['title']!r}: unknown preset {d['preset']!r}" for d in con.get("days", []) if d["preset"] not in presets]
    return errs


def read_json(p, default=None):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return default


def read_events(path, limit=MAX_TRACE):
    out = []
    try:
        with open(path) as f:
            for line in f:
                if line.strip():
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        continue
    except OSError:
        pass
    return out[-limit:]


def trace_lines(path, limit=MAX_TRACE):
    """The trace as raw JSON lines, for the browser: no parse and re-encode per event (the runner wrote them as JSON).
    A line that is not a whole object (a live file caught mid-write) is left out. Past `limit`, the latest are kept."""
    try:
        with open(path, "rb") as f:
            lines = [ln.strip() for ln in f]
    except OSError:
        return [], False
    lines = [ln for ln in lines if ln.startswith(b"{") and ln.endswith(b"}")]
    return lines[-limit:], len(lines) > limit


def junit_summary(path):
    """Counts and test cases of a junit.xml: [{suite, name, status, message, time}]."""
    if not path.exists():
        return None
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as e:
        return {"error": str(e)}
    cases = []
    for ts in root.iter("testsuite"):
        for tc in ts.iter("testcase"):
            st, msg = "passed", ""
            for tag in ("failure", "error", "skipped"):
                el = tc.find(tag)
                if el is not None:
                    st, msg = {"failure": "failed", "error": "failed", "skipped": "skipped"}[tag], (el.get("message") or "")[:300]
            cases.append({"suite": ts.get("name"), "name": tc.get("name"), "classname": tc.get("classname"),
                          "status": st, "message": msg, "time": tc.get("time")})
    counts = {}
    for c in cases:
        counts[c["status"]] = counts.get(c["status"], 0) + 1
    return {"name": root.get("name"), "tests": len(cases), "counts": counts, "cases": cases}


def markdown_table(md):
    """The first Markdown table in md: {"header": [...], "rows": [[...]]}."""
    rows = [ln for ln in (md or "").splitlines() if ln.startswith("|")]
    if len(rows) < 2:
        return None
    cells = lambda ln: [c.strip() for c in ln.strip().strip("|").split("|")]  # noqa: E731
    return {"header": cells(rows[0]), "rows": [cells(r) for r in rows[2:]]}


class Console:
    def __init__(self, target, reports=None, token=None, runner_cmd=None):
        self.target = target
        self.reports = pathlib.Path(reports or target.harness / "reports")
        self.token = token or secrets.token_urlsafe(18)
        self.runner_cmd = runner_cmd or [sys.executable, str(HERE / "runner.py")]
        self.proc = None
        self.proc_run = None
        self.stopping = None      # the run a Stop was sent to: a second Stop is not sent again (it would cut the teardown)
        self.cleaning = None      # {"run", "state": running|done|failed, "stacks"}: one clean-up at a time
        self.lock = threading.Lock()
        self._cache = {}

    # ---------------------------------------------------------------- data
    def _stamp(self):
        """A fingerprint of the target's files: the catalogue, plain words and coverage are rebuilt only when one
        changes (rebuilding took 0.1-0.4 s, on every page load and run opened)."""
        h = []
        for p in sorted(self.target.dir.rglob("*")):
            if "fixtures" in p.parts or "__pycache__" in p.parts or not p.is_file():
                continue
            st = p.stat()
            h.append((str(p), st.st_mtime_ns, st.st_size))
        return hash(tuple(h))

    def _cached(self, name, build):
        stamp = self._stamp()
        hit = self._cache.get(name)
        if hit and hit[0] == stamp:
            return hit[1]
        val = build()
        self._cache[name] = (stamp, val)
        return val

    def catalogue(self):
        return self._cached("catalogue", lambda: lint.load(self.target))

    def plain(self):
        return self._cached("plain", self._plain)

    def _plain(self):
        try:
            return load_plain(self.target)
        except Exception:  # noqa: BLE001  (the lint reports it; the console falls back to the engineer titles)
            return {"scenarios": {}, "rules": {}}

    def meta(self):
        c = self.catalogue()
        cfg = c["target"]
        con = cfg.get("console") or {}
        return {"token": self.token, "target": self.target.name, "sut": str(self.target.sut),
                "title": con.get("title") or f"{self.target.name} harness", "subtitle": con.get("subtitle", ""),
                "suites": con.get("suites", {}), "topology": con.get("topology", {"nodes": [], "edges": []}),
                "components": con.get("components", {}), "metrics": con.get("metrics", []),
                "fault_levels": con.get("fault_levels", {}), "parameters": cfg.get("parameters", {}),
                "states": con.get("states", {}), "say": con.get("say", []), "stop_hints": con.get("stop_hints", []),
                "kinds": con.get("kinds", []), "days": con.get("days", []), "rules": self.plain()["rules"],
                "limits": cfg.get("limits", {}), "profiles": ["ci", "nightly", "drill"],
                "sources": [{"name": x["name"], "when": x.get("when", "checkpoint"), "live": bool(x.get("live")),
                             "optional": bool(x.get("optional")), "type": x.get("type"),
                             "kind": x.get("kind") or ((x.get("map") or {}).get("kind") or {}).get("const")}
                            for x in (cfg.get("trace") or {}).get("sources", [])],
                "profile_runners": {k: v.get("runner") for k, v in (cfg.get("profiles") or {}).items() if v.get("runner")},
                "runner": os.environ.get("HARNESS_RUNNER"), "reports": str(self.reports), "stopping": self.stopping,
                "active": self.proc_run if self.proc and self.proc.poll() is None else None}

    def catalogue_doc(self):
        return self._cached("catalogue_doc", self._catalogue_doc)

    def _catalogue_doc(self):
        c = self.catalogue()
        groups = c["groups"]["groups"]
        scen = []
        for s in c["scenarios"].values():
            if not isinstance(s, dict):
                continue
            g = (s.get("driver") or {}).get("group")
            scen.append({k: s.get(k) for k in ("id", "title", "suite", "tags", "classes", "env", "implemented", "profiles",
                                                "preset", "gap", "fault_level", "no_rerun", "aliases", "timeout_s")}
                        | {"oracle": (s.get("then") or {}).get("oracle", []), "refs": s.get("refs", {}), "group": g,
                           "stack": groups[g]["stack"] if g in groups else None,
                           "given": (s.get("then") or {}).get("given") or s.get("given"),
                           "case": (s.get("driver") or {}).get("case")})
        words = self.plain()["scenarios"]
        for s in scen:
            w = words.get(s["id"]) or {}
            s.update(plain_title=w.get("title") or s["title"], why=w.get("why") or "", steps=w.get("steps") or [])
        cov = lint.lint(self.target)[2]
        return {"scenarios": sorted(scen, key=lambda x: x["id"]), "stacks": c["groups"]["stacks"],
                "groups": {k: {"stack": v["stack"], "order": v.get("order", 0), "kind": v.get("kind", "driver")} for k, v in groups.items()},
                "classes": {k: v["title"] for k, v in c["classes"]["classes"].items()},
                "always": c["classes"].get("always", []),
                "coverage": [{"item": k, "title": it.get("title", ""), "gap": it.get("gap"),
                              "implemented": cov["implemented"][k], "planned": cov["planned"][k]}
                             for k, it in sorted(cov["items"].items())]}

    def presets_doc(self):
        out = []
        for name, p in presets.load_presets(self.target).items():
            out.append({"name": name, "builtin": p["_builtin"], "base": name if p["_builtin"] else p.get("base"),
                        "title": p.get("title", ""), "description": p.get("description", ""), "source": p.get("source"),
                        "values": p.get("values") if p["_builtin"] else p.get("overrides", {}),
                        "saved_by": p.get("saved_by"), "saved_at": p.get("saved_at"), "config_hash": p.get("config_hash"),
                        "path": p["_path"].relative_to(self.target.harness).as_posix()})
        return out

    def resolve_doc(self, preset, sets):
        try:
            r = presets.resolve(self.target, preset or None, presets.parse_sets(sets))
        except presets.PresetError as e:
            return {"error": str(e)}
        return {k: r[k] for k in ("name", "base", "builtin", "values", "origins", "env", "config_hash")}

    def save_preset(self, body):
        import runner      # lazy: runner imports this module for --watch
        try:
            chash, _ = runner.config_hash(self.target.sut, self.target.config_files)
            sets = body.get("sets") or {}
            if not isinstance(sets, dict):
                raise presets.PresetError("sets must be an object of KEY: VALUE")
            path = presets.save(self.target, str(body.get("name", "")).strip(), body.get("base"),
                                {str(k): v for k, v in sets.items()}, str(body.get("description", ""))[:200],
                                saved_by=os.environ.get("USER", "console"), force=bool(body.get("force")),
                                config_hash=chash)
        except presets.PresetError as e:
            return 400, {"error": str(e)}
        return 200, {"saved": path.relative_to(self.target.harness).as_posix()}

    def run_dir(self, run_id):
        if not RUN_ID_RE.match(run_id or "") or ".." in run_id:
            return None
        d = self.reports / run_id
        return d if d.is_dir() else None

    def runs(self):
        out = []
        if not self.reports.is_dir():
            return out
        for d in self.reports.iterdir():
            m = read_json(d / "manifest.json") if d.is_dir() else None
            if not m:
                continue
            live = (d / "live.jsonl").exists()
            out.append({"id": d.name, "state": m.get("state") or ("finished" if m.get("verdict") else "planned"),
                        "verdict": m.get("verdict"), "profile": m.get("profile"),
                        "preset": (m.get("preset") or {}).get("name"), "started": m.get("started"),
                        "finished": m.get("finished"), "selected": len(m.get("selected", [])),
                        "commit": m.get("commit"), "live": live, "dry_run": not (d / "results.json").exists() and not live and m.get("state") != "running",
                        "empty": m.get("empty"), "void": m.get("void"), "name": m.get("name"), "step": m.get("step"),
                        "change": m.get("change")})
        return sorted(out, key=lambda r: r.get("started") or "", reverse=True)

    def run_doc(self, d):
        m = read_json(d / "manifest.json", {})
        res = read_json(d / "results.json")
        cat = {s["id"]: s for s in self.catalogue_doc()["scenarios"]}
        results = None
        if res:
            raw = res.get("results", res)
            results = []
            for sid, r in sorted(raw.items()):
                s = cat.get(sid, {})
                results.append({"id": sid, "status": r.get("status"), "reason": r.get("reason", ""),
                                "group": r.get("group"), "case": r.get("case"), "suite": s.get("suite"),
                                "title": s.get("title"), "oracle": s.get("oracle", []), "env": s.get("env"),
                                "selected": r.get("selected", True), "seconds": r.get("seconds")})
        cov_md = (d / "coverage-matrix.md").read_text() if (d / "coverage-matrix.md").exists() else ""
        return {"id": d.name, "manifest": m, "results": results, "oracle": read_json(d / "oracle.json"),
                "junit": junit_summary(d / "junit.xml"), "coverage": markdown_table(cov_md),
                "summary": (d / "summary.md").read_text() if (d / "summary.md").exists() else None,
                "baseline": (d / "baseline-diff.md").read_text() if (d / "baseline-diff.md").exists() else None,
                "live": (d / "live.jsonl").exists(),
                "files": sorted(f.name for f in d.iterdir() if f.name in REPORT_FILES),
                "logs": sorted(f.name for f in (d / "logs").glob("*.log")) if (d / "logs").is_dir() else []}

    # ---------------------------------------------------------------- starting runs
    def start_run(self, body):
        cat = self.catalogue()
        args = ["--target", str(self.target.dir), "--reports", str(self.reports)]
        if os.environ.get("HARNESS_SUT_ROOT") is None:
            args += ["--sut", str(self.target.sut)]
        prof = body.get("profile")
        if prof:
            if prof not in ("ci", "nightly", "drill"):
                return 400, {"error": f"unknown profile {prof!r}"}
            args += ["--profile", prof]
        suites = [s for s in body.get("suites") or [] if s]
        known_suites = {s["suite"] for s in cat["scenarios"].values() if isinstance(s, dict)}
        if set(suites) - known_suites:
            return 400, {"error": f"unknown suite: {', '.join(sorted(set(suites) - known_suites))}"}
        if suites:
            args += ["--suite", ",".join(suites)]
        ids = [s for s in body.get("scenarios") or [] if s]
        known = {s["id"] for s in cat["scenarios"].values() if isinstance(s, dict)}
        if set(ids) - known:
            return 400, {"error": f"unknown scenario: {', '.join(sorted(set(ids) - known)[:5])}"}
        if ids:
            args += ["--scenario", ",".join(ids)]
        sets = body.get("sets") or {}
        if body.get("preset") or sets:
            r = self.resolve_doc(body.get("preset"), [f"{k}={v}" for k, v in sets.items()])
            if "error" in r:
                return 400, r
            if body.get("preset"):
                args += ["--preset", body["preset"]]
            for k, v in sets.items():
                args += ["--set", f"{k}={v}"]
        if not (prof or suites or ids or body.get("preset")):
            return 400, {"error": "choose a profile, suites, scenarios or a preset"}
        if body.get("seed") not in (None, ""):
            try:
                args += ["--seed", str(int(body["seed"]))]
            except (TypeError, ValueError):
                return 400, {"error": "seed must be an integer"}
        if body.get("dry_run"):
            args.append("--dry-run")
        if body.get("step") and not body.get("dry_run"):
            args.append("--step")
        if str(body.get("name") or "").strip():
            args += ["--name", " ".join(str(body["name"]).split())[:80]]
        if body.get("no_trace"):
            args.append("--no-trace")
        with self.lock:
            if self.proc and self.proc.poll() is None:
                return 409, {"error": f"run {self.proc_run} is still going; stop it first"}
            if self.cleaning and self.cleaning["state"] == "running":
                return 409, {"error": "a clean-up is still going; wait for it to finish"}
            run_id = time.strftime("%Y-%m-%dT%H%M%S", time.gmtime()) + "-console"
            out = self.reports / run_id
            out.mkdir(parents=True, exist_ok=True)
            log = open(out / "console.log", "w")
            self.proc = subprocess.Popen(self.runner_cmd + args + ["--run-id", run_id], cwd=str(self.target.sut),
                                         stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            log.close()                       # the child keeps its own handle
            self.proc_run = run_id
            proc, dry = self.proc, bool(body.get("dry_run"))
        if not dry:   # when the run ends, however it ends, clean up its stacks (the same as pressing Clean up)
            threading.Thread(target=self._clean_after, args=(proc, run_id), daemon=True).start()
        return 200, {"run": run_id, "args": args}

    def cleanup(self, run_id, auto=False):
        """Tear down the stacks of a run's plan with the target's own teardown commands (groups.yaml `stacks`): pressed
        in the console, or automatically when a run this console started ends (auto). Teardowns are idempotent, so a
        stack the runner already removed costs one quick command. Nothing else is removed. One at a time, never while a
        run is going; output in logs/cleanup-<stack>.log."""
        d = self.run_dir(run_id)
        if not d:
            return 404, {"error": "run not found"}
        stacks = self.catalogue()["groups"]["stacks"]
        plan = [p.get("stack") for p in (read_json(d / "manifest.json", {}).get("plan") or [])]
        todo = [(n, stacks[n]["teardown"]) for n in dict.fromkeys(plan) if n in stacks and stacks[n].get("teardown")]
        if not todo:
            return 400, {"error": "this run has no stack to clean up"}
        with self.lock:
            if self.proc and self.proc.poll() is None:
                return 409, {"error": f"run {self.proc_run} is still going; stop it first"}
            if self.cleaning and self.cleaning["state"] == "running":
                return 409, {"error": "a clean-up is already going"}
            self.cleaning = {"run": run_id, "state": "running", "stacks": [n for n, _ in todo], "auto": auto}
        env = dict(os.environ, HARNESS_TARGET_DIR=str(self.target.dir))
        (d / "logs").mkdir(exist_ok=True)

        def work():
            ok = True
            for name, cmd in todo:
                with open(d / "logs" / f"cleanup-{name}.log", "w") as log:
                    try:
                        rc = subprocess.run(["bash", "-c", cmd], cwd=str(self.target.sut), env=env, stdout=log,
                                            stderr=subprocess.STDOUT, timeout=900).returncode
                    except (OSError, subprocess.TimeoutExpired) as e:
                        log.write(f"\nclean-up did not finish: {e}\n")
                        rc = 1
                ok = ok and rc == 0
            self.cleaning["state"] = "done" if ok else "failed"
        threading.Thread(target=work, daemon=True).start()
        return 200, dict(self.cleaning)

    def _clean_after(self, proc, run_id):
        proc.wait()
        for _ in range(60):   # the lock is free once the run is over; a clean-up already going finishes first
            code, doc = self.cleanup(run_id, auto=True)
            if code != 409:
                return
            time.sleep(5)

    def cleanup_state(self, run_id):
        c = self.cleaning
        return 200, (dict(c) if c and c["run"] == run_id else {"run": run_id, "state": "none"})

    def step_run(self, run_id, what):
        """Step mode: release the next batch ("next") or play the rest ("auto") of a run this console started."""
        with self.lock:
            if not self.proc or self.proc_run != run_id or self.proc.poll() is not None:
                return 404, {"error": "no running run of this console with that id"}
            (self.reports / run_id / what).write_text("")
        return 200, {"run": run_id, what: True}

    def stop_run(self, run_id):
        with self.lock:
            if not self.proc or self.proc_run != run_id or self.proc.poll() is not None:
                return 404, {"error": "no running run of this console with that id"}
            if self.stopping == run_id:
                return 200, {"stopping": run_id, "already": True}
            self.stopping = run_id
            try:
                os.killpg(self.proc.pid, 15)
            except (OSError, AttributeError):
                self.proc.terminate()
        return 200, {"stopping": run_id}


class Handler(http.server.BaseHTTPRequestHandler):
    console: Console = None
    server_version = "harness-console"

    def log_message(self, fmt, *a):
        if os.environ.get("HARNESS_CONSOLE_LOG"):
            super().log_message(fmt, *a)

    def _host_ok(self):
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0] if not (self.headers.get("Host") or "").startswith("[") \
            else (self.headers.get("Host") or "").split("]")[0] + "]"
        return host in LOOPBACK

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        data = body if isinstance(body, bytes) else (json.dumps(body, default=str, separators=(",", ":")).encode()
                                                     if ctype.startswith("application/json") else body.encode())
        zipped = len(data) > 16384 and "gzip" in (self.headers.get("Accept-Encoding") or "")
        if zipped:   # traces and the catalogue shrink about 10x; level 5 keeps it fast
            data = gzip.compress(data, compresslevel=5)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if zipped:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "loopback host only"})
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        c = self.console
        path = u.path
        try:
            if path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            if path in STATIC:
                f, ctype = STATIC[path]
                return self._send(200, (UI / f).read_bytes(), ctype)
            if path == "/api/meta":
                return self._send(200, c.meta())
            if path == "/api/catalogue":
                return self._send(200, c.catalogue_doc())
            if path == "/api/presets":
                return self._send(200, c.presets_doc())
            if path == "/api/resolve":
                return self._send(200, c.resolve_doc((q.get("preset") or [""])[0], q.get("set", [])))
            if path == "/api/runs":
                return self._send(200, c.runs())
            m = re.match(r"^/api/runs/([^/]+)/cleanup$", path)
            if m:
                return self._send(*c.cleanup_state(urllib.parse.unquote(m.group(1))))
            m = re.match(r"^/api/runs/([^/]+)(?:/(trace|events|file|log|evidence|evidence-report\.html)(?:/([^/]+))?)?$", path)
            if m:
                d = c.run_dir(urllib.parse.unquote(m.group(1)))
                if not d:
                    return self._send(404, {"error": "no such run"})
                if not m.group(2):
                    return self._send(200, c.run_doc(d))
                if m.group(2) == "trace":
                    src = d / "live.jsonl" if (d / "live.jsonl").exists() else d / "trace.jsonl"
                    lines, cut = trace_lines(src)
                    body = b'{"source":' + json.dumps(src.name).encode() + b',"truncated":' + (b"true" if cut else b"false") + \
                        b',"events":[' + b",".join(lines) + b"]}"
                    return self._send(200, body)
                if m.group(2) == "log":   # driver and stack logs: logs/<name>.log only
                    name = urllib.parse.unquote(m.group(3) or "")
                    if not re.match(r"^[A-Za-z0-9._-]+\.log$", name) or not (d / "logs" / name).is_file():
                        return self._send(404, {"error": "no such log"})
                    return self._send(200, (d / "logs" / name).read_bytes(), "text/plain; charset=utf-8")
                if m.group(2) in ("evidence", "evidence-report.html"):   # the run's evidence pages (core/evidence.py)
                    sid = urllib.parse.unquote(m.group(3) or "")
                    if sid and not re.match(r"^[A-Za-z0-9._-]+$", sid):
                        return self._send(404, {"error": "no such check"})
                    f = d / "evidence" / f"{sid}.html" if sid else d / "evidence-report.html"
                    if not f.is_file():
                        return self._send(404, {"error": "no evidence yet: it is written when the run finishes"})
                    return self._send(200, f.read_bytes(), "text/html; charset=utf-8")
                if m.group(2) == "file":
                    name = m.group(3) or ""
                    if name not in REPORT_FILES or not (d / name).exists():
                        return self._send(404, {"error": "no such report file"})
                    ctype = "application/json" if name.endswith((".json", ".jsonl")) else \
                        "application/xml" if name.endswith(".xml") else "text/plain; charset=utf-8"
                    return self._send(200, (d / name).read_bytes(), ctype,
                                      {"Content-Disposition": f'inline; filename="{name}"'})
                return self.stream(d, int((q.get("from") or ["0"])[0] or 0))
            return self._send(404, {"error": "not found"})
        except (BrokenPipeError, ConnectionResetError):
            return None

    def stream(self, d, start):
        """SSE: replays the live file from line `start`, then follows it until the run finishes. The file is read from
        where the last read stopped (it was read whole twice a second, 60 MB in a soak), and each tick is one write."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        live = d / "live.jsonl"
        pos, skip, partial, idle = 0, start, b"", 0
        try:
            while True:
                out = []
                if live.exists():
                    try:
                        with open(live, "rb") as f:
                            if os.fstat(f.fileno()).st_size < pos:    # a new file: start over
                                pos, partial = 0, b""
                            f.seek(pos)
                            chunk = f.read(8 << 20)
                            pos = f.tell()
                    except OSError:
                        chunk = b""
                    lines = (partial + chunk).split(b"\n")
                    partial = lines.pop()                             # an unfinished last line waits for the next tick
                    for ln in lines:
                        ln = ln.strip()
                        if not (ln.startswith(b"{") and ln.endswith(b"}")):   # same lines as /trace, so `from` lines up
                            continue
                        if skip:
                            skip -= 1
                            continue
                        out.append(b"event: trace\ndata: " + ln + b"\n\n")
                m = read_json(d / "manifest.json", {})
                if not live.exists() and (m.get("state") == "finished" or m.get("verdict") or idle > 20):
                    if pos == 0 and (d / "trace.jsonl").exists():   # a finished run never seen live: send its trace once
                        lines, _ = trace_lines(d / "trace.jsonl")
                        out.extend(b"event: trace\ndata: " + ln + b"\n\n" for ln in lines[start:])
                    out.append(f"event: end\ndata: {json.dumps({'verdict': m.get('verdict'), 'state': m.get('state')})}\n\n".encode())
                    self.wfile.write(b"".join(out))
                    self.wfile.flush()
                    return
                idle = 0 if live.exists() else idle + 1
                out.append(b": keep-alive\n\n")
                self.wfile.write(b"".join(out))
                self.wfile.flush()
                time.sleep(0.5)
        except (BrokenPipeError, ConnectionResetError):
            return

    def do_POST(self):
        if not self._host_ok():
            return self._send(403, {"error": "loopback host only"})
        if self.headers.get("X-Harness-Token") != self.console.token:
            return self._send(403, {"error": "missing or wrong X-Harness-Token"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(n, 65536)) or b"{}") if n else {}
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._send(400, {"error": "body must be a JSON object"})
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/presets":
            return self._send(*self.console.save_preset(body))
        if path == "/api/runs":
            return self._send(*self.console.start_run(body))
        m = re.match(r"^/api/runs/([^/]+)/stop$", path)
        if m:
            return self._send(*self.console.stop_run(urllib.parse.unquote(m.group(1))))
        m = re.match(r"^/api/runs/([^/]+)/(next|auto)$", path)
        if m:
            return self._send(*self.console.step_run(urllib.parse.unquote(m.group(1)), m.group(2)))
        m = re.match(r"^/api/runs/([^/]+)/cleanup$", path)
        if m:
            return self._send(*self.console.cleanup(urllib.parse.unquote(m.group(1))))
        return self._send(404, {"error": "not found"})


def serve(target, port=8765, reports=None, host="127.0.0.1", background=False):
    """Start the console; returns (server, console). Loopback addresses only."""
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("the console listens on loopback only (127.0.0.1, ::1)")
    con = Console(target, reports)
    handler = type("BoundHandler", (Handler,), {"console": con})
    srv = http.server.ThreadingHTTPServer((host, port), handler)
    srv.daemon_threads = True
    if background:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, con


def main(argv=None):
    ap = argparse.ArgumentParser(prog="console.py")
    ap.add_argument("--target")
    ap.add_argument("--sut")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--reports")
    a = ap.parse_args(argv)
    target = lint.find_target(a.target, a.sut)
    srv, _ = serve(target, a.port, a.reports, a.host)
    print(f"harness console for {target.name}: http://{a.host}:{srv.server_address[1]}/  (Ctrl-C to stop)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
