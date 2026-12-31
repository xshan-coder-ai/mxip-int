#!/usr/bin/env python3
"""Harness runner: selects scenarios from a target's catalogue, runs their driver groups on the right stack in order,
runs the target's oracle, and writes the verdict and reports to <harness>/reports/<run-id>/.

Generic core: commands run inside the SUT root given by the target adapter (or HARNESS_SUT_ROOT); the runner never
writes into the SUT.

Verdict (D-CH52-1, D-CH57-1):
  * a scenario passes only if its driver case passed and no oracle break hit a check listed in its then.oracle;
  * the run passes only if every executed scenario passed and every oracle run was clean (any break fails the run,
    whether or not a scenario lists that check);
  * a failed driver group is re-run once only if none of its executed scenarios is no_rerun; a scenario that then
    passes is `flaky`; payment-path, Gate D and security scenarios (no_rerun) fail on their first failure.

Groups on a shared stack depend on the state earlier groups left (CI order), so by default every earlier group on the
stack runs too (`--no-prereqs` runs only the selected groups, for a stack that is already prepared).
"""
import argparse
import datetime as dt
import fnmatch
import hashlib
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import tempfile
import sys
import threading
import time
from xml.sax.saxutils import escape

HERE = pathlib.Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent))
import lint  # noqa: E402  (target, catalogue loading, case labels, coverage matrix)
import tracer as tracing  # noqa: E402
import presets  # noqa: E402
import classes as change_classes  # noqa: E402

BREAK_RE = re.compile(r"^BREAK (O\d+)\b(.*)$")
STATUSES = ("passed", "failed", "flaky", "not-run", "planned")


# ------------------------------------------------------------------ selection
def select(catalogue, profile=None, suites=None, tags=None, ids=None, env=None, preset_base=None):
    """Scenarios matching every given filter. --scenario ids also match aliases; they bypass the profile filter.
    With only --preset given, the scenarios that declare that built-in preset are selected."""
    out = []
    want_ids = set(ids or [])
    for s in catalogue["scenarios"].values():
        if not isinstance(s, dict):
            continue
        if want_ids:
            if s["id"] not in want_ids and not want_ids & set(s.get("aliases", [])):
                continue
        elif profile and profile not in s["profiles"]:
            continue
        elif preset_base and not (profile or suites or tags) and s.get("preset") != preset_base:
            continue
        if suites and s["suite"] not in suites:
            continue
        if tags and not set(tags) & set(s["tags"]):
            continue
        if env and s["env"] != env:
            continue
        out.append(s)
    return sorted(out, key=lambda s: s["id"])


def preset_guard(target_cfg, base):
    """Refusal message when the target pins this preset (or the built-in a saved preset is based on) to a runner."""
    want = (target_cfg.get("preset_runners") or {}).get(base)
    if want and os.environ.get("HARNESS_RUNNER") != want:
        return (f"preset {base!r} runs only on the {want!r} runner (HARNESS_RUNNER={os.environ.get('HARNESS_RUNNER') or 'unset'}); "
                "refusing to run it here")
    return None


def runner_guard(target_cfg, profile):
    """Refusal message when the target pins this profile to a runner and HARNESS_RUNNER is not that runner."""
    want = ((target_cfg.get("profiles") or {}).get(profile) or {}).get("runner")
    if want and os.environ.get("HARNESS_RUNNER") != want:
        return (f"profile {profile!r} runs only on the {want!r} runner (HARNESS_RUNNER={os.environ.get('HARNESS_RUNNER') or 'unset'}); "
                "refusing to run it here")
    return None


def change_summary(change):
    if change is None:
        return None
    return {k: change[k] for k in ("paths", "classes", "unclassified", "always", "count")}


def empty_run(args, target, catalogue, run_id, out_dir, now, change, planned=()):
    """A selection that is legitimately empty (docs-only change, stack with nothing to run): PASS with reports."""
    out_dir.mkdir(parents=True, exist_ok=True)
    why = []
    if change is not None:
        why.append(f"change classes {', '.join(change['classes']) or 'none'}: no {args.profile or 'ci'} scenarios "
                   f"(always runs: {', '.join(change['always'])}, done by the catalogue job)")
    if args.stack:
        why.append(f"nothing selected on stack {args.stack}")
    if planned:
        why.append(f"{len(planned)} selected scenarios are planned, not implemented: "
                   + ", ".join(f"{s['id']} ({s.get('gap', 'gap')})" for s in planned))
    elif not why:
        why.append(f"no implemented {args.profile} scenarios to run here")
    manifest = {"run_id": run_id, "target": target.name, "started": now.isoformat(), "profile": args.profile,
                "filters": {"suite": args.suite, "tag": args.tag, "scenario": args.scenario, "env": args.env,
                            "stack": args.stack}, "change": change_summary(change), "selected": [s["id"] for s in planned], "plan": [],
                "verdict": "PASS", "empty": "; ".join(why)}
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
    if not args.dry_run:
        (out_dir / "summary.md").write_text(f"# {target.name} harness run {run_id}: PASS (nothing to run)\n\n"
                                           + "".join(f"- {w}\n" for w in why))
        (out_dir / "junit.xml").write_text(f'<?xml version="1.0" encoding="UTF-8"?>\n<testsuites name="{target.name}-harness" '
                                           'tests="0" failures="0" skipped="0"/>\n')
    return manifest, {"verdict": "PASS"}, out_dir


def plan(catalogue, selected, prereqs=True):
    """Ordered list of (stack, [group names]) to execute for the selected implemented scenarios."""
    groups = catalogue["groups"]["groups"]
    by_stack = {}
    for s in selected:
        if s["implemented"]:
            g = s["driver"]["group"]
            by_stack.setdefault(groups[g]["stack"], set()).add(g)
    steps = []
    for stack in sorted(by_stack, key=lambda st: min(groups[g]["order"] for g in by_stack[st])):
        chosen = by_stack[stack]
        top = max(groups[g]["order"] for g in chosen)
        on_stack = sorted((g for g, d in groups.items() if d["stack"] == stack), key=lambda g: groups[g]["order"])
        run = []
        for g in on_stack:
            d = groups[g]
            if d.get("kind") == "oracle":
                continue
            if g in chosen or (prereqs and d["order"] <= top):
                run.append(g)
        # oracle groups: every one inside the executed range, plus the first one after it
        last = max(groups[g]["order"] for g in run)
        oracles = [g for g in on_stack if groups[g].get("kind") == "oracle"]
        inside = [g for g in oracles if groups[g]["order"] < last]
        after = [g for g in oracles if groups[g]["order"] > last][:1]
        run = sorted(run + inside + after, key=lambda g: groups[g]["order"])
        steps.append((stack, run))
    return steps


# ------------------------------------------------------------------ attribution
def label_seen(label, text):
    return re.search(rf"(?<![A-Za-z0-9]){re.escape(label)}(?![A-Za-z0-9])", text) is not None


