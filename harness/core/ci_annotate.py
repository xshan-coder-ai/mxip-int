#!/usr/bin/env python3
"""GitHub annotations for one harness run: the verdict and each trace source's status (events or read error).

Annotations are readable from the public check-runs API without a token, unlike artifacts and logs, so a run's
outcome and whether its trace could read every source can be checked from outside. Generic core; reads only the
run's manifest.json. Usage: harness/core/ci_annotate.py <report dir of one run>
"""
import json
import pathlib
import sys


def lines(manifest):
    """[(level, title, message)] for a run manifest."""
    out = []
    verdict = manifest.get("verdict") or ("PLAN" if manifest.get("state") != "finished" else "?")
    sel = len(manifest.get("selected", []))
    msg = f"{verdict}: {sel} scenarios, run {manifest.get('run_id')}, config {manifest.get('config_hash')}"
    if manifest.get("empty"):
        msg += f"; {manifest['empty']}"
    if manifest.get("void"):
        msg += f"; VOID: {manifest['void']}"
    out.append(("error" if verdict in ("FAIL", "VOID") else "notice", "Harness verdict", msg))
    floating = sorted({r["image"] for rows in (manifest.get("images") or {}).values() for r in rows if r.get("floating")})
    if floating:
        out.append(("warning", "Floating image tags",
                    "these images can change between runs with the same config (exact ids are in the manifest): "
                    + ", ".join(floating)))
    tr = manifest.get("trace") or {}
    srcs = tr.get("sources") or {}
    if srcs:
        ok = [f"{k} {v.get('events', 0)}" for k, v in sorted(srcs.items()) if v.get("events")]
        bad = [f"{k}: " + ("readable, no records" if v.get("last") == "ok" else (v.get("errors") or ["no events"])[-1][:140])
               for k, v in sorted(srcs.items()) if not v.get("events") and not v.get("optional")]
        absent = [k for k, v in sorted(srcs.items()) if not v.get("events") and v.get("optional")]
        out.append(("notice", "Trace sources",
                    f"events by source: {', '.join(ok) or 'none'}; trace {tr.get('events', 0)} events, lint {tr.get('lint')}"
                    + (f"; optional, not on this stack: {', '.join(absent)}" if absent else "")))
        if bad:
            out.append(("warning", "Trace sources without events", "; ".join(bad)))
    return out


def tails(run_dir, manifest, n=80):
    """Log tails of the groups that failed, as collapsible blocks for the job log (readable without artifacts)."""
    out = []
    for g in manifest.get("group_runs") or []:
        if g.get("rc") == 0 and g.get("group") != "(diagnostics)":
            continue
        p = run_dir / g.get("log", "")
        diag = g.get("group") == "(diagnostics)"
        try:
            all_lines = p.read_text(errors="replace").splitlines()
        except OSError:
            all_lines = [f"(no log at {p})"]
        # diagnostics put the states and the logs of stopped or unhealthy parts first: show its head, not its tail
        lines = all_lines[:400] if diag else all_lines[-n:]
        where = "first" if diag else "last"
        out.append(f"::group::{g['stack']}/{g['group']} exit {g['rc']}: {where} {len(lines)} of {len(all_lines)} lines of {g.get('log')}")
        out += lines
        out.append("::endgroup::")
    return out


def esc(s):
    return str(s).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def main(argv):
    if len(argv) != 1:
        print(__doc__)
        return 2
    mf = pathlib.Path(argv[0]) / "manifest.json"
    if not mf.exists():
        print(f"::warning title=Harness verdict::no manifest at {mf} (the run did not start)")
        return 0
    manifest = json.loads(mf.read_text())
    for level, title, msg in lines(manifest):
        print(f"::{level} title={esc(title).replace(',', '%2C').replace(':', '%3A')}::{esc(msg)}")
    for ln in tails(mf.parent, manifest):
        print(ln)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
