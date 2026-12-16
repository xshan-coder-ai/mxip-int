#!/usr/bin/env python3
"""Nightly soak summary (M17): soak-out/summary.json (soak.sh), failure.json, oracle.txt -> Markdown on stdout and
soak-out/summary.md. Usage: soak_summary.py <dir> <soak outcome> <oracle outcome>"""
import json
import pathlib
import sys


def _v(h, k):
    v = h.get(k)
    note = h.get(k.replace("_p95_ms", "_note"), "") if k.endswith("_p95_ms") else ""
    return (note or "-") if v is None else f"{v}{note}"


def hop_table(rows):
    """M23: accept p95 by hop per step/phase (rows: [(label, k6 p95, hops dict)])."""
    if not any(h for _, _, h in rows):
        return []
    out = ["", "Accept latency by hop (p95 ms; APIM + MI = k6 - MXTL HTTP and gateway = k6 - MI are estimates; MI's histogram starts at 190 ms; tx = pool acquire + SQL + commit):", "",
           "| Window | k6 | APIM + MI (est.) | Gateway (est.) | MI | MXTL HTTP | MXTL tx | Pool acquire | Pool pending max | GC ms | CPU busy % | iowait % | steal % | PG ckpt write ms | WAL MB | FPI % | Busiest containers (CPU %) |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for label, k6, h in rows:
        h = h or {}
        out.append(f"| {label} | {k6} | {_v(h, 'apim_mi_est_p95_ms')} | {_v(h, 'gateway_est_p95_ms')} | {_v(h, 'mi_p95_ms')} | {_v(h, 'mxtl_http_p95_ms')} | "
                   f"{_v(h, 'mxtl_tx_p95_ms')} | {_v(h, 'pool_acquire_p95_ms')} | {_v(h, 'pool_pending_max')} | "
                   f"{_v(h, 'gc_pause_ms')} | {_v(h, 'cpu_busy_pct')} | {_v(h, 'cpu_iowait_pct')} | {_v(h, 'cpu_steal_pct')} | {_v(h, 'pg_ckpt_write_ms')} | {_v(h, 'pg_wal_mb')} | {_v(h, 'pg_wal_fpi_pct')} | {h.get('top_containers', '-')} |")
    return out


def ramp_lines(r, sp):
    out = []
    if r and not r.get("skipped"):
        k = r.get("knee") or {}
        out += ["", f"### Ramp (NGB latency {r.get('ngb_latency')}; {r.get('payments')} payments, all COMPLETED; "
                f"NGB max in flight {r.get('ngb_max_in_flight')} of L {r.get('ngb_limit')}; gate refusals {r.get('dispatch_saturated')}; dropped {r.get('dropped_iterations')}; "
                f"error rate {r.get('error_rate')})", "",
                "| Step | % of target | Offered /s | Accepted /s | Completed /s | Accept p95 ms |", "|---|---|---|---|---|---|"]
        out += [f"| {x['step']} | {x['pct']} | {x['offered_per_s']} | {x['accepted_per_s']} | {x['completed_per_s']} | "
                f"{x['accept_p95_ms']} |" for x in r.get("steps", [])]
        out += hop_table([(x["step"], x["accept_p95_ms"], x.get("hops")) for x in r.get("steps", [])])
        if r.get("latency_rise"):
            lr_ = r["latency_rise"]
            out += ["", f"**Latency rise from {lr_.get('from_step')} not attributed to MX:** {lr_.get('reason')} (runner stall; not a knee)"]
        out += ["", f"**Knee:** kept up to {k.get('kept_up_to_per_s')}/s; limited at {k.get('limited_at_step') or 'none'} "
                f"({k.get('reason')})"]
    if sp and not sp.get("skipped"):
        ph = sp.get("phases", {})
        out += ["", f"### Spike {sp.get('base_per_s')}/s -> {sp.get('spike_per_s')}/s for {sp.get('spike_s')} s "
                f"({sp.get('payments')} payments, all COMPLETED; NGB max in flight {sp.get('ngb_max_in_flight')} of L {sp.get('ngb_limit')}; "
                f"gate refusals {sp.get('dispatch_saturated')}; "
                f"dropped {sp.get('dropped_iterations')}; error rate {sp.get('error_rate')})", "",
                "| Phase | Accepted | Accept p95 ms | Accept p99 ms |", "|---|---|---|---|"]
        out += [f"| {n} | {ph.get(n, {}).get('accepted')} | {ph.get(n, {}).get('accept_p95_ms')} | "
                f"{ph.get(n, {}).get('accept_p99_ms')} |" for n in ("base1", "spike", "base2")]
        out += hop_table([(n, ph.get(n, {}).get("accept_p95_ms"), ph.get(n, {}).get("hops")) for n in ("base1", "spike", "base2")])
        out += ["", f"**Recovery:** spike payments all COMPLETED {sp.get('recovery_s')} s after the spike ended"]
    return out


def open_rows(o):
    if not o or o.get("skipped"):
        return ["| Open model (constant arrival rate) | skipped |"]
    return [
        f"| Open model: POST target / achieved | {o.get('target_rate')}/s / {o.get('achieved_rate')}/s for "
        f"{o.get('duration_s')} s ({o.get('posts')} POSTs, GET {o.get('get_rate')}/s) |",
        f"| Open model: accept p95 / p99, error rate | {o.get('accept_p95_ms')} ms / {o.get('accept_p99_ms')} ms, "
        f"{o.get('accept_error_rate')} |",
        f"| Open model: dropped iterations, GET p95 | {o.get('dropped_iterations')}, {o.get('get_p95_ms')} ms |",
        f"| Open model: all COMPLETED, drained after load | {o.get('completed')}, {o.get('drain_after_load_s')} s |",
    ]


def order_lines(o):
    """M27 outbox order stress (O24) section."""
    if not o or o.get("skipped"):
        return []
    if o.get("failed"):
        return ["", f"### Outbox order stress: FAIL ({o['failed']})"]
    return ["", f"### Outbox order stress ({o['payments']} accepts into the gate, L {o['ngb_limit']}, NGB {o['ngb_latency']})", "",
            "| Measure | Value |", "|---|---|",
            f"| Drained, all COMPLETED | {o['drain_s']} s; gate line peak {o['gate_line_peak']}; refusals {o['gate_refusals']} |",
            f"| Extra triggers | {o['gate_pumps']} gate pumps, {o['quick_redrives']} quick re-drives, {o['d021_redrives']} D-021; "
            f"{o['payments_multi_trigger']} payments got more than one |",
            f"| Trigger-insert lock waits | {o['lock_wait_samples']} of {o['samples']} samples (max {o['lock_waiters_max']} waiting) |",
            f"| Out-of-order outbox pairs (O24) | **{o['out_of_order_pairs']}** |",
            f"| Extra attempts | {o['extra_attempts']}; NGB max in flight {o['ngb_max_in_flight']} |"]


def main(d, soak_outcome, oracle_outcome, order_outcome="skipped"):
    out = pathlib.Path(d)
    s = json.loads((out / "summary.json").read_text()) if (out / "summary.json").exists() else {}
    failure = json.loads((out / "failure.json").read_text()).get("failed") if (out / "failure.json").exists() else None
    oracle = (out / "oracle.txt").read_text() if (out / "oracle.txt").exists() else ""
    breaks = [l for l in oracle.splitlines() if l.startswith("BREAK")]
    oracle_pass = "oracle: PASS" in oracle and not breaks
    order = json.loads((out / "order-stress.json").read_text()) if (out / "order-stress.json").exists() else {}
    ok = soak_outcome == "success" and oracle_outcome == "success" and oracle_pass and order_outcome in ("success", "skipped", "")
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
        *open_rows(s.get("open_model") or {}),
        f"| Fee sagas REGISTERED | {s.get('fee_sagas', '?')} in {s.get('fee_sagas_duration_s', '?')} s |",
        f"| Fault rounds A-D | {s.get('fault_rounds', '?')} in {s.get('fault_rounds_duration_s', '?')} s |",
        f"| UNKNOWN entered / resolved | {u.get('entered', '?')} / {u.get('resolved', '?')} |",
        f"| UNKNOWN resolution p50 / p95 / max | {u.get('p50_s', '?')} s / {u.get('p95_s', '?')} s / {u.get('max_s', '?')} s |",
        f"| States since start | {json.dumps(s.get('states_since_start', {}))} |",
        f"| Oracle O1-O30 | {'PASS' if oracle_pass else 'FAIL'} ({len(breaks)} breaks) |",
        "",
    ]
    lines += ramp_lines(s.get("ramp") or {}, s.get("spike") or {})
    lines += order_lines(order)
    lines += [""]
    if failure:
        lines += [f"**Soak failure:** {failure}", ""]
    if breaks:
        lines += ["**Oracle breaks (first 20):**", "", *[f"- {b}" for b in breaks[:20]], ""]
    md = "\n".join(lines)
    (out / "summary.md").write_text(md + "\n")
    print(md)


if __name__ == "__main__":
    main(*sys.argv[1:5])
