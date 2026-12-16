#!/usr/bin/env python3
"""Accept latency by hop for a time window (M23), from hop_sampler.py samples:
  mi_p95_ms           MI payments API (gateway -> MI -> MXTL -> MI), MI's own histogram; MI's default buckets start
                      at 190 ms, so a p95 below that is reported as None with mi_note "<190"
  mxtl_http_p95_ms    MXTL POST /v1/accept, server side
  mxtl_tx_p95_ms      MXTL accept transaction: pool acquire + SQL + commit (PostgreSQL hop)
  pool_acquire_p95_ms Hikari connection acquire; pool_pending_max, pool_active_max
  gc_pause_ms         MXTL GC pause time in the window; gc_pause_max_ms longest single pause seen
  cpu_busy_pct, cpu_iowait_pct, cpu_steal_pct   the runner as a whole (/proc/stat)
  top_containers      mean docker CPU % per container in the window (100 % = one core), the 5 busiest
  sampler_max_gap_ms  longest gap between samples (taken every 2 s): a frozen runner delays the sampler too
  pg_checkpoints, pg_ckpt_buffers, pg_ckpt_write_ms   checkpoints completed, buffers they wrote and time spent writing
  pg_wal_mb, pg_wal_fpi_pct    WAL written in the window and the share of WAL records that were full-page images
p95s come from Prometheus bucket deltas (histogram_quantile's linear interpolation); a p95 in the last finite bucket's
overflow is reported as that bound with "+" in *_note. The gateway's share is estimated by the caller (k6 p95 - MI p95).
"""
import json
import re
import sys

LE = re.compile(r'le="([^"]+)"')


def load(path):
    out = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    return out


def at(samples, t):
    """Latest sample at or before t (else the first)."""
    best = None
    for s in samples:
        if s["t"] <= t:
            best = s
        else:
            break
    return best or (samples[0] if samples else None)


def buckets(sample, src, prefix, want=None):
    """{le: count} summed over every series of the histogram whose labels contain all of want."""
    agg = {}
    for k, v in (sample.get(src) or {}).items():
        if not k.startswith(prefix + "{"):
            continue
        if want and not all(w in k for w in want):
            continue
        m = LE.search(k)
        if not m:
            continue
        le = float("inf") if m.group(1) in ("+Inf", "Inf") else float(m.group(1))
        agg[le] = agg.get(le, 0.0) + v
    return agg


def quantile(q, a, b):
    """histogram_quantile over the delta b - a; returns (ms, note) or (None, None) when the window is empty."""
    les = sorted(set(a) | set(b))
    cum = [(le, max(0.0, b.get(le, 0.0) - a.get(le, 0.0))) for le in les]
    if not cum or cum[-1][1] <= 0:
        return None, None
    total = cum[-1][1]
    rank = q * total
    prev_le, prev_c = 0.0, 0.0
    for le, c in cum:
        if c >= rank:
            if le == float("inf"):
                return round(prev_le * 1000, 1), "+"
            frac = 0 if c == prev_c else (rank - prev_c) / (c - prev_c)
            return round((prev_le + (le - prev_le) * frac) * 1000, 1), None
        prev_le, prev_c = le, c
    return None, None


def mi_api(s0, s1):
    """Labels of the MI API with the most requests in the window (the payments API under load)."""
    best, n = None, 0
    for k, v in (s1.get("mi") or {}).items():
        if k.startswith("wso2_integration_api_request_count_total{"):
            d = v - (s0.get("mi") or {}).get(k, 0.0)
            if d > n:
                m = re.search(r'service_name="([^"]+)"', k)
                best, n = (m.group(1) if m else None), d
    return best


def gauge_max(samples, t0, t1, src, name):
    vals = [v for s in samples if t0 <= s["t"] <= t1 for k, v in (s.get(src) or {}).items()
            if k == name or k.startswith(name + "{")]
    return max(vals) if vals else None


def series_sum(sample, src, name):
    return sum(v for k, v in (sample.get(src) or {}).items() if k == name or k.startswith(name + "{"))


