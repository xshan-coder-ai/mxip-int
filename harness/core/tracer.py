#!/usr/bin/env python3
"""Trace capture: one event stream per run (harness/reports/<run-id>/trace.jsonl), built from the sources a target
declares (target.yaml `trace:`), plus the runner's own events (group and case steps, oracle results).

Generic core: a source is a command that prints JSON (run in the SUT root) or a lab-only HTTP URL that returns JSON,
read at checkpoints (each oracle run and the end of each stack: `when: checkpoint`) or polled while groups run
(`when: poll`, optionally emitting only changes: `diff: true`). A `map` turns each record into an event.

Rules, all enforced here and by `lint`:
  * whitelist only: an event carries the fields its map names; message bodies are never copied (only values pulled
    out of them by a regex);
  * redaction: secret-like keys and values (tokens, JWTs, PEM blocks, long base64, signatures, passwords) are
    replaced; strings are cut to 200 characters;
  * sampling: payment events are kept for 1 in N transactions (stable hash of the transaction id); faults, oracle
    results, steps and meta events are always kept;
  * bounded size: over max_events or max_bytes the trace is thinned (samples first, then payment events; never the
    always-kept kinds) and a trace_truncated event records what was dropped.
Usage: harness/core/tracer.py lint <trace.jsonl>
"""
import hashlib
import json
import pathlib
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timezone

KINDS = ("state", "call", "fault", "oracle", "step", "sample", "meta")
ALWAYS_KEEP = {"fault", "oracle", "step", "meta"}
SECRET_KEY_RE = re.compile(r"((^|[-_])auth($|[-_])|token|authori[sz]ation|passw(or)?d|secret|api[-_]?key|cookie|private|credential|"
                           r"signature(?!_ok|_valid)|x-jwt|bearer|cert(ificate)?(?!_ok))", re.I)
JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
PEM_RE = re.compile(r"-----BEGIN [A-Z ]+-----")
B64_RE = re.compile(r"\b[A-Za-z0-9+/]{48,}={0,2}")
BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{12,}")
MAX_STR = 200
DEFAULTS = {"sample": 1, "max_events": 200_000, "max_bytes": 50 * 1024 * 1024}