def attribute(group, rc, output, cases):
    """Per-case result for one group run: {case: 'passed'|'failed'|'not-run'} and a reason for the failure."""
    mode = group.get("report", "headers")
    if rc == 0 and mode != "selftest":
        return {c: "passed" for c in cases}, ""
    tail = last_lines(output)
    if mode == "whole":
        return {c: "failed" for c in cases}, tail
    if mode == "selftest":
        res = {}
        titles = group.get("cases", {})
        for c in cases:
            m = re.search(rf"^== {re.escape(titles.get(c, c))}: (PASS|FAIL)\s*$", output, re.M)
            res[c] = "not-run" if not m else ("passed" if m.group(1) == "PASS" else "failed")
        if rc != 0 and not any(v == "failed" for v in res.values()):
            res = {c: ("failed" if v != "passed" else v) for c, v in res.items()}
        return res, tail
    # headers: the script stops at the first failing case. Position = first output line that names the case;
    # a printed range ("R1-R4: ...") names every case in it, and cases first named on the same line fail together.
    lines = [expand_ranges(x) for x in output.splitlines()]
    positions = {}
    for c in cases:
        first = None
        for label in lint.case_labels(c):
            for i, line in enumerate(lines):
                if label_seen(label, line):
                    first = i if first is None else min(first, i)
                    break
        positions[c] = first
    seen = [c for c in cases if positions[c] is not None]
    if not seen:
        return {c: "failed" for c in cases}, tail     # died before any case: blame all, never pass silently
    failing_line = max(positions[c] for c in seen)
    res = {}
    for c in cases:
        if positions[c] is None or positions[c] > failing_line:
            res[c] = "not-run"
        elif positions[c] == failing_line:
            res[c] = "failed"
        else:
            res[c] = "passed"
    return res, tail


def expand_ranges(line):
    """'R1-R4: x' -> 'R1 R2 R3 R4: x' so each case in a printed range is named."""
    def rep(m):
        p, a, b = m.group(1), int(m.group(2)), int(m.group(3))
        return " ".join(f"{p}{n}" for n in range(a, b + 1)) if 0 < b - a < 50 else m.group(0)
    return re.sub(r"(?<![A-Za-z0-9])([A-Z]+)(\d+)-(?:\1)?(\d+)(?![0-9])", rep, line)


def last_lines(output, n=6):
    lines = [x for x in output.strip().splitlines() if x.strip()]
    fail = [x for x in lines if re.search(r"FAILED|FAIL|ERROR|TIMEOUT|level=error|command not found|"
                                          r"No such file or directory|not installed", x)]
    pick = (fail[-2:] if fail else []) or lines[-n:]
    return " | ".join(x.strip()[:240] for x in pick)


def parse_oracle(output):
    return [{"check": m.group(1), "text": (m.group(1) + m.group(2)).strip()}
            for m in (BREAK_RE.match(x) for x in output.splitlines()) if m]


# ------------------------------------------------------------------ stopping
# A stop (the console's Stop sends SIGTERM to the run's process group; Ctrl-C sends SIGINT) must not leave a stack up:
# the next run's preflight would refuse it. The first signal during a run sets STOP: the current command has been
# signalled too and ends, nothing more starts, the remaining scenarios are not run, and every started stack is torn
# down as usual. A second signal, or one outside a run, quits at once.
STEP_WAIT_S = 1800   # step mode: a run left waiting for "Run next" this long is stopped (its stack torn down)
STOP = threading.Event()
ACTIVE = threading.Event()
STOPPED = "stopped by the person running the test"


def on_stop_signal(signum, frame):
    if ACTIVE.is_set() and not STOP.is_set():
        STOP.set()
        print("stopping: the current step ends, then the stack is torn down (signal again to quit at once)",
              file=sys.stderr, flush=True)
        return
    raise KeyboardInterrupt


# ------------------------------------------------------------------ kube context lock
# A stack with `kube_context` (a kind cluster) gets a KUBECONFIG of its own, outside the reports (it holds the cluster's
# client keys) and removed after the stack: the SUT's scripts create the cluster into it, and no other cluster (a
# developer's Docker Desktop or cloud context) is in reach. Before every group the file must exist, name exactly that
# current context, and point only at loopback API servers; otherwise the stack stops.
LOOPBACK_API = re.compile(r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?/?$")


def kube_context_problem(path, want):
    try:
        import yaml
        cfg = yaml.safe_load(pathlib.Path(path).read_text()) or {}
    except (OSError, ValueError) as e:
        return f"no kubeconfig for the lab cluster {want} ({type(e).__name__}); was the cluster created?"
    cur = cfg.get("current-context")
    if cur != want:
        return f"kube context {cur!r} is not the lab cluster {want!r}"
    servers = [(c.get("cluster") or {}).get("server", "") for c in cfg.get("clusters") or []]
    far = [x for x in servers if not LOOPBACK_API.match(x or "")]
    if far or not servers:
        return f"kubeconfig points at a non-lab API server: {', '.join(far) or 'none'}"
    return None


# ------------------------------------------------------------------ image inventory
# A stack's `inventory` command prints one line per running part: "<part> <image:tag> <id>". The images are recorded
# in the manifest (not in the config hash), and floating tags (latest, or a bare major such as 4-management-alpine
# or 18-alpine) are flagged: the same config can then run a different image on another day.
FLOATING = re.compile(r"^(latest|\d+)(-[A-Za-z][\w.-]*)?$")


def parse_inventory(out):
    rows = []
    for ln in (out or "").splitlines():
        parts = ln.split()
        if len(parts) < 2 or ":" not in parts[1] and "@" not in parts[1]:
            continue
        image = parts[1]
        tag = image.rsplit("@", 1)[0].rsplit("/", 1)[-1].partition(":")[2] or "latest"
        rows.append({"part": parts[0], "image": image, "id": parts[2] if len(parts) > 2 else None,
                     "floating": "@" not in image and bool(FLOATING.match(tag))})
    return sorted(rows, key=lambda r: r["part"])


# ------------------------------------------------------------------ execution
def default_exec(command, cwd, env, timeout, log_path, on_line=None):
    """Run one shell command, stream its output (on_line(ms, line) per line, for case timing), tee it to log_path,
    return (rc, output, seconds)."""
    t0 = time.monotonic()
    lines = []
    p = subprocess.Popen(["bash", "-o", "pipefail", "-c", command], cwd=cwd, env=env, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, bufsize=1)
    timer = threading.Timer(timeout, p.kill)
    timer.start()
    try:
        for line in p.stdout:
            lines.append(line)
            if on_line:
                on_line(int(time.time() * 1000), line.rstrip("\n"))
        rc = p.wait()
    finally:
        timed_out = not timer.is_alive() and p.returncode not in (0, None) and time.monotonic() - t0 >= timeout
        timer.cancel()
    out = "".join(lines)
    if timed_out:
        rc = 124
        out += f"\nTIMEOUT after {timeout} s"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(out)
    return rc, out, round(time.monotonic() - t0, 1)


def config_hash(root, patterns):
    try:
        tracked = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True, check=True).stdout.split()
    except Exception:
        tracked = [p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()]
    files = sorted(f for f in tracked if any(fnmatch.fnmatch(f, pat) for pat in patterns))
    h = hashlib.sha256()
    for f in files:
        h.update(f.encode() + b"\0" + (root / f).read_bytes() + b"\0")
    return "sha256:" + h.hexdigest()[:16], files


