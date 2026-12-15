#!/usr/bin/env python3
"""Nightly soak summary (M17): soak-out/summary.json (soak.sh), failure.json, oracle.txt -> Markdown on stdout and
soak-out/summary.md. Usage: soak_summary.py <dir> <soak outcome> <oracle outcome>"""
import json
import pathlib
import sys


def main(d, soak_outcome, oracle_outcome):
    out = pathlib.Path(d)
    s = json.loads((out / "summary.json").read_text()) if (out / "summary.json").exists() else {}
    failure = json.loads((out / "failure.json").read_text()).get("failed") if (out / "failure.json").exists() else None
    oracle = (out / "oracle.txt").read_text() if (out / "oracle.txt").exists() else ""
    breaks = [l for l in oracle.splitlines() if l.startswith("BREAK")]
    oracle_pass = "oracle: PASS" in oracle and not breaks
    ok = soak_outcome == "success" and oracle_outcome == "success" and oracle_pass
    u = s.get("unknown_resolution") or {}
    lines = [
        f"## Nightly soak {'PASS' if ok else 'FAIL'} {s.get('run', '')}",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| Payments (k6, {s.get('vus', '?')} VUs) | {s.get('payments', '?')} accepted and COMPLETED |",
        f"| Accept p95 / mean (gateway) | {s.get('accept_p95_ms', '?')} ms / {s.get('accept_avg_ms', '?')} ms |",
        f"| Accepted per second (k6 run) | {s.get('accepted_per_s', '?')} |",
        f"| Completed per second (first accept to last COMPLETED) | {s.get('completed_per_s', '?')} |",
        f"| k6 failed checks | {s.get('k6_checks_failed', '?')} |",
        f"| Fee sagas REGISTERED | {s.get('fee_sagas', '?')} in {s.get('fee_sagas_duration_s', '?')} s |",
        f"| Fault rounds A-D | {s.get('fault_rounds', '?')} in {s.get('fault_rounds_duration_s', '?')} s |",
        f"| UNKNOWN entered / resolved | {u.get('entered', '?')} / {u.get('resolved', '?')} |",
        f"| UNKNOWN resolution p50 / p95 / max | {u.get('p50_s', '?')} s / {u.get('p95_s', '?')} s / {u.get('max_s', '?')} s |",
        f"| States since start | {json.dumps(s.get('states_since_start', {}))} |",
        f"| Oracle O1-O30 | {'PASS' if oracle_pass else 'FAIL'} ({len(breaks)} breaks) |",
        "",
    ]
    if failure:
        lines += [f"**Soak failure:** {failure}", ""]
    if breaks:
        lines += ["**Oracle breaks (first 20):**", "", *[f"- {b}" for b in breaks[:20]], ""]
    md = "\n".join(lines)
    (out / "summary.md").write_text(md + "\n")
    print(md)


if __name__ == "__main__":
    main(*sys.argv[1:4])
