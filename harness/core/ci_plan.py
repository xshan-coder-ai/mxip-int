#!/usr/bin/env python3
"""CI job matrix for the harness workflow: one job per (selection, stack), computed from the catalogue.

Generic core: names no SUT. Each matrix entry carries the run.sh arguments of one job, so the workflow never hard-codes
stacks or scenario lists.
  pr       --base REF                     change classes of the diff (D-CH57-1); stacks of the selected scenarios
  nightly  [--suite S,...] [--preset P]   the given suites (all profiles, so the full rainy set) and one job per preset
  drill                                   the drill profile (guarded to its runner by the target, see runner_guard)
Presets the target pins to a runner (preset_runners) are left out of the nightly matrix; the lab job runs them.
Output: JSON {"count": n, "include": [{"id", "stack", "env", "args", "timeout"}], "notes": [...]}; with --github-output
also matrix=<json> and count=<n> in $GITHUB_OUTPUT. Entries whose selection has no implemented scenario are dropped.
"""
import argparse
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import classes as change_classes  # noqa: E402
import lint  # noqa: E402
import presets as preset_engine  # noqa: E402
import runner  # noqa: E402

TIMEOUT_MIN = {"default": 90, "kind": 90, "testcontainers": 30, "native": 45}


def stacks_of(catalogue, selected):
    groups = catalogue["groups"]["groups"]
    return sorted({groups[s["driver"]["group"]]["stack"] for s in selected if s["implemented"]})


def entry(catalogue, ident, stack, args, selected, extra_min=0):
    """Job timeout: setup allowance + the longest scenario timeout of each group on the stack (+ a preset's run length)."""
    st = catalogue["groups"]["stacks"][stack]
    groups = catalogue["groups"]["groups"]
    per_group = {}
    for s in selected:
        if s["implemented"] and groups[s["driver"]["group"]]["stack"] == stack:
            g = s["driver"]["group"]
            per_group[g] = max(per_group.get(g, 0), s.get("timeout_s", 0))
    minutes = max(TIMEOUT_MIN.get(st["env"], TIMEOUT_MIN["default"]), 30 + sum(per_group.values()) // 60 + extra_min)
    return {"id": f"{ident}-{stack}", "stack": stack, "env": st["env"], "args": f"{args} --stack {stack}",
            "timeout": min(minutes, 360)}


def plan_pr(target, base, head="HEAD"):
    catalogue = lint.load(target)
    paths = change_classes.changed_files(target.sut, base, head)
    d = change_classes.decide(target, paths, "ci")
    keep = set(d["scenarios"])
    selected = [s for s in runner.select(catalogue, "ci") if s["id"] in keep]
    notes = [f"{d['paths']} changed paths; classes: {', '.join(d['classes']) or 'none'}; {len(selected)} ci scenarios"]
    if d["unclassified"]:
        notes.append(f"unclassified paths run every ci scenario: {', '.join(d['unclassified'][:10])}")
    inc = [entry(catalogue, "pr", st, f"--changed-from {base}", selected) for st in stacks_of(catalogue, selected)]
    return inc, notes, d


def run_minutes(target, catalogue, preset):
    """Length of a preset's load run in minutes, from the target's duration_params (units s, min, h)."""
    values = preset_engine.resolve(target, preset, {})["values"]
    params = catalogue["target"].get("parameters", {})
    scale = {"s": 1 / 60, "min": 1, "h": 60}
    return int(sum(float(values.get(k, 0) or 0) * scale.get(params.get(k, {}).get("unit", "min"), 1)
                   for k in catalogue["target"].get("duration_params", [])))


def plan_nightly(target, suites, presets):
    catalogue = lint.load(target)
    inc, notes = [], []
    if suites:
        sel = runner.select(catalogue, None, suites)
        inc += [entry(catalogue, "nightly", st, f"--suite {','.join(suites)}", sel) for st in stacks_of(catalogue, sel)]
        notes.append(f"suites {', '.join(suites)}: {sum(s['implemented'] for s in sel)} implemented of {len(sel)}")
    pinned = catalogue["target"].get("preset_runners") or {}
    for p in presets:
        if p in pinned:            # placed on a lab runner: not on hosted runners (see the target's preset_runners)
            notes.append(f"preset {p}: runs only on the {pinned[p]} runner (dispatch mode=lab), not in this matrix")
            continue
        sel = runner.select(catalogue, preset_base=p)
        sts = stacks_of(catalogue, sel)
        extra = run_minutes(target, catalogue, p)
        inc += [entry(catalogue, p.lower(), st, f"--preset {p}", sel, extra) for st in sts]
        notes.append(f"preset {p}: {', '.join(s['id'] for s in sel) or 'no scenario declares it'}"
                     + ("" if sts else " (nothing implemented: skipped)"))
    return inc, notes


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ci_plan.py")
    ap.add_argument("mode", choices=["pr", "nightly"])
    ap.add_argument("--target")
    ap.add_argument("--sut")
    ap.add_argument("--base")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--suite", action="append", default=[])
    ap.add_argument("--preset", action="append", default=[])
    ap.add_argument("--github-output", action="store_true")
    a = ap.parse_args(argv)
    target = lint.find_target(a.target, a.sut)
    if a.mode == "pr":
        if not a.base:
            ap.error("pr needs --base")
        inc, notes, _ = plan_pr(target, a.base, a.head)
    else:
        suites = [x for item in a.suite for x in item.split(",") if x]
        inc, notes = plan_nightly(target, suites, a.preset)
    doc = {"count": len(inc), "include": inc, "notes": notes}
    print(json.dumps(doc, indent=2))
    if a.github_output and os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"matrix={json.dumps({'include': inc})}\n")
            f.write(f"count={len(inc)}\n")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(f"### Harness {a.mode} plan\n\n" + "".join(f"- {n}\n" for n in notes))
            f.write("".join(f"- job `{e['id']}`: `run.sh {e['args']}` ({e['env']}, {e['timeout']} min)\n" for e in inc)
                    or "- nothing to run beyond the catalogue job\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