def git_commit(root):
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, check=True).stdout.strip()
    except Exception:
        return "unknown"


TAG_A = ["Amber", "Brave", "Calm", "Clever", "Copper", "Crimson", "Daring", "Eager", "Gentle", "Golden", "Happy", "Jade",
         "Lucky", "Mellow", "Nimble", "Noble", "Quiet", "Rapid", "Silver", "Steady", "Sunny", "Swift", "Teal", "Witty"]
TAG_B = ["Badger", "Beaver", "Crane", "Dolphin", "Falcon", "Fox", "Gecko", "Hare", "Heron", "Ibis", "Koala", "Lynx",
         "Marten", "Otter", "Owl", "Panda", "Puffin", "Raven", "Robin", "Seal", "Swan", "Tiger", "Wombat", "Wren"]
PROFILE_WORDS = {"ci": "Full check", "nightly": "Nightly check", "drill": "Disaster drill"}


def friendly_name(args, selected, resolved, run_id, target):
    """A name people can say: what the run does, then a two-word tag that tells two runs of the same kind apart
    ("Replay: A normal payment goes through · Swift Otter"). --name wins. The run id (its folder) stays the timestamp."""
    if getattr(args, "name", None):
        return " ".join(str(args.name).split())[:80]
    h = int(hashlib.sha1(run_id.encode()).hexdigest(), 16)
    tag = f"{TAG_A[h % len(TAG_A)]} {TAG_B[(h // len(TAG_A)) % len(TAG_B)]}"
    impl = [s for s in selected if s.get("implemented")]
    plain = {}
    try:
        import evidence
        plain = evidence.load_plain(target)
    except Exception:
        pass
    title = lambda s: (plain.get(s["id"]) or {}).get("title") or s.get("title") or s["id"]
    if getattr(args, "prep", False):
        what = "Warm-up"
    elif getattr(args, "plan", None):
        plans = {}
        try:
            import yaml
            plans = (yaml.safe_load((target.dir / "plans.yaml").read_text()) or {}).get("plans") or {}
        except Exception:
            pass
        what = " + ".join((plans.get(p) or {}).get("title", p) for p in args.plan)
    elif args.scenario and len(impl) == 1:
        what = f"Replay: {title(impl[0])}"
    elif args.scenario:
        what = f"Replay of {len(impl)} checks"
    elif resolved:
        what = f"Stress: {resolved['name']}"
    elif args.profile:
        what = PROFILE_WORDS.get(args.profile, args.profile)
    elif args.suite:
        what = " + ".join(x.replace("-", " ").capitalize() for s in args.suite for x in s.split(","))
    else:
        what = f"{len(impl)} checks"
    return f"{what} · {tag}"[:100]