def hops(samples, t0, t1):
    s0, s1 = at(samples, t0), at(samples, t1)
    if not s0 or not s1 or s1["t"] <= s0["t"]:
        return {"samples": 0}
    ts = [s["t"] for s in samples if t0 <= s["t"] <= t1]
    out = {"samples": len(ts), "sampler_max_gap_ms": max((b - a for a, b in zip(ts, ts[1:])), default=None)}
    accept = ['method="POST"', 'uri="/v1/accept"']
    for key, src, prefix, want in (
            ("mxtl_http", "mxtl", "http_server_requests_seconds_bucket", accept),
            ("mxtl_tx", "mxtl", "mx_accept_tx_seconds_bucket", None),
            ("pool_acquire", "mxtl", "hikaricp_connections_acquire_seconds_bucket", None)):
        if s0.get(src) is None or s1.get(src) is None:
            continue
        v, note = quantile(0.95, buckets(s0, src, prefix, want), buckets(s1, src, prefix, want))
        out[key + "_p95_ms"] = v
        if note:
            out[key + "_note"] = note
    if s0.get("mi") is not None and s1.get("mi") is not None:
        api = mi_api(s0, s1)
        want = [f'service_name="{api}"'] if api else None
        v, note = quantile(0.95, buckets(s0, "mi", "wso2_integration_api_latency_seconds_bucket", want),
                           buckets(s1, "mi", "wso2_integration_api_latency_seconds_bucket", want))
        out["mi_api"] = api
        les = [x for x in sorted(buckets(s1, "mi", "wso2_integration_api_latency_seconds_bucket", want)) if x != float("inf")]
        out["mi_buckets_ms"] = [round(x * 1000) for x in les][:6]
        if v is not None and les and v <= les[0] * 1000:
            # MI's default buckets start at 190 ms: a p95 inside the first bucket says only "below it"
            out["mi_p95_ms"], out["mi_note"] = None, f"<{round(les[0] * 1000)}"
        else:
            out["mi_p95_ms"] = v
            if note:
                out["mi_note"] = note
    if s0.get("mxtl") is not None and s1.get("mxtl") is not None:
        out["gc_pause_ms"] = round((series_sum(s1, "mxtl", "jvm_gc_pause_seconds_sum")
                                    - series_sum(s0, "mxtl", "jvm_gc_pause_seconds_sum")) * 1000, 1)
        g = gauge_max(samples, t0, t1, "mxtl", "jvm_gc_pause_seconds_max")
        out["gc_pause_max_ms"] = None if g is None else round(g * 1000, 1)
        out["pool_pending_max"] = gauge_max(samples, t0, t1, "mxtl", "hikaricp_connections_pending")
        out["pool_active_max"] = gauge_max(samples, t0, t1, "mxtl", "hikaricp_connections_active")
    agg, n = {}, 0
    for s in samples:
        if t0 <= s["t"] <= t1 and s.get("containers"):
            n += 1
            for k, v in s["containers"].items():
                agg[k] = agg.get(k, 0.0) + v
    if n:
        top = sorted(((k.replace("mxip-", "").replace("-1", ""), round(v / n)) for k, v in agg.items()), key=lambda x: -x[1])[:5]
        out["top_containers"] = " ".join(f"{k} {v}" for k, v in top)
    p0, p1 = s0.get("pg") or {}, s1.get("pg") or {}
    if p0 and p1:
        dp = {k: p1.get(k, 0) - p0.get(k, 0) for k in p1}
        out["pg_checkpoints"] = int(dp.get("ckpt_timed", 0) + dp.get("ckpt_requested", 0))
        out["pg_ckpt_buffers"] = int(dp.get("ckpt_buffers", 0))
        out["pg_ckpt_write_ms"] = int(dp.get("ckpt_write_ms", 0))
        out["pg_wal_mb"] = round(dp.get("wal_bytes", 0) / 1048576, 1)
        out["pg_wal_fpi_pct"] = round(100 * dp.get("wal_fpi", 0) / dp["wal_records"], 1) if dp.get("wal_records") else None
    d = [b - a for a, b in zip(s0["cpu"], s1["cpu"])]
    total = sum(d) or 1
    out["cpu_busy_pct"] = round(100 * (1 - (d[3] + d[4]) / total), 1)
    out["cpu_iowait_pct"] = round(100 * d[4] / total, 1)
    out["cpu_steal_pct"] = round(100 * d[7] / total, 1)
    return out


if __name__ == "__main__":
    print(json.dumps(hops(load(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]))))
