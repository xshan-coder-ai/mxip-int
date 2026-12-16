#!/usr/bin/env python3
"""Accept-path sampler (M23): every INTERVAL s, appends one JSON line with the wall clock (ms), the MXTL and MI
Prometheus lines the hop report needs, the host's /proc/stat cpu counters and the latest per-container CPU %
(`docker stats`) and PostgreSQL checkpointer/WAL counters (`docker exec psql`), both refreshed in background threads
when docker is available. Runs until killed.
Usage: hop_sampler.py OUT.jsonl [MXTL_URL] [MI_URL] [INTERVAL]"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

MXTL_KEEP = ("http_server_requests_seconds_bucket", "http_server_requests_seconds_count", "mx_accept_tx_seconds_bucket",
             "hikaricp_connections_acquire_seconds_bucket", "hikaricp_connections_pending", "hikaricp_connections_active",
             "jvm_gc_pause_seconds_sum", "jvm_gc_pause_seconds_count", "jvm_gc_pause_seconds_max")
MI_KEEP = ("wso2_integration_api_latency_seconds_bucket", "wso2_integration_api_request_count_total")


def scrape(url, keep):
    try:
        with urllib.request.urlopen(url, timeout=1.5) as r:
            text = r.read().decode("utf-8", "replace")
    except Exception:
        return None
    out = {}
    for line in text.splitlines():
        if line.startswith(keep):
            name, _, value = line.rpartition(" ")
            try:
                out[name] = float(value)
            except ValueError:
                pass
    return out


def cpu():
    with open("/proc/stat") as f:
        return [int(x) for x in f.readline().split()[1:9]]   # user nice system idle iowait irq softirq steal


CONTAINERS = {}
PG = {}
PG_SQL = ("SELECT c.num_timed, c.num_requested, c.buffers_written, c.write_time, c.sync_time, "
          "w.wal_records, w.wal_fpi, w.wal_bytes FROM pg_stat_checkpointer c, pg_stat_wal w")
PG_KEYS = ("ckpt_timed", "ckpt_requested", "ckpt_buffers", "ckpt_write_ms", "ckpt_sync_ms", "wal_records", "wal_fpi",
           "wal_bytes")


def pg_stats(container):
    """PostgreSQL checkpointer and WAL counters (M23) via docker exec, every 2 s."""
    while True:
        try:
            out = subprocess.run(["docker", "exec", container, "psql", "-U", "mxtl_owner", "-d", "mxtl", "-At", "-F", " ",
                                  "-c", PG_SQL], capture_output=True, text=True, timeout=5).stdout.split()
            if len(out) == len(PG_KEYS):
                PG.clear()
                PG.update({k: float(v) for k, v in zip(PG_KEYS, out)})
        except Exception:
            pass
        time.sleep(2)


def docker_stats():
    while True:
        try:
            out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.CPUPerc}}"],
                                 capture_output=True, text=True, timeout=10).stdout
            snap = {}
            for line in out.splitlines():
                name, _, pct = line.rpartition(" ")
                try:
                    snap[name] = float(pct.rstrip("%"))
                except ValueError:
                    pass
            CONTAINERS.clear()
            CONTAINERS.update(snap)
        except Exception:
            time.sleep(5)


def main():
    out = sys.argv[1]
    mxtl = (sys.argv[2] if len(sys.argv) > 2 else "http://localhost:8080") + "/actuator/prometheus"
    mi = (sys.argv[3] if len(sys.argv) > 3 else "http://localhost:9201") + "/metric-service/metrics"
    interval = float(sys.argv[4]) if len(sys.argv) > 4 else 2.0
    if shutil.which("docker"):
        threading.Thread(target=docker_stats, daemon=True).start()
        threading.Thread(target=pg_stats, args=(os.environ.get("PG_CONTAINER", "mxip-postgres-1"),), daemon=True).start()
    with open(out, "a") as f:
        while True:
            t = int(time.time() * 1000)
            f.write(json.dumps({"t": t, "cpu": cpu(), "mxtl": scrape(mxtl, MXTL_KEEP), "mi": scrape(mi, MI_KEEP),
                                "containers": dict(CONTAINERS), "pg": dict(PG)}) + "\n")
            f.flush()
            time.sleep(max(0.0, interval - (time.time() * 1000 - t) / 1000))


if __name__ == "__main__":
    main()