def run(args, target, executor=default_exec, now=None):
    catalogue = lint.load(target)
    root = target.sut
    now = now or dt.datetime.now(dt.timezone.utc)
    run_id = args.run_id or now.strftime("%Y-%m-%dT%H%M%S")
    out_dir = pathlib.Path(args.reports or target.harness / "reports") / run_id
    groups = catalogue["groups"]["groups"]
    stacks = catalogue["groups"]["stacks"]
    try:
        resolved = presets.resolve(target, args.preset, presets.parse_sets(args.overrides)) \
            if (args.preset or args.overrides) else None
    except presets.PresetError as e:
        raise SystemExit(f"preset error: {e}")
    guard = runner_guard(catalogue["target"], args.profile) or (preset_guard(catalogue["target"], resolved["base"]) if resolved else None)
    if guard and not args.dry_run:
        raise SystemExit(guard)
    if getattr(args, "plan", None):   # a named plan is its scenario list (plans.yaml), added to any --scenario
        plans = (catalogue.get("plans") or {}).get("plans") or {}
        missing = [p for p in args.plan if p not in plans]
        if missing:
            raise SystemExit(f"unknown test plan: {', '.join(missing)} (known: {', '.join(sorted(plans)) or 'none'})")
        args.scenario = list(dict.fromkeys((args.scenario or []) + [i for p in args.plan for i in plans[p]["scenarios"]]))
    selected = select(catalogue, args.profile, args.suite, args.tag, args.scenario, args.env,
                      resolved["base"] if resolved else None)
    exclude = ((catalogue["target"].get("profiles") or {}).get(args.profile) or {}).get("exclude_profiles", [])
    if exclude and not args.scenario:   # e.g. drill minus what the PR CI already runs (option (a))
        selected = [s for s in selected if not set(s["profiles"]) & set(exclude)]
    change = None
    if args.changed_from is not None or args.files is not None:
        paths = args.files if args.files is not None else change_classes.changed_files(root, args.changed_from)
        change = change_classes.decide(target, paths, args.profile or "ci")
        keep = set(change["scenarios"])
        selected = [s for s in selected if s["id"] in keep]
    if args.stack:
        if args.stack not in stacks:
            raise SystemExit(f"unknown stack {args.stack!r}; stacks: {', '.join(stacks)}")
        selected = [s for s in selected if s["implemented"] and groups[s["driver"]["group"]]["stack"] == args.stack]
    if not any(s["implemented"] for s in selected) and (change is not None or args.stack or exclude):
        return empty_run(args, target, catalogue, run_id, out_dir, now, change, [s for s in selected])
    if not selected:
        raise SystemExit("nothing selected: check --profile, --suite, --tag, --scenario or --preset")
    if args.scenario:
        found = {s["id"] for s in selected} | {a for s in selected for a in s.get("aliases", [])}
        unknown = [x for x in args.scenario if x not in found]
        if unknown:
            raise SystemExit(f"unknown scenario id or alias: {', '.join(unknown)}")
    steps = plan(catalogue, selected, prereqs=not args.no_prereqs)
    chash, cfiles = config_hash(root, target.config_files)
    manifest = {
        "run_id": run_id, "target": target.name, "sut": str(root), "started": now.isoformat(), "commit": git_commit(root),
        "profile": args.profile,
        "filters": {"suite": args.suite, "tag": args.tag, "scenario": args.scenario, "plan": getattr(args, "plan", None),
                    "env": args.env, "stack": args.stack},
        "change": change_summary(change),
        "seed": args.seed, "repeat": args.repeat, "prereqs": not args.no_prereqs, "step": bool(args.step), "warm": bool(args.warm), "prep": bool(args.prep),
        "config_hash": chash, "config_files": cfiles,
        "selected": [s["id"] for s in selected],
        "plan": [{"stack": st, "env": stacks[st]["env"], "groups": [{"group": g, "command": groups[g]["command"]} for g in gs]}
                 for st, gs in steps],
        "preset": None,
    }
    manifest["name"] = friendly_name(args, selected, resolved, run_id, target)
    void = None
    if resolved:
        seed_from_preset = args.seed is None and "seed" in resolved["values"]
        manifest["preset"] = {"name": resolved["name"], "base": resolved["base"], "values": resolved["values"],
                              "origins": resolved["origins"], "env": {k: v for k, v in resolved["env"].items()
                                                                     if not k.startswith("HARNESS_PARAM_")},
                              "config_hash": resolved["config_hash"]}
        if seed_from_preset:
            manifest["seed"] = resolved["values"]["seed"]
        if resolved["config_hash"] and resolved["config_hash"] != chash:
            void = (f"preset {resolved['name']!r} was saved on config {resolved['config_hash']}, this run is on {chash}: "
                    "the run is void (D-CH52-1); re-save the preset on the current configuration")
            manifest["void"] = void
    if manifest["seed"] is None:
        manifest["seed"] = 4711
    if args.dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
        return manifest, None, out_dir

    env = dict(os.environ, HARNESS_RUN_ID=run_id, HARNESS_SEED=str(manifest["seed"]), HARNESS_REPORTS=str(out_dir),
               HARNESS_TARGET_DIR=str(target.dir))   # target-owned helpers, wherever the harness was copied
    if resolved:                       # only with --preset or --set: otherwise the drivers keep their own defaults
        env.update(resolved["env"])
        env["HARNESS_SEED"] = str(manifest["seed"])
    trace_param = catalogue["target"].get("trace_sample_param")
    if args.trace_sample is None and resolved and trace_param in resolved["values"]:
        args.trace_sample = resolved["values"][trace_param]
    results = {}           # scenario id -> {status, reason, group, case, iterations: [...]}
    group_runs = []        # [{iteration, stack, group, rc, seconds, rerun}]
    oracle_runs = []       # [{iteration, stack, group, breaks, rc, judges: [scenario ids]}]
    col = tracing.Collector(catalogue["target"].get("trace"), root, target.lab_hosts, run_id,
                            enabled=not args.no_trace, sample=args.trace_sample)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "manifest.json").write_text(json.dumps(manifest | {"state": "running"}, indent=2))
    col.open_live(out_dir / "live.jsonl")              # the console tails this over SSE (run.sh --watch)
    col.emit({"iteration": 0, "stack": "-"}, "meta", "run_started",
             detail={"selected": len(selected), "implemented": sum(1 for s in selected if s["implemented"]),
                     "stacks": [st for st, _ in steps], "profile": args.profile, "preset": args.preset})
    windows = []           # (start_ms, end_ms, stack, iteration, scenario, group, case) for trace attribution

    autoplay = {"on": False}

    def wait_for_next(ctx, g, members):
        """Step mode: say which checks come next and wait for the person (<run dir>/next: one batch; <run dir>/auto:
        play the rest). A batch is one group, since a group's script runs its checks together. Returns at once
        without --step. Stop still works while waiting; a wait of STEP_WAIT_S stops the run."""
        if not args.step or autoplay["on"]:
            return
        if (out_dir / "auto").exists():
            autoplay["on"] = True
            col.emit(ctx, "meta", "auto_play")
            return
        col.emit(ctx, "meta", "waiting_next", group=g, detail={"scenarios": [s["id"] for s in members]})
        t0 = time.monotonic()
        while not STOP.is_set():
            if (out_dir / "auto").exists():
                autoplay["on"] = True
                col.emit(ctx, "meta", "auto_play")
                return
            nxt = out_dir / "next"
            if nxt.exists():
                nxt.unlink(missing_ok=True)
                col.emit(ctx, "meta", "next_go", group=g)
                return
            if time.monotonic() - t0 > STEP_WAIT_S:
                col.emit(ctx, "meta", "step_wait_expired", group=g, detail={"seconds": STEP_WAIT_S})
                STOP.set()
                return
            time.sleep(0.3)

    def case_watcher(ctx, g, members):
        """Live start marks for a group's cases (case_started events), so the console knows which checks are running.
        headers: the first output line naming a case starts it. selftest: the first case starts with the group, and each
        "== <title>: PASS|FAIL" line starts the next. whole: the group runs its cases as one, so all start with it.
        Returns (begin, on_line, marks); only headers marks feed trace attribution, as before."""
        mode = groups[g].get("report", "headers")
        labels = {}
        for sc in members:
            for lab in lint.case_labels(sc["driver"]["case"]):
                labels.setdefault(lab, []).append(sc["id"])
        by_case = {}
        for sc in members:
            by_case.setdefault(sc["driver"]["case"], []).append(sc["id"])
        titles = groups[g].get("cases") or {}
        order = [c for c in titles if c in by_case] + sorted(c for c in by_case if c not in titles)
        marks, started = [], set()

        def start(case, sids):
            for sid in sids:
                if sid not in started:
                    started.add(sid)
                    col.emit(ctx, "step", "case_started", group=g, case=case, scenario=sid, detail={"scenarios": sids})

        def begin():
            if mode == "whole":
                for c in order:
                    start(c, by_case[c])
            elif mode == "selftest" and order:
                start(order[0], by_case[order[0]])

        def on_line(ms, line):
            if mode == "selftest":
                for i, c in enumerate(order[:-1]):
                    if re.match(rf"^== {re.escape(titles.get(c, c))}: (PASS|FAIL)\s*$", line.strip()):
                        start(order[i + 1], by_case[order[i + 1]])
                return
            if mode != "headers" or not labels:
                return
            x = expand_ranges(line)
            for lab, sids in labels.items():
                if lab not in {m[1] for m in marks} and label_seen(lab, x):
                    marks.append((ms, lab, sids))
                    start(lab, sids)
        return begin, on_line, marks

    by_group = {}
    for s in catalogue["scenarios"].values():
        if isinstance(s, dict) and s["implemented"]:
            by_group.setdefault(s["driver"]["group"], []).append(s)
    base_env = env
    preset_keys = set((resolved or {}).get("env") or {})
    ACTIVE.set()
    for it in range(1, args.repeat + 1):
        for stack, gs in steps:
            st = stacks[stack]
            # The stack's own configuration (`vars`) (e.g. a short finality window), as the SUT's CI sets it for that job;
            # applied to setup, groups and teardown of this stack only. A preset's driver variables win on overlap.
            env = dict(base_env, **{k: str(v) for k, v in (st.get("vars") or {}).items() if k not in preset_keys})
            kube_dir = None
            if st.get("kube_context"):
                kube_dir = tempfile.mkdtemp(prefix="harness-kube-")
                env["KUBECONFIG"] = os.path.join(kube_dir, "config")
            setup = st.get("setup")
            pending = []          # scenarios waiting for the next oracle on this stack
            stack_ok = True
            skipped = STOP.is_set()   # stopped before this stack began: start nothing, tear down nothing
            if skipped:
                stack_ok = False
            ctx = {"run": run_id, "iteration": it, "stack": stack, "env": st.get("env")}
            col.emit(ctx, "meta", "stack_started", detail={"env": st.get("env"), "groups": gs,
                                                            "vars": sorted(st.get("vars") or {})})
            stack_reason = STOPPED if skipped else "stack setup failed"
            pre = st.get("preflight")
            if pre and not skipped and not args.warm:   # e.g. no stack left up by an earlier run: refuse early with the reason instead of failing later
                rc, out, secs = executor(pre, root, env, 120, out_dir / "logs" / f"{it}-{stack}-preflight.log")
                group_runs.append({"iteration": it, "stack": stack, "group": "(preflight)", "rc": rc, "seconds": secs, "rerun": False})
                if rc != 0:
                    stack_ok = False
                    stack_reason = "preflight: " + " ".join((out or "").split())[:300]
                    col.emit(ctx, "meta", "preflight_failed", detail={"reason": stack_reason[:200]})
            if stack_ok and setup and not args.warm and not any(groups[g]["command"] == setup for g in gs):
                rc, out, secs = executor(setup, root, env, args.timeout, out_dir / "logs" / f"{it}-{stack}-setup.log")
                group_runs.append({"iteration": it, "stack": stack, "group": "(setup)", "rc": rc, "seconds": secs, "rerun": False})
                stack_ok = rc == 0
                if STOP.is_set():
                    stack_ok, stack_reason = False, STOPPED
            col.start_polling(ctx)
            for g in gs:
                if STOP.is_set() and stack_ok:
                    stack_ok, stack_reason = False, STOPPED
                if stack_ok and st.get("kube_context") and (not setup or any(x["group"] in ("(setup)", gs[0]) for x in group_runs
                                                                              if x["stack"] == stack and x["iteration"] == it)):
                    why_not = kube_context_problem(env["KUBECONFIG"], st["kube_context"])
                    if why_not:   # never let a group reach a cluster that is not the lab's
                        stack_ok, stack_reason = False, "lab cluster lock: " + why_not
                        col.emit(ctx, "meta", "kube_context_refused", detail={"reason": why_not[:200]})
                d = groups[g]
                cwd = root / d["workdir"] if d.get("workdir") else root
                members = by_group.get(g, [])
                if d.get("kind") == "oracle":
                    if not stack_ok:
                        continue
                    col.checkpoint(ctx)           # read the sources while this site's data is still reachable
                    rc, out, secs = executor(d["command"], cwd, env, args.timeout, out_dir / "logs" / f"{it}-{g}.log")
                    brk = parse_oracle(out)
                    if rc != 0 and not brk:
                        brk = [{"check": "ORACLE", "text": "oracle did not complete: " + last_lines(out)}]
                    for b in brk:
                        col.emit(ctx, "oracle", "break", component="oracle", group=g,
                                 detail={"check": b["check"], "text": b["text"][:200]})
                    col.emit(ctx, "oracle", "oracle_failed" if brk else "oracle_clean", component="oracle", group=g,
                             detail={"breaks": len(brk), "judges": len(pending)})
                    oracle_runs.append({"iteration": it, "stack": stack, "group": g, "rc": rc, "seconds": secs,
                                        "breaks": brk, "judges": [s["id"] for s in pending]})
                    for s in pending:
                        hit = [b for b in brk if b["check"] in s["then"]["oracle"]]
                        if hit:
                            r = results[s["id"]]
                            r["status"] = "failed"
                            r["reason"] = "; ".join(b["text"] for b in hit)[:600]
                            r["oracle_failed"] = sorted({b["check"] for b in hit})
                    pending = []
                    continue
                if not stack_ok:
                    for s in members:
                        results.setdefault(s["id"], {}).update(status="not-run", reason=stack_reason, group=g,
                                                               case=s["driver"]["case"])
                    continue
                if args.warm and setup and d["command"] == setup:   # the warm-up ran it; rerunning it needs a fresh Prep
                    for s in members:
                        results[s["id"]] = {"status": "not-run", "reason": "part of the warm-up (Prep): play it by preparing again",
                                            "group": g, "case": s["driver"]["case"], "selected": s["id"] in manifest["selected"]}
                    continue
                wait_for_next(ctx, g, members)
                if STOP.is_set():         # stopped while waiting for "Run next": this batch and the rest do not run
                    stack_ok, stack_reason = False, STOPPED
                    for s in members:
                        results[s["id"]] = {"status": "not-run", "reason": STOPPED, "group": g, "case": s["driver"]["case"],
                                            "selected": s["id"] in manifest["selected"]}
                    continue
                cases = sorted({s["driver"]["case"] for s in members}) or ["(group)"]
                begin, on_line, marks = case_watcher(ctx, g, members)
                g_start = tracing.now_ms()
                col.emit(ctx, "meta", "group_started", group=g, detail={"scenarios": [s["id"] for s in members]})
                begin()
                rc, out, secs = executor(d["command"], cwd, env, args.timeout, out_dir / "logs" / f"{it}-{g}.log",
                                         on_line=on_line)
                if STOP.is_set():         # the stop signal ended this group too: its cases did not run to the end
                    group_runs.append({"iteration": it, "stack": stack, "group": g, "rc": rc, "seconds": secs, "rerun": False})
                    col.emit(ctx, "meta", "group_finished", group=g, detail={"rc": rc, "seconds": secs, "stopped": True})
                    stack_ok, stack_reason = False, STOPPED
                    for s in members:
                        results[s["id"]] = {"status": "not-run", "reason": STOPPED, "group": g, "case": s["driver"]["case"],
                                            "selected": s["id"] in manifest["selected"]}
                    continue
                res, why = attribute(d, rc, out, cases)
                rerun = False
                if rc != 0 and members and not any(s["no_rerun"] for s in members):
                    rerun = True
                    rc2, out2, secs2 = executor(d["command"], cwd, env, args.timeout, out_dir / "logs" / f"{it}-{g}-rerun.log",
                                                on_line=on_line)
                    res2, why2 = attribute(d, rc2, out2, cases)
                    res = {c: ("flaky" if res[c] != "passed" and res2[c] == "passed" else res2[c] if res[c] != "passed" else "passed")
                           for c in cases}
                    why = why2 or why
                    secs += secs2
                group_runs.append({"iteration": it, "stack": stack, "group": g, "rc": rc, "seconds": secs, "rerun": rerun})
                g_end = tracing.now_ms()
                marks.sort()
                for i, (ms, lab, sids) in enumerate(marks):
                    end = marks[i + 1][0] - 1 if i + 1 < len(marks) else g_end
                    windows.append((ms, end, stack, it, sids[0], g, lab))
                windows.append((g_start, g_end, stack, it, members[0]["id"] if len(members) == 1 else None, g, None))
                col.emit(ctx, "meta", "group_finished", group=g, detail={"rc": rc, "seconds": secs, "rerun": rerun})
                if rc != 0 and d.get("order", 0) == 0 and setup and d["command"] == setup:
                    stack_ok = False      # the baseline is the stack setup: nothing after it can run
                for s in members:
                    status = res.get(s["driver"]["case"], "not-run")
                    prev = results.get(s["id"])
                    if prev and prev.get("status") in ("failed",) and it > 1:
                        status = "failed"   # --repeat: a failure in any iteration stays
                    results[s["id"]] = {"status": status, "reason": why if status == "failed" else "",
                                        "group": g, "case": s["driver"]["case"], "selected": s["id"] in manifest["selected"]}
                    if status in ("passed", "failed", "flaky"):   # case_passed too: the console counts live
                        col.emit(ctx, "step", f"case_{status}", group=g, case=s["driver"]["case"], scenario=s["id"],
                                 detail={"reason": why[:200]} if status != "passed" else None)
                    pending.append(s)
            if not stack_reason.startswith("preflight:") and not skipped:   # a refused stack is not ours: read nothing from it
                col.checkpoint(ctx)   # always otherwise: a failed stack's journal and mock records are the evidence most needed
            col.stop_polling()
            col.emit(ctx, "meta", "stack_finished", detail={"ok": stack_ok})
            preflight_refused = stack_reason.startswith("preflight:")
            any_failed = any(x["rc"] != 0 for x in group_runs if x["iteration"] == it and x["stack"] == stack
                             and x["group"] not in ("(preflight)", "(teardown)", "(diagnostics)"))
            if st.get("inventory") and not preflight_refused and not skipped:
                rc, out, secs = executor(st["inventory"], root, env, 120, out_dir / "logs" / f"{it}-{stack}-inventory.log")
                rows = parse_inventory(out) if rc == 0 else []
                manifest.setdefault("images", {})[stack] = rows
                if rows and any(r["floating"] for r in rows):
                    col.emit(ctx, "meta", "floating_images", detail={"images": sorted({r["image"] for r in rows if r["floating"]})})
            if (not stack_ok or any_failed) and st.get("on_failure") and not preflight_refused and not STOP.is_set():
                # diagnostics of a failed stack (container states and logs) before teardown removes them
                rc, out, secs = executor(st["on_failure"], root, env, 180, out_dir / "logs" / f"{it}-{stack}-diagnostics.log")
                group_runs.append({"iteration": it, "stack": stack, "group": "(diagnostics)", "rc": rc, "seconds": secs, "rerun": False})
            if st.get("teardown") and not args.keep_stack and not args.warm and not preflight_refused and not skipped:   # never tear down a stack we did not start
                rc, out, secs = executor(st["teardown"], root, env, args.timeout, out_dir / "logs" / f"{it}-{stack}-teardown.log")
                group_runs.append({"iteration": it, "stack": stack, "group": "(teardown)", "rc": rc, "seconds": secs, "rerun": False})
            if kube_dir:
                shutil.rmtree(kube_dir, ignore_errors=True)
    ACTIVE.clear()
    for s in selected:
        if not s["implemented"]:
            results[s["id"]] = {"status": "planned", "reason": s.get("gap", ""), "group": None, "case": None, "selected": True}
        else:
            results.setdefault(s["id"], {"status": "not-run", "reason": "not reached", "group": s["driver"]["group"],
                                         "case": s["driver"]["case"], "selected": True})
            results[s["id"]]["selected"] = True
    executed = [r for r in results.values() if r["status"] in ("passed", "failed", "flaky")]
    oracle_clean = all(not o["breaks"] for o in oracle_runs)
    setup_ok = all(g["rc"] == 0 for g in group_runs if g["group"] == "(setup)")
    sel_results = [results[s["id"]] for s in selected]
    verdict = "PASS" if (executed and setup_ok and oracle_clean
                         and not any(r["status"] in ("failed", "not-run") for r in sel_results if r["status"] != "planned")
                         and not any(r["status"] == "failed" for r in results.values())) else "FAIL"
    col.emit({"iteration": 0, "stack": "-"}, "meta", "run_finished",
             detail={"verdict": "VOID" if void else verdict,
                     "counts": {k: sum(1 for r in sel_results if r["status"] == k)
                                for k in ("passed", "failed", "flaky", "not-run", "planned")}})
    col.attribute(windows)
    tstats = col.finish(out_dir / "trace.jsonl")
    problems = tracing.lint_trace(out_dir / "trace.jsonl")
    tstats["lint"] = "PASS" if not problems else problems[:10]
    if problems:
        verdict = "FAIL"           # a trace that breaks its schema or leaks a secret is a harness defect
    if void:
        verdict = "VOID"
    manifest["trace"] = tstats
    manifest["finished"] = dt.datetime.now(dt.timezone.utc).isoformat()
    manifest["group_runs"] = [g | {"log": f"logs/{g['iteration']}-"
                                    + (f"{g['stack']}-{g['group'].strip('()')}" if g["group"].startswith("(") else g["group"])
                                    + ("-rerun" if g.get("rerun") else "") + ".log"} for g in group_runs]
    verdict_doc = {"verdict": verdict, "results": results, "groups": group_runs, "oracle": oracle_runs, "trace": tstats}
    write_reports(out_dir, manifest, verdict_doc, catalogue, selected, target, args)
    return manifest, verdict_doc, out_dir


