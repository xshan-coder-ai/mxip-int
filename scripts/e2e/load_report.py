#!/usr/bin/env python3
"""Ramp/spike report (M19, CH-52 §3.2): per-step (or per-phase) offered rate, accepted rate, accept p95 and the
rate payments COMPLETED at, from the k6 summary and the ledger's timestamps; and the knee.
Usage: load_report.py ramp|spike <k6-summary.json> <payments.csv: created_ms,completed_ms> <t0_ms> <params JSON>
Knee: the first step whose completion rate falls below 95 % of its offered rate, or whose accept p95 exceeds twice the
first step's and stays above it in every later step (latency that comes back is runner noise, not a knee); the knee is the
step before it (the highest rate MX kept up with). Prints JSON."""
import csv
import json
import sys


def metric(m, name, field):
    v = (m.get(name) or {}).get(field)
    return None if v is None else round(float(v), 1)


def load(path):
    rows = []
    with open(path) as f:
        for r in csv.reader(f):
            if len(r) >= 2 and r[0]:
                rows.append((int(r[0]), int(r[1]) if r[1] else None))
    return rows


def ramp(m, rows, t0, p):
    span = p["ramp_up_s"] + p["step_s"]
    measure_s = p["step_s"] - p["warmup_s"]
    steps, knee, base_p95 = [], None, None
    for i, rate in enumerate(p["rates"]):
        start = t0 + (i * span + p["ramp_up_s"] + p["warmup_s"]) * 1000
        end = t0 + (i * span + p["ramp_up_s"] + p["step_s"]) * 1000
        accepted = (m.get(f"load_accepts{{step:S{i + 1},window:measure}}") or {}).get("count", 0)
        p95 = metric(m, f"http_req_duration{{step:S{i + 1},window:measure}}", "p(95)")
        done = sum(1 for _, c in rows if c is not None and start <= c < end)
        st = {"step": f"S{i + 1}", "pct": p["steps"][i], "offered_per_s": rate,
              "accepted_per_s": round(accepted / measure_s, 2), "completed_per_s": round(done / measure_s, 2),
              "accept_p95_ms": p95}
        steps.append(st)
    for i, st in enumerate(steps):
        rate, p95 = st["offered_per_s"], st["accept_p95_ms"]
        if i == 0:
            base_p95 = p95
        later = [x["accept_p95_ms"] for x in steps[i:]]
        slow = bool(base_p95 and all(v and v > 2 * base_p95 for v in later))
        if knee is None and (st["completed_per_s"] < 0.95 * rate or slow):
            knee = {"limited_at_step": st["step"], "kept_up_to_per_s": steps[i - 1]["offered_per_s"] if i else 0,
                    "reason": "completion below 95 % of offered" if st["completed_per_s"] < 0.95 * rate
                    else "accept p95 above twice the first step's"}
    return {"mode": "ramp", "steps": steps,
            "knee": knee or {"limited_at_step": None, "kept_up_to_per_s": p["rates"][-1], "reason": "no knee in range"}}


def spike(m, rows, t0, p):
    spike_start = t0 + p["base_s"] * 1000
    spike_end = spike_start + (5 + p["spike_s"] + 5) * 1000
    in_spike = [c for a, c in rows if spike_start <= a < spike_end]
    last_done = max((c for c in in_spike if c is not None), default=None)
    phases = {}
    for ph in ("base1", "spike", "base2"):
        phases[ph] = {"accepted": (m.get(f"load_accepts{{phase:{ph}}}") or {}).get("count", 0),
                      "accept_p95_ms": metric(m, f"http_req_duration{{phase:{ph}}}", "p(95)"),
                      "accept_p99_ms": metric(m, f"http_req_duration{{phase:{ph}}}", "p(99)")}
    return {"mode": "spike", "base_per_s": p["base"], "spike_per_s": p["spike"], "spike_s": p["spike_s"],
            "phases": phases, "spike_payments": len(in_spike),
            "recovery_s": None if last_done is None else round(max(0, last_done - spike_end) / 1000, 1)}


def main(mode, k6, csv_path, t0, params):
    m = json.load(open(k6))["metrics"]
    rows = load(csv_path)
    p = json.loads(params)
    out = ramp(m, rows, int(t0), p) if mode == "ramp" else spike(m, rows, int(t0), p)
    out["dropped_iterations"] = (m.get("dropped_iterations") or {}).get("count", 0)
    out["error_rate"] = (m.get("http_req_failed{name:accept}") or {}).get("value", 0)
    print(json.dumps(out))


if __name__ == "__main__":
    main(*sys.argv[1:6])
