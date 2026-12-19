#!/usr/bin/env python3
"""Change classes (D-CH57-1): the class of a change comes from the paths it touches, never from its author.

Generic core. The target's classes.yaml maps path globs (`**` any depth, `*` within one segment) to classes. A change
takes every class any of its paths matches. A path no class matches makes the change `unclassified`, which selects
every scenario of the profile: an unknown kind of change is never allowed to run less.
Usage: harness/core/classes.py [--target NAME] (--base REF [--head REF] | --files PATH ...) [--profile ci]
                               [--skip-suite chaos] [--json] [--github-output]
With --github-output the result is also written to $GITHUB_OUTPUT (classes, scenarios, stacks, count, unclassified).
"""
import argparse
import json
import os
import pathlib
import re
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import lint  # noqa: E402

UNCLASSIFIED = "unclassified"


def glob_re(pattern):
    """Glob to regex: '**' any depth (including none), '*' within a segment, '?' one character."""
    out, i = "", 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
            continue
        if pattern.startswith("**", i):
            out += ".*"
            i += 2
            continue
        out += "[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c)
        i += 1
    return re.compile(out + r"\Z")


def classify(classes_cfg, paths):
    """({class: [paths]}, [unclassified paths]) for the changed paths."""
    compiled = {name: [glob_re(p) for p in spec["paths"]] for name, spec in classes_cfg.get("classes", {}).items()}
    hits, unmatched = {}, []
    for path in paths:
        matched = [name for name, pats in compiled.items() if any(p.match(path) for p in pats)]
        for name in matched:
            hits.setdefault(name, []).append(path)
        if not matched:
            unmatched.append(path)
    return hits, unmatched


def changed_files(sut, base, head="HEAD"):
    out = subprocess.run(["git", "diff", "--name-only", f"{base}...{head}"], cwd=sut, capture_output=True, text=True)
    if out.returncode != 0:     # shallow clone or unrelated history: fall back to a two-dot diff
        out = subprocess.run(["git", "diff", "--name-only", base, head], cwd=sut, capture_output=True, text=True, check=True)
    return [x for x in out.stdout.splitlines() if x.strip()]


def scenarios_for(catalogue, classes, unclassified, profile="ci", skip_suites=()):
    """Implemented scenarios of the profile that a change of these classes must run."""
    out = []
    for s in catalogue["scenarios"].values():
        if not isinstance(s, dict) or not s.get("implemented") or profile not in s["profiles"]:
            continue
        if s["suite"] in skip_suites:
            continue
        if unclassified or set(s["classes"]) & set(classes):
            out.append(s)
    return sorted(out, key=lambda s: s["id"])


def decide(target, paths, profile="ci", skip_suites=()):
    catalogue = lint.load(target)
    hits, unmatched = classify(catalogue["classes"], paths)
    classes = sorted(hits) + ([UNCLASSIFIED] if unmatched else [])
    picked = scenarios_for(catalogue, hits, bool(unmatched), profile, skip_suites)
    groups = catalogue["groups"]["groups"]
    stacks = sorted({groups[s["driver"]["group"]]["stack"] for s in picked})
    return {"paths": len(paths), "classes": classes, "by_class": hits, "unclassified": unmatched,
            "always": catalogue["classes"].get("always", []), "scenarios": [s["id"] for s in picked],
            "stacks": stacks, "count": len(picked)}


def run_always(target, classes_cfg):
    """Run the `always` items that have a command (lint is the harness's own); returns the failed item names."""
    failed = []
    for item in classes_cfg.get("always", []):
        cmd = classes_cfg.get("commands", {}).get(item)
        if not cmd:
            continue
        print(f"== always: {item}: {cmd}", flush=True)
        if subprocess.run(cmd, shell=True, cwd=target.sut).returncode != 0:
            failed.append(item)
    return failed


def lint_classes(classes_cfg):
    """Errors: an `always` item that is neither the harness lint nor given a command."""
    cmds = classes_cfg.get("commands", {})
    errs = [f"classes: always item {i!r} has no command" for i in classes_cfg.get("always", [])
            if i != "lint" and i not in cmds]
    errs += [f"classes: command {i!r} is not an always item" for i in cmds if i not in classes_cfg.get("always", [])]
    return errs


def main(argv=None):
    ap = argparse.ArgumentParser(prog="classes.py")
    ap.add_argument("--target")
    ap.add_argument("--sut")
    ap.add_argument("--base")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--files", nargs="*")
    ap.add_argument("--profile", default="ci")
    ap.add_argument("--skip-suite", action="append", default=[])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--github-output", action="store_true")
    ap.add_argument("--run-always", action="store_true", help="run the always items' commands and exit")
    a = ap.parse_args(argv)
    target = lint.find_target(a.target, a.sut)
    if a.run_always:
        failed = run_always(target, lint.load(target)["classes"])
        print("always: " + (f"FAILED {', '.join(failed)}" if failed else "PASS"))
        return 1 if failed else 0
    if a.files is None and not a.base:
        ap.error("give --base (git diff) or --files")
    paths = a.files if a.files is not None else changed_files(target.sut, a.base, a.head)
    d = decide(target, paths, a.profile, a.skip_suite)
    if a.json:
        print(json.dumps(d, indent=2))
    else:
        print(f"{d['paths']} changed paths -> classes: {', '.join(d['classes']) or 'none'}")
        for c, ps in sorted(d["by_class"].items()):
            print(f"  {c}: {', '.join(ps[:5])}{' …' if len(ps) > 5 else ''}")
        if d["unclassified"]:
            print(f"  {UNCLASSIFIED} (runs every {a.profile} scenario): {', '.join(d['unclassified'][:5])}")
        print(f"always: {', '.join(d['always'])}; scenarios: {d['count']} on stacks {', '.join(d['stacks']) or 'none'}")
    if a.github_output and os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"classes={','.join(d['classes'])}\n")
            f.write(f"scenarios={','.join(d['scenarios'])}\n")
            f.write(f"stacks={','.join(d['stacks'])}\n")
            f.write(f"count={d['count']}\n")
            f.write(f"unclassified={'true' if d['unclassified'] else 'false'}\n")
            for st in lint.load(target)["groups"]["stacks"]:
                f.write(f"stack_{st.replace('-', '_')}={'true' if st in d['stacks'] else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