# ------------------------------------------------------------------ reports
def write_reports(out_dir, manifest, v, catalogue, selected, target, args):
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest["verdict"] = v["verdict"]
    if STOP.is_set():
        manifest["stopped"] = STOPPED
    manifest["state"] = "finished"
    checks = {}
    for o in v["oracle"]:
        for b in o["breaks"]:
            checks.setdefault(b["check"], []).append({"stack": o["stack"], "oracle": o["group"], "text": b["text"]})
    (out_dir / "oracle.json").write_text(json.dumps({
        "clean": not checks, "runs": [{k: o[k] for k in ("iteration", "stack", "group", "rc", "seconds", "judges")} | {"breaks": len(o["breaks"])}
                                      for o in v["oracle"]],
        "breaks_by_check": checks}, indent=2))
    (out_dir / "results.json").write_text(json.dumps(v["results"], indent=2))
    (out_dir / "junit.xml").write_text(junit(v, catalogue, selected))
    (out_dir / "summary.md").write_text(summary(manifest, v, catalogue, selected, args))
    try:   # evidence per check and for the whole run; a fault here is recorded, never hidden
        import evidence
        manifest["evidence"] = {"checks": evidence.build(out_dir, manifest, v, catalogue, selected, target),
                                "report": "evidence-report.html", "per_check": "evidence/<id>.html"}
    except Exception as ex:   # noqa: BLE001
        manifest["evidence"] = {"error": f"{type(ex).__name__}: {ex}"[:300]}
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
    errs, cat, cov = lint.lint(target)
    (out_dir / "coverage-matrix.md").write_text(lint.coverage_markdown(cat, cov))
    (out_dir / "baseline-diff.md").write_text(baseline_diff(out_dir, manifest, v))


