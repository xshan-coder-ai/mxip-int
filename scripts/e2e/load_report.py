#!/usr/bin/env python3
"""Ramp/spike report (M19, CH-52 §3.2): per-step (or per-phase) offered rate, accepted rate, accept p95 and the
rate payments COMPLETED at, from the k6 summary and the ledger's timestamps; and the knee.
Usage: load_report.py ramp|spike <k6-summary.json> <payments.csv: created_ms,completed_ms> <t0_ms> <params JSON>
Knee: the first step whose completion rate falls below 95 % of its offered rate, or whose accept p95 exceeds twice the
first step's and stays above it in every later step (latency that comes back is runner noise, not a knee) and, with hop
data, the rise shows in MX's own hops or on a saturated runner (else it is reported as latency_rise, not a knee); the
knee is the step before it (the highest rate MX kept up with). With a hop_sampler.py file (6th argument, M23) every step/phase also
gets "hops": accept p95 by hop (MI, MXTL HTTP, MXTL transaction, pool), GC and runner CPU, plus estimated shares
(gateway = k6 p95 - MI p95 when MI's histogram resolves it; APIM + MI = k6 p95 - MXTL p95). Prints JSON."""
import csv
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hop_report  # noqa: E402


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


def with_hops(entry, samples, start, end):
    if samples is None:
        return entry
    hp = hop_report.hops(samples, int(start), int(end))
    k6, mi, mx = entry.get("accept_p95_ms"), hp.get("mi_p95_ms"), hp.get("mxtl_http_p95_ms")
    if k6 is not None and mi is not None:
        hp["gateway_est_p95_ms"] = round(max(0.0, k6 - mi), 1)
    if k6 is not None and mx is not None:
        hp["apim_mi_est_p95_ms"] = round(max(0.0, k6 - mx), 1)      # gateway + MI + network, the part MXTL is not
    entry["hops"] = hp
    return entry


def attributed(first, rest):
    """True when a latency rise can be MX's: every later step shows it in MXTL (HTTP p95 above twice the first step's),
    in pool waits, or on a saturated runner (CPU busy >= 85 %); also True without hop data (pre-M23 behaviour)."""
    h0 = first.get("hops") or {}
    if not h0 or h0.get("mxtl_http_p95_ms") is None:
        return True
    for st in rest:
        h = st.get("hops") or {}
        mx = h.get("mxtl_http_p95_ms")
        if not ((mx is not None and mx > 2 * h0["mxtl_http_p95_ms"]) or (h.get("pool_pending_max") or 0) > 0
                or (h.get("cpu_busy_pct") or 0) >= 85):
            return False
    return True


def ramp(m, rows, t0, p, samples=None):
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
        steps.append(with_hops(st, samples, start, end))
    latency_rise = None
    for i, st in enumerate(steps):
        rate, p95 = st["offered_per_s"], st["accept_p95_ms"]
        if i == 0:
            base_p95 = p95
        later = [x["accept_p95_ms"] for x in steps[i:]]
        slow = bool(base_p95 and all(v and v > 2 * base_p95 for v in later))
        if slow and latency_rise is None and not attributed(steps[0], steps[i:]):
            # M23: the rise is not in MX's own hops and the runner was not saturated: a runner stall, not a knee
            latency_rise = {"from_step": st["step"], "attributed": False,
                            "reason": "k6 p95 above twice the first step's with MXTL, pool and runner CPU unchanged"}
            slow = False
        if knee is None and (st["completed_per_s"] < 0.95 * rate or slow):
            knee = {"limited_at_step": st["step"], "kept_up_to_per_s": steps[i - 1]["offered_per_s"] if i else 0,
                    "reason": "completion below 95 % of offered" if st["completed_per_s"] < 0.95 * rate
                    else "accept p95 above twice the first step's"}
    return {"mode": "ramp", "steps": steps, "latency_rise": latency_rise,
            "knee": knee or {"limited_at_step": None, "kept_up_to_per_s": p["rates"][-1], "reason": "no knee in range"}}


def spike(m, rows, t0, p, samples=None):
    spike_start = t0 + p["base_s"] * 1000
    spike_end = spike_start + (5 + p["spike_s"] + 5) * 1000
    in_spike = [c for a, c in rows if spike_start <= a < spike_end]
    last_done = max((c for c in in_spike if c is not None), default=None)
    phases = {}
    for ph in ("base1", "spike", "base2"):
        phases[ph] = {"accepted": (m.get(f"load_accepts{{phase:{ph}}}") or {}).get("count", 0),
                      "accept_p95_ms": metric(m, f"http_req_duration{{phase:{ph}}}", "p(95)"),
                      "accept_p99_ms": metric(m, f"http_req_duration{{phase:{ph}}}", "p(99)")}
    windows = {"base1": (t0, spike_start), "spike": (spike_start, spike_end), "base2": (spike_end, spike_end + p["base_s"] * 1000)}
    for ph, (a, b) in windows.items():
        with_hops(phases[ph], samples, a, b)
    return {"mode": "spike", "base_per_s": p["base"], "spike_per_s": p["spike"], "spike_s": p["spike_s"],
            "phases": phases, "spike_payments": len(in_spike),
            "recovery_s": None if last_done is None else round(max(0, last_done - spike_end) / 1000, 1)}


def main(mode, k6, csv_path, t0, params, samples_path=None):
    m = json.load(open(k6))["metrics"]
    rows = load(csv_path)
    p = json.loads(params)
    samples = hop_report.load(samples_path) if samples_path and os.path.exists(samples_path) else None
    out = ramp(m, rows, int(t0), p, samples) if mode == "ramp" else spike(m, rows, int(t0), p, samples)
    out["dropped_iterations"] = (m.get("dropped_iterations") or {}).get("count", 0)
    out["error_rate"] = (m.get("http_req_failed{name:accept}") or {}).get("value", 0)
    print(json.dumps(out))


if __name__ == "__main__":
    main(*sys.argv[1:7])