# ------------------------------------------------------------------ helpers
def iso(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def now_ms():
    return int(time.time() * 1000)


def dig(record, path):
    """Dotted path into dicts and lists ('request.body', 'items.0.name'); None when absent."""
    cur = record
    for part in [p for p in str(path).split(".") if p != ""]:
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def scrub_str(s):
    s = str(s)
    if PEM_RE.search(s):
        return "[redacted-pem]"
    s = JWT_RE.sub("[redacted-jwt]", s)
    s = BEARER_RE.sub("Bearer [redacted]", s)
    s = B64_RE.sub("[redacted-b64]", s)
    return s if len(s) <= MAX_STR else s[:MAX_STR] + "…"


def scrub(value, key=""):
    if key and SECRET_KEY_RE.search(key):
        return "[redacted]"
    if isinstance(value, dict):
        return {k: scrub(v, k) for k, v in list(value.items())[:20]}
    if isinstance(value, list):
        out = []
        for v in value[:20]:
            if isinstance(v, dict):
                v = v.get("name") or v.get("type") or v.get("id") or json.dumps(v, sort_keys=True)[:60]
            out.append(scrub(v))
        return out
    if isinstance(value, str):
        return scrub_str(value)
    return value


def secrets_in(line):
    """Secret-looking content in one serialised event (the trace lint)."""
    hits = []
    if JWT_RE.search(line):
        hits.append("JWT")
    if PEM_RE.search(line):
        hits.append("PEM block")
    if BEARER_RE.search(line):
        hits.append("bearer token")
    for m in re.finditer(r'"((?:[^"\\]|\\.)+)"\s*:\s*("(?:[^"\\]|\\.)*"|[^,}\]{\[\s]+)?', line):
        k, v = m.group(1), m.group(2)
        if v is not None and SECRET_KEY_RE.search(k) and v.strip('"') not in ("[redacted]", "null", "", "false", "true"):
            hits.append(f"secret-like key {k}")
    return hits


# ------------------------------------------------------------------ mapping
def map_value(spec, record):
    if spec is None:
        return None
    if not isinstance(spec, dict):
        return spec
    if "const" in spec:
        return spec["const"]
    if "template" in spec:
        try:
            return spec["template"].format_map({k: v for k, v in record.items()} if isinstance(record, dict) else {})
        except (KeyError, ValueError, IndexError):
            return None
    v = dig(record, spec.get("field", ""))
    if v is None:
        return spec.get("default")
    if "regex" in spec:
        m = re.search(spec["regex"], str(v))
        v = (m.group(1) if m.groups() else m.group(0)) if m else spec.get("default")
    if "rules" in spec:
        for rule in spec["rules"]:
            if re.search(rule["regex"], str(v)):
                return rule["value"]
        return spec.get("default")
    if spec.get("format") == "epoch_ms":
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return None
    if spec.get("format") == "iso":
        try:
            return int(datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp() * 1000)
        except ValueError:
            return None
    return v


def to_event(source, record, ctx, ts_default):
    m = source.get("map", {})
    ts = map_value(m.get("ts"), record) or ts_default
    kind = map_value(m.get("kind"), record) or source.get("kind", "call")
    ev = {"ts": iso(ts), "ts_ms": ts, "run": ctx["run"], "iteration": ctx["iteration"], "stack": ctx["stack"],
          "source": source["name"], "component": map_value(m.get("component"), record) or source["name"],
          "kind": kind if kind in KINDS else "call", "event": str(map_value(m.get("event"), record) or source["name"])}
    for f in ("txn", "e2e", "corr", "state", "from", "to", "level"):
        v = map_value(m.get(f), record)
        if v not in (None, ""):
            ev[f] = scrub(v) if isinstance(v, str) else v
    detail = {}
    for path in m.get("detail", []):
        v = dig(record, path)
        if v is not None:
            detail[path.split(".")[-1]] = scrub(v, path.split(".")[-1])
    if detail:
        ev["detail"] = detail
    return ev


# ------------------------------------------------------------------ reading sources
def fetch(source, sut, lab_hosts, timeout=30):
    """Records (a list) from one source, or raise."""
    if source["type"] == "http":
        host = urllib.parse.urlparse(source["url"]).hostname or ""
        if host not in lab_hosts and not host.endswith((".localhost", ".test", ".svc", ".svc.cluster.local")):
            raise ValueError(f"non-lab host {host}")
        with urllib.request.urlopen(source["url"], timeout=timeout) as r:
            data = json.load(r)
    elif source["type"] == "command":
        p = subprocess.run(["bash", "-o", "pipefail", "-c", source["command"]], cwd=sut, capture_output=True,
                           text=True, timeout=timeout)
        if p.returncode != 0:
            raise RuntimeError(f"exit {p.returncode}: {(p.stderr or p.stdout).strip()[:200]}")
        out = p.stdout.strip()
        data = json.loads(out) if out else []
    else:
        raise ValueError(f"unknown source type {source['type']}")
    data = dig(data, source["select"]) if source.get("select") else data
    if source.get("single"):
        return [data] if isinstance(data, dict) else []
    if isinstance(data, dict):
        return [dict(v, _key=k) if isinstance(v, dict) else {"_key": k, "value": v} for k, v in data.items()]
    return data if isinstance(data, list) else []


def record_key(source, rec):
    k = source.get("key")
    if k:
        v = dig(rec, k)
        if v is not None:
            return f"{source['name']}:{v}"
    return source["name"] + ":" + hashlib.sha1(json.dumps(rec, sort_keys=True, default=str).encode()).hexdigest()[:16]


class Collector:
    """Collects events for one run: checkpoint reads, pollers while groups run, and runner events."""

    def __init__(self, cfg, sut, lab_hosts, run_id, enabled=True, sample=None):
        self.cfg = cfg or {}
        self.sut = sut
        self.lab_hosts = lab_hosts
        self.run_id = run_id
        self.enabled = enabled
        self.sample = int(sample if sample is not None else self.cfg.get("sample", DEFAULTS["sample"])) or 1
        self.events = []
        self.seen = set()
        self.stats = {}            # source -> {"events": n, "errors": [..]}
        self.lock = threading.Lock()
        self._poll_stop = None
        self._poll_threads = []
        self._poll_state = {}
        self.live = None           # open live file (events as they arrive, for the console); removed by finish
        self.live_path = None
        self.live_count = 0
        self.live_max = int(self.cfg.get("max_events", DEFAULTS["max_events"]))

    def open_live(self, path):
        """Append every kept event to `path` as it arrives (same scrubbing and sampling as the trace). The console tails
        it over SSE while the run is going; finish() deletes it, so only the linted trace.jsonl stays."""
        path.parent.mkdir(parents=True, exist_ok=True)
        self.live_path = path
        self.live = open(path, "w", buffering=1)

    def sources(self, when, env=None):
        """Sources read at checkpoints, or polled while groups run. A checkpoint source with `live: true` is also
        polled (records de-duplicated by key), so its events reach the live file during a group, not only at the
        next checkpoint."""
        out = []
        for s in self.cfg.get("sources", []):
            if env and s.get("envs") and env not in s["envs"]:
                continue           # a source of another kind of stack (e.g. compose services on a kind cluster)
            w = s.get("when", "checkpoint")
            if w == when or (when == "poll" and w == "checkpoint" and s.get("live")):
                out.append(s)
        return out

    def add(self, ev):
        with self.lock:
            self.events.append(ev)
            if self.live and self.keep(ev):
                if self.live_count < self.live_max:
                    self.live.write(json.dumps({k: v for k, v in ev.items() if k != "ts_ms"},
                                               separators=(",", ":"), default=str) + "\n")
                elif self.live_count == self.live_max:
                    self.live.write(json.dumps({"ts": ev["ts"], "run": self.run_id, "iteration": 0, "stack": "-",
                                                "source": "runner", "component": "harness", "kind": "meta",
                                                "event": "live_truncated"}) + "\n")
                self.live_count += 1

    def emit(self, ctx, kind, event, component="harness", **fields):
        ts = fields.pop("ts_ms", None) or now_ms()
        ev = {"ts": iso(ts), "ts_ms": ts, "run": self.run_id, "iteration": ctx["iteration"], "stack": ctx["stack"],
              "source": "runner", "component": component, "kind": kind, "event": event}
        for k, v in fields.items():
            if v not in (None, "", {}, []):
                ev[k] = scrub(v, k) if k == "detail" else v
        self.add(ev)

    def _stat(self, name):
        return self.stats.setdefault(name, {"events": 0, "errors": [], "reads": 0, "failed_reads": 0, "last": None})

    def read(self, source, ctx, diff=False):
        st = self._stat(source["name"])
        if source.get("optional"):
            st["optional"] = True      # absent on some stacks by design (e.g. DC2 outside the DR drill)
        try:
            records = fetch(source, self.sut, self.lab_hosts)
        except Exception as e:  # a source that cannot be read never stops the run; it is recorded
            msg = f"{type(e).__name__}: {str(e)[:160]}"
            st["failed_reads"] += 1
            st["last"] = "error"
            if msg not in st["errors"]:
                st["errors"].append(msg)
                if not source.get("optional"):
                    self.emit(ctx, "meta", "source_error", detail={"source": source["name"], "error": msg})
            return
        st["reads"] += 1
        if st["last"] == "error" and not source.get("optional"):
            # readable again (typically a service that was still starting): the earlier error is history, not state
            self.emit(ctx, "meta", "source_ok", detail={"source": source["name"], "after_errors": st["failed_reads"]})
        st["last"] = "ok"
        t = now_ms()
        if diff:
            prev = self._poll_state.setdefault(source["name"], {})
            cur = {}
            for r in records:
                k = record_key(source, r) if source.get("key") else str(r.get("_key"))
                cur[k] = json.dumps(r, sort_keys=True, default=str)
                if prev.get(k) != cur[k] and (prev or source.get("emit_initial")):
                    ev = to_event(source, r, ctx, t)
                    ev["event"] = ev["event"] if source.get("map", {}).get("event") else f"{source['name']}_{'changed' if k in prev else 'added'}"
                    self.add(ev)
                    st["events"] += 1
            for k in set(prev) - set(cur):
                self.add(to_event(source, {"_key": k}, ctx, t) | {"event": f"{source['name']}_removed"})
                st["events"] += 1
            self._poll_state[source["name"]] = cur
            return
        order = source.get("append_only")
        if order:   # an append-only log: only the records added since the last read are new (no re-keying of all)
            n, prev = len(records), st.get("seen_n", 0)
            if n < prev:
                prev = 0           # the log was reset
            st["seen_n"] = n
            records = records[:n - prev] if order == "newest_first" else records[prev:]
        for r in records:
            if not isinstance(r, dict):
                continue
            key = record_key(source, r)
            with self.lock:
                if key in self.seen and not source.get("samples"):
                    continue
                self.seen.add(key)
            self.add(to_event(source, r, ctx, t))
            st["events"] += 1

    def checkpoint(self, ctx):
        if not self.enabled:
            return
        for s in self.sources("checkpoint", ctx.get("env")):
            self.read(s, ctx)

    def start_polling(self, ctx):
        if not self.enabled or not self.sources("poll", ctx.get("env")):
            return
        self._poll_stop = threading.Event()
        for s in self.sources("poll", ctx.get("env")):
            th = threading.Thread(target=self._poll, args=(s, dict(ctx), self._poll_stop), daemon=True)
            th.start()
            self._poll_threads.append(th)

    def _poll(self, source, ctx, stop):
        interval = max(0.2, float(source.get("interval_s", 5 if source.get("when", "checkpoint") == "checkpoint" else 2)))
        while not stop.is_set():
            self.read(source, ctx, diff=bool(source.get("diff")))
            stop.wait(interval)

    def stop_polling(self):
        if self._poll_stop:
            self._poll_stop.set()
            for th in self._poll_threads:
                th.join(timeout=10)
        self._poll_stop, self._poll_threads = None, []

    # -------------------------------------------------------------- attribution, sampling, budget, writing
    def attribute(self, windows):
        """windows: [(start_ms, end_ms, stack, iteration, scenario, group, case)] from the runner, case windows first
        (they win), then whole-group windows. An event inside one gets its group, and its case and scenario if known.
        Events are looked up by time with a binary search per window (it tried every window for every event:
        events x windows, seconds on a soak)."""
        import bisect
        evs = sorted(self.events, key=lambda e: e["ts_ms"])
        times = [e["ts_ms"] for e in evs]
        done = set()
        for start, end, stack, it, sid, group, case in windows:
            lo, hi = bisect.bisect_left(times, start), bisect.bisect_right(times, end)
            for k in range(lo, hi):
                ev = evs[k]
                if k in done or ev["stack"] != stack or ev["iteration"] != it:
                    continue       # the first window that covers an event wins, as before
                done.add(k)
                ev.setdefault("group", group)
                if case:
                    ev.setdefault("case", case)
                if sid:
                    ev.setdefault("scenario", sid)

    def keep(self, ev):
        if ev["kind"] in ALWAYS_KEEP or self.sample <= 1 or "txn" not in ev:
            return True
        return zlib.crc32(str(ev["txn"]).encode()) % self.sample == 0

    def finish(self, path, max_events=None, max_bytes=None):
        max_events = int(max_events or self.cfg.get("max_events", DEFAULTS["max_events"]))
        max_bytes = int(max_bytes or self.cfg.get("max_bytes", DEFAULTS["max_bytes"]))
        evs = sorted((e for e in self.events if self.keep(e)), key=lambda e: (e["ts_ms"], e["source"]))
        sampled_out = len(self.events) - len(evs)
        lines = [json.dumps({k: v for k, v in e.items() if k != "ts_ms"}, separators=(",", ":"), default=str) for e in evs]
        dropped = {}

        def size():
            return sum(len(x) + 1 for x in lines)
        for tier in ("sample", "payment", "other"):
            if len(lines) <= max_events and size() <= max_bytes:
                break
            idx = [i for i, e in enumerate(evs)
                   if e["kind"] not in ALWAYS_KEEP and ((tier == "sample" and e["kind"] == "sample")
                                                       or (tier == "payment" and e["kind"] != "sample" and "txn" in e)
                                                       or (tier == "other" and e["kind"] != "sample" and "txn" not in e))]
            over = max(len(lines) - max_events, 0)
            if size() > max_bytes:
                avg = max(1, size() // max(len(lines), 1))
                over = max(over, (size() - max_bytes) // avg + 1)
            drop = set(idx[:: max(1, len(idx) // max(over, 1))][:over]) if over < len(idx) else set(idx)
            if drop:
                dropped[tier] = len(drop)
                evs = [e for i, e in enumerate(evs) if i not in drop]
                lines = [x for i, x in enumerate(lines) if i not in drop]
        if dropped:
            meta = {"ts": iso(now_ms()), "run": self.run_id, "iteration": 0, "stack": "-", "source": "runner",
                    "component": "harness", "kind": "meta", "event": "trace_truncated",
                    "detail": {"dropped": dropped, "max_events": max_events, "max_bytes": max_bytes}}
            lines.append(json.dumps(meta, separators=(",", ":")))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + ("\n" if lines else ""))
        if self.live:
            self.live.close()
            self.live = None
            try:
                self.live_path.unlink()
            except OSError:
                pass
        return {"events": len(lines), "bytes": path.stat().st_size, "sample": self.sample, "sampled_out": sampled_out,
                "dropped": dropped, "sources": self.stats, "enabled": self.enabled}


# ------------------------------------------------------------------ lint
def lint_trace(path, schema=None):
    """Schema and secret check of a trace file: list of problems (empty = clean)."""
    if schema is None:
        schema = json.loads((pathlib.Path(__file__).parent / "schema/trace-event.schema.json").read_text())
    sys.path.insert(0, str(pathlib.Path(__file__).parent))
    import lint as _lint
    problems = []
    for n, line in enumerate(pathlib.Path(path).read_text().splitlines(), 1):
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError as e:
            problems.append(f"line {n}: not JSON ({e})")
            continue
        problems += [f"line {n}: {x}" for x in _lint.validate(ev, schema, schema)]
        problems += [f"line {n}: {x}" for x in secrets_in(line)]
    return problems


def main(argv):
    if len(argv) != 2 or argv[0] != "lint":
        print(__doc__.strip().splitlines()[-1])
        return 2
    problems = lint_trace(argv[1])
    for p in problems[:50]:
        print("ERROR", p)
    print("trace lint:", "PASS" if not problems else f"FAIL ({len(problems)} problems)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