def junit(v, catalogue, selected):
    by_suite = {}
    for s in selected:
        by_suite.setdefault(s["suite"], []).append(s)
    secs = {}
    for g in v["groups"]:
        secs[g["group"]] = secs.get(g["group"], 0) + g["seconds"]
    xml = ['<?xml version="1.0" encoding="UTF-8"?>', f'<testsuites name="{escape(catalogue["target"].get("name", "harness"))}-harness" verdict="{v["verdict"]}">']
    for suite in sorted(by_suite):
        ss = by_suite[suite]
        rs = [v["results"][s["id"]] for s in ss]
        fails = sum(r["status"] == "failed" for r in rs)
        skips = sum(r["status"] in ("planned", "not-run") for r in rs)
        xml.append(f'  <testsuite name="{suite}" tests="{len(ss)}" failures="{fails}" skipped="{skips}">')
        for s, r in zip(ss, rs):
            t = secs.get(r.get("group"), 0)
            xml.append(f'    <testcase classname="{suite}" name="{escape(s["id"])}: {escape(s["title"], {chr(34): "&quot;"})}" time="{t}">')
            if r["status"] == "failed":
                broken = ", ".join(r.get("oracle_failed", [])) or "driver"
                xml.append(f'      <failure message="{escape(broken)}: {escape(r["reason"][:300], {chr(34): "&quot;"})}"/>')
            elif r["status"] in ("planned", "not-run"):
                xml.append(f'      <skipped message="{r["status"]}: {escape((r["reason"] or "")[:300], {chr(34): "&quot;"})}"/>')
            elif r["status"] == "flaky":
                xml.append('      <system-out>flaky: passed on the one allowed re-run (D-CH57-1)</system-out>')
            xml.append('    </testcase>')
        xml.append('  </testsuite>')
    xml.append('</testsuites>')
    return "\n".join(xml) + "\n"


def summary(manifest, v, catalogue, selected, args):
    rs = v["results"]
    count = {k: 0 for k in STATUSES}
    for s in selected:
        count[rs[s["id"]]["status"]] += 1
    lines = [f"# {manifest.get('name') or 'Harness run'} ({manifest['run_id']}): **{v['verdict']}**", "",
             "Evidence: `evidence-report.html` (all checks), `evidence/<id>.html` (one check)", "",
             f"Profile `{manifest['profile'] or '-'}` · commit `{manifest['commit'][:10]}` · config `{manifest['config_hash']}` · "
             f"seed {manifest['seed']}" + (f" · repeat {manifest['repeat']}" if manifest["repeat"] > 1 else ""), "",
             "| Selected | Passed | Failed | Flaky | Not run | Planned |", "|---|---|---|---|---|---|",
             f"| {len(selected)} | {count['passed']} | {count['failed']} | {count['flaky']} | {count['not-run']} | {count['planned']} |", ""]
    lines += ["## Suites", "", "| Suite | Passed | Failed | Flaky | Not run | Planned |", "|---|---|---|---|---|---|"]
    suites = sorted({s["suite"] for s in selected})
    for su in suites:
        c = {k: 0 for k in STATUSES}
        for s in selected:
            if s["suite"] == su:
                c[rs[s["id"]]["status"]] += 1
        lines.append(f"| {su} | {c['passed']} | {c['failed']} | {c['flaky']} | {c['not-run']} | {c['planned']} |")
    lines += ["", "## Oracle", ""]
    if not v["oracle"]:
        lines.append("No oracle run in this selection.")
    for o in v["oracle"]:
        lines.append(f"- `{o['group']}` ({o['stack']}): " + ("clean" if not o["breaks"] else f"**{len(o['breaks'])} breaks**"))
        for b in o["breaks"][:20]:
            lines.append(f"  - {b['text'][:300]}")
    fails = [s for s in selected if rs[s["id"]]["status"] == "failed"]
    extra = [sid for sid, r in rs.items() if r["status"] == "failed" and not r.get("selected")]
    if fails or extra:
        lines += ["", "## Failures", ""]
        for s in fails:
            r = rs[s["id"]]
            lines.append(f"- **{s['id']}** ({r.get('group')} / {r.get('case')}): {', '.join(r.get('oracle_failed', [])) or 'driver'} — {r['reason'][:300]}")
            lines.append(f"  - reproduce: `./harness/run.sh --scenario {s['id']} --seed {manifest['seed']}`")
        for sid in extra:
            lines.append(f"- {sid} (prerequisite group): {rs[sid]['reason'][:300]}")
    flaky = [s["id"] for s in selected if rs[s["id"]]["status"] == "flaky"]
    if flaky:
        lines += ["", f"Flaky (passed on the one allowed re-run): {', '.join(flaky)}"]
    t = v.get("trace") or {}
    if t:
        lines += ["", "## Trace", "",
                  f"`trace.jsonl`: {t['events']} events, {t['bytes']:,} bytes; payments sampled 1 in {t['sample']}"
                  + (f" ({t['sampled_out']} events sampled out)" if t.get("sampled_out") else "")
                  + (f"; thinned to the size bound: {t['dropped']}" if t.get("dropped") else "")
                  + f"; trace lint {'PASS' if t.get('lint') == 'PASS' else 'FAIL'}"]
        for name, st in sorted(t.get("sources", {}).items()):
            err = f" — errors: {'; '.join(st['errors'][:2])}" if st["errors"] else ""
            lines.append(f"- source `{name}`: {st['events']} events{err}")
        if t.get("lint") not in (None, "PASS"):
            lines += [f"  - trace lint: {x}" for x in t["lint"][:5]]
    for stack, rows in sorted((manifest.get("images") or {}).items()):
        lines += ["", f"## Images ({stack})", "", "| Part | Image | Id | Floating tag |", "|---|---|---|---|"]
        lines += [f"| {r['part']} | `{r['image']}` | `{(r['id'] or '')[:80]}` | {'**yes**' if r['floating'] else ''} |" for r in rows]
    lines += ["", "## Groups", "", "| Stack | Group | Exit | Seconds | Re-run |", "|---|---|---|---|---|"]
    for g in v["groups"]:
        lines.append(f"| {g['stack']} | {g['group']} | {g['rc']} | {g['seconds']} | {'yes' if g['rerun'] else ''} |")
    return "\n".join(lines) + "\n"


def baseline_diff(out_dir, manifest, v):
    base = None
    for d in sorted(out_dir.parent.iterdir(), reverse=True):
        mf = d / "manifest.json"
        if d == out_dir or not mf.exists():
            continue
        m = json.loads(mf.read_text())
        if m.get("profile") == manifest["profile"] and m.get("verdict") == "PASS" and (d / "results.json").exists():
            base = (d, m)
            break
    if not base:
        return f"# Baseline diff\n\nNo earlier green run of profile `{manifest['profile']}` in {out_dir.parent}.\n"
    d, m = base
    old = json.loads((d / "results.json").read_text())
    lines = [f"# Baseline diff against {m['run_id']} (last green `{manifest['profile']}` run)", "",
             "| Scenario | Then | Now |", "|---|---|---|"]
    changed = 0
    for sid in sorted(set(old) | set(v["results"])):
        a = old.get(sid, {}).get("status", "—")
        b = v["results"].get(sid, {}).get("status", "—")
        if a != b:
            changed += 1
            lines.append(f"| {sid} | {a} | {b} |")
    if not changed:
        lines.append("| (no status changes) | | |")
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ CLI
def parse(argv):
    ap = argparse.ArgumentParser(prog="harness/run.sh", description=__doc__.split("\n")[0])
    ap.add_argument("--profile", choices=["ci", "nightly", "drill"])
    ap.add_argument("--suite", action="append", help="sunny, rainy-edge, rainy-partner, stress, chaos (repeat or comma list)")
    ap.add_argument("--tag", action="append")
    ap.add_argument("--scenario", action="append", help="scenario id or alias (repeat or comma list)")
    ap.add_argument("--plan", action="append", help="a named test plan from the target's plans.yaml (its scenarios, in order)")
    ap.add_argument("--env", choices=["compose", "kind", "dr-compose", "testcontainers", "native"])
    ap.add_argument("--seed", type=int, help="data seed (default: the preset's seed, else 4711)")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--timeout", type=int, default=5400, help="seconds per group")
    ap.add_argument("--no-prereqs", action="store_true", help="run only the selected groups (stack already prepared)")
    ap.add_argument("--keep-stack", action="store_true", help="skip stack teardown")
    ap.add_argument("--warm", action="store_true", help="the stack is already up (the console's Prep): no preflight, no setup, no teardown")
    ap.add_argument("--prep", action="store_true", help="mark this run as the console's warm-up (Prep): the stack setup and its checks")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--step", action="store_true", help="pause before each batch of checks until <run dir>/next appears; <run dir>/auto plays the rest")
    ap.add_argument("--reports", help="report directory (default: <harness>/reports)")
    ap.add_argument("--target", help="target name or directory (default: HARNESS_TARGET or the only target)")
    ap.add_argument("--sut", help="SUT root (default: HARNESS_SUT_ROOT or the target's sut_root)")
    ap.add_argument("--run-id")
    ap.add_argument("--name", help="a friendly name for the run (default: made from what it runs, plus a two-word tag)")
    ap.add_argument("--trace-sample", type=int, help="keep payment events for 1 in N transactions (default: target's)")
    ap.add_argument("--no-trace", action="store_true", help="write no trace sources (runner events only)")
    ap.add_argument("--preset", help="built-in (P1-P6) or saved preset; alone, it selects the scenarios that declare it")
    ap.add_argument("--set", action="append", dest="overrides", metavar="KEY=VALUE", help="override one parameter (repeat)")
    ap.add_argument("--changed-from", metavar="REF", help="select by the change classes of git diff REF...HEAD (D-CH57-1)")
    ap.add_argument("--files", nargs="*", help="select by the change classes of these paths (instead of --changed-from)")
    ap.add_argument("--stack", help="run only the selected scenarios on this stack (one CI job per stack)")
    ap.add_argument("--watch", action="store_true", help="serve the console (core/console.py); with a selection, also run it live")
    ap.add_argument("--port", type=int, default=8765, help="console port for --watch (loopback only)")
    a = ap.parse_args(argv)
    for k in ("suite", "tag", "scenario", "plan"):
        v = getattr(a, k)
        if v:
            setattr(a, k, [x for item in v for x in item.split(",") if x])
    if a.repeat < 1:
        ap.error("--repeat must be at least 1")
    if (a.changed_from is not None or a.files is not None) and not a.profile:
        a.profile = "ci"
    if not (a.profile or a.suite or a.tag or a.scenario or a.plan or a.preset or a.watch):
        ap.error("choose what to run: --profile, --suite, --tag, --scenario, --plan or --preset")
    return a


def watch(args, target):
    """--watch: serve the console; with a selection, run it now (live in the console) and keep serving afterwards."""
    import console
    reports = pathlib.Path(args.reports or target.harness / "reports")
    srv, con = console.serve(target, args.port, reports, background=True)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    selected = args.profile or args.suite or args.tag or args.scenario or getattr(args, "plan", None) or args.preset
    if selected:
        args.run_id = args.run_id or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H%M%S")
        url += f"#/main?run={args.run_id}"
    print(f"console: {url}  (Ctrl-C to stop)", flush=True)
    rc = 0
    try:
        if selected:
            manifest, v, out_dir = run(args, target)
            if not args.dry_run:
                print((out_dir / "summary.md").read_text())
                rc = 0 if v["verdict"] == "PASS" else (3 if v["verdict"] == "VOID" else 1)
            print(f"run {manifest['run_id']} finished; the console keeps serving at {url}", flush=True)
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        print("closing the console: cleaning up anything the lab started…", flush=True)
        con.lab_shutdown()
        srv.shutdown()
    return rc


def main(argv=None):
    args = parse(argv if argv is not None else sys.argv[1:])
    target = lint.find_target(args.target, args.sut)
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, on_stop_signal)
        signal.signal(signal.SIGINT, on_stop_signal)
    errs = lint.lint(target)[0]
    if errs:
        print("catalogue lint failed; fix it first (harness/core/lint.py):", *errs[:10], sep="\n  ")
        return 2
    if args.watch:
        return watch(args, target)
    manifest, v, out_dir = run(args, target)
    if args.dry_run:
        if manifest.get("change"):
            ch = manifest["change"]
            print(f"change: {ch['paths']} paths -> classes {', '.join(ch['classes']) or 'none'}")
        if manifest.get("empty") is not None:
            print(f"dry run {manifest['run_id']}: nothing to run ({manifest['empty']})")
            return 0
        print(f"dry run {manifest['run_id']} (target {target.name}, SUT {target.sut}): {len(manifest['selected'])} scenarios, config {manifest['config_hash']}, seed {manifest['seed']}")
        if manifest.get("preset"):
            print(presets.table(presets.resolve(target, args.preset, presets.parse_sets(args.overrides))))
        if manifest.get("void"):
            print("VOID:", manifest["void"])
        for p in manifest["plan"]:
            print(f"  stack {p['stack']} ({p['env']}):")
            for g in p["groups"]:
                print(f"    {g['group']:<16} {g['command'][:110]}")
        print(f"manifest: {out_dir / 'manifest.json'}")
        return 0
    print((out_dir / "summary.md").read_text())
    print(f"reports: {out_dir}")
    return 0 if v["verdict"] == "PASS" else (3 if v["verdict"] == "VOID" else 1)


if __name__ == "__main__":
    sys.exit(main())
