"""Self-test for harness/core/tracer.py and its use by the runner: mapping, redaction, sampling, size bound,
checkpoint de-duplication, polling with diffs, source errors, the trace lint, and attribution of events to scenarios."""
import http.server
import json
import pathlib
import sys
import tempfile
import threading
import time
import unittest

import yaml

CORE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))
import runner  # noqa: E402
import tracer  # noqa: E402

CTX = {"run": "r1", "iteration": 1, "stack": "main"}
NOW = int(time.time() * 1000)


def collector(sources=(), **cfg):
    return tracer.Collector({"sources": list(sources), **cfg}, pathlib.Path(tempfile.mkdtemp()), {"localhost", "127.0.0.1"}, "r1")


class MappingTest(unittest.TestCase):
    def test_fields_template_regex_rules(self):
        src = {"name": "calls", "map": {
            "ts": {"field": "request.loggedDate", "format": "epoch_ms"},
            "e2e": {"field": "request.body", "regex": r"Ref>\s*([^<\s]+)"},
            "txn": {"template": "T-{id}"},
            "event": {"field": "request.body", "rules": [{"regex": "SubmitRequest", "value": "Submit"}], "default": "Query"},
            "component": {"const": "bank-mock"}, "kind": {"const": "call"}, "detail": ["response.status", "id"]}}
        rec = {"id": 7, "request": {"loggedDate": NOW, "body": "<SubmitRequest><Ref>E77</Ref><Secret>x</Secret></SubmitRequest>"},
               "response": {"status": 200}}
        ev = tracer.to_event(src, rec, CTX, 0)
        self.assertEqual((ev["e2e"], ev["txn"], ev["event"], ev["component"]), ("E77", "T-7", "Submit", "bank-mock"))
        self.assertEqual(ev["detail"], {"status": 200, "id": 7})
        self.assertNotIn("Secret", json.dumps(ev))            # bodies are never copied
        self.assertEqual(ev["ts_ms"], NOW)
        self.assertEqual(tracer.map_value({"field": "t", "format": "iso"}, {"t": "2026-01-01T00:00:00Z"}), 1767225600000)

    def test_redaction(self):
        jwt = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJvcmJpdCJ9.c2lnbmF0dXJlc2lnbmF0dXJl"
        out = tracer.scrub({"token": "abc", "Authorization": "Bearer xyz", "note": f"got {jwt}", "pem": "-----BEGIN PRIVATE KEY-----x",
                            "b64": "A" * 60, "long": "z" * 500, "signature_ok": True, "signature": "deadbeef"})
        self.assertEqual(out["token"], "[redacted]")
        self.assertEqual(out["Authorization"], "[redacted]")
        self.assertEqual(out["note"], "got [redacted-jwt]")
        self.assertEqual(out["pem"], "[redacted-pem]")
        self.assertIn("[redacted-b64]", out["b64"])
        self.assertLessEqual(len(out["long"]), tracer.MAX_STR + 1)
        self.assertIs(out["signature_ok"], True)
        self.assertEqual(out["signature"], "[redacted]")
        self.assertEqual(tracer.scrub("call with Bearer abcdefghijklmnop123"), "call with Bearer [redacted]")


class CollectorTest(unittest.TestCase):
    def test_sampling_is_stable_and_keeps_faults(self):
        c = collector(sample=4)
        for i in range(400):
            c.add({"ts": tracer.iso(NOW + i), "ts_ms": NOW + i, "run": "r1", "iteration": 1, "stack": "main", "source": "j",
                   "component": "ledger", "kind": "state", "event": "X", "txn": f"T{i}"})
        c.emit(CTX, "fault", "toxic_added")
        out = pathlib.Path(tempfile.mkdtemp()) / "t.jsonl"
        stats = c.finish(out)
        lines = [json.loads(x) for x in out.read_text().splitlines()]
        kept = [e["txn"] for e in lines if "txn" in e]
        self.assertTrue(60 < len(kept) < 140, len(kept))
        self.assertTrue(any(e["kind"] == "fault" for e in lines))
        c2 = collector(sample=4)
        c2.events = list(c.events)
        out2 = out.with_name("t2.jsonl")
        c2.finish(out2)
        self.assertEqual(out.read_text().count("\"txn\""), out2.read_text().count("\"txn\""))
        self.assertEqual(stats["sampled_out"], 400 - len(kept))

    def test_budget_thins_samples_first_and_never_always_kept(self):
        c = collector(max_events=150)
        for i in range(200):
            c.add({"ts": tracer.iso(NOW + i), "ts_ms": NOW + i, "run": "r1", "iteration": 1, "stack": "main", "source": "q",
                   "component": "broker", "kind": "sample", "event": "depth"})
        for i in range(50):
            c.emit(CTX, "oracle", "break", ts_ms=NOW + 500 + i)
        out = pathlib.Path(tempfile.mkdtemp()) / "t.jsonl"
        stats = c.finish(out)
        lines = [json.loads(x) for x in out.read_text().splitlines()]
        self.assertLessEqual(len(lines), 151)
        self.assertEqual(sum(e["kind"] == "oracle" for e in lines), 50)
        self.assertEqual(lines[-1]["event"], "trace_truncated")
        self.assertIn("sample", stats["dropped"])
        c = collector(max_bytes=20000)
        for i in range(400):
            c.emit(CTX, "sample", "depth", detail={"pad": "x" * 150}, ts_ms=NOW + i)
        out = out.with_name("b.jsonl")
        c.finish(out)
        self.assertLess(out.stat().st_size, 21000)

    def test_command_checkpoint_dedupes_by_key(self):
        rows = [{"id": 1, "txn": "T1", "e": "RECEIVED", "ms": NOW}, {"id": 2, "txn": "T1", "e": "COMPLETED", "ms": NOW + 5}]
        src = {"name": "journal", "type": "command", "key": "id", "command": f"echo '{json.dumps(rows)}'",
               "map": {"ts": {"field": "ms", "format": "epoch_ms"}, "txn": {"field": "txn"}, "event": {"field": "e"}, "kind": {"const": "state"}}}
        c = collector([src])
        c.checkpoint(CTX)
        c.checkpoint(CTX)
        self.assertEqual([e["event"] for e in c.events], ["RECEIVED", "COMPLETED"])
        self.assertEqual(c.stats["journal"]["events"], 2)

    def test_source_errors_are_recorded_not_raised(self):
        bad = {"name": "broken", "type": "command", "command": "exit 3", "map": {}}
        quiet = {"name": "maybe", "type": "command", "command": "exit 4", "optional": True, "map": {}}
        far = {"name": "far", "type": "http", "url": "http://bank.example.com/x", "map": {}}
        c = collector([bad, quiet, far])
        c.checkpoint(CTX)
        events = [e["detail"]["source"] for e in c.events if e["event"] == "source_error"]
        self.assertEqual(sorted(events), ["broken", "far"])
        self.assertIn("non-lab host", c.stats["far"]["errors"][0])
        self.assertTrue(c.stats["maybe"]["errors"])

    def test_poll_diff_against_a_live_endpoint(self):
        state = {"proxies": {"bank": {"name": "bank", "enabled": True, "toxics": []}}}

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps(state["proxies"]).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        src = {"name": "faults", "type": "http", "url": f"http://127.0.0.1:{srv.server_port}/proxies", "when": "poll",
               "interval_s": 0.2, "diff": True, "kind": "fault",
               "map": {"kind": {"const": "fault"}, "component": {"const": "proxy"}, "detail": ["name", "enabled", "toxics"]}}
        c = collector([src])
        c.start_polling(CTX)
        time.sleep(0.5)
        state["proxies"] = {"bank": {"name": "bank", "enabled": True, "toxics": [{"name": "reply_lost", "type": "timeout"}]}}
        time.sleep(0.6)
        state["proxies"] = {}
        time.sleep(0.6)
        c.stop_polling()
        srv.shutdown()
        events = [(e["event"], e.get("detail", {}).get("toxics")) for e in c.events]
        self.assertIn(("faults_changed", ["reply_lost"]), events)
        self.assertIn("faults_removed", [e for e, _ in events])
        self.assertNotIn("faults_added", [e for e, _ in events])      # the initial state is a baseline, not an event


class PerformanceTest(unittest.TestCase):
    def test_attribute_matches_the_first_covering_window(self):
        import random
        rnd = random.Random(7)
        c = tracer.Collector({}, ".", [], "r")
        for i in range(3000):
            ev = {"ts_ms": rnd.randrange(0, 100000), "stack": rnd.choice("ab"), "iteration": rnd.choice((1, 2)), "kind": "call"}
            if i % 50 == 0:
                ev["group"] = "preset"          # an event that already names its group keeps it
            c.events.append(ev)
        wins = [(s, s + rnd.randrange(100, 9000), rnd.choice("ab"), rnd.choice((1, 2)), rnd.choice((None, f"S{k}")),
                 f"g{k}", rnd.choice((None, f"c{k}"))) for k, s in enumerate(rnd.randrange(0, 100000) for _ in range(120))]
        want = []
        for ev in c.events:                     # the earlier events x windows loop, as the reference
            out = dict(ev)
            for start, end, stack, it, sid, group, case in wins:
                if out["stack"] == stack and out["iteration"] == it and start <= out["ts_ms"] <= end:
                    out.setdefault("group", group)
                    if case:
                        out.setdefault("case", case)
                    if sid:
                        out.setdefault("scenario", sid)
                    break
            want.append(out)
        c.attribute(wins)
        self.assertEqual(c.events, want)

    def test_append_only_log_reads_only_new_records_and_survives_a_reset(self):
        log = []
        src = {"name": "calls", "type": "http", "url": "http://localhost:1/x", "append_only": "newest_first",
               "map": {"component": {"const": "m"}, "kind": {"const": "call"}, "event": {"field": "op"}}}
        ctx = {"iteration": 1, "stack": "s", "run": "r"}
        c = tracer.Collector({}, ".", [], "r")
        orig = tracer.fetch
        tracer.fetch = lambda source, sut, hosts: list(reversed(log))
        try:
            log += [{"op": f"a{i}"} for i in range(5)]
            c.read(src, ctx)
            log += [{"op": "b"}]
            c.read(src, ctx)
            self.assertEqual([e["event"] for e in c.events], ["a4", "a3", "a2", "a1", "a0", "b"])
            log.clear()
            log += [{"op": "after-reset"}]
            c.read(src, ctx)
            self.assertEqual(c.events[-1]["event"], "after-reset")
        finally:
            tracer.fetch = orig


class LintTest(unittest.TestCase):
    def test_lint_catches_schema_and_secrets(self):
        p = pathlib.Path(tempfile.mkdtemp()) / "t.jsonl"
        good = {"ts": "2026-01-01T00:00:00.000Z", "run": "r", "iteration": 1, "stack": "s", "source": "x", "component": "c",
                "kind": "call", "event": "e"}
        p.write_text(json.dumps(good) + "\n")
        self.assertEqual(tracer.lint_trace(p), [])
        leak = dict(good, detail={"token": "abc123"})
        bad_kind = dict(good, kind="weird")
        jwt = dict(good, event="eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJvcmJpdCJ9.c2lnbmF0dXJlc2lnbmF0dXJl")
        p.write_text("\n".join(json.dumps(x) for x in (leak, bad_kind, jwt)) + "\nnot json\n")
        problems = tracer.lint_trace(p)
        self.assertTrue(any("secret-like key token" in x for x in problems))
        self.assertTrue(any("not one of" in x for x in problems))
        self.assertTrue(any("JWT" in x for x in problems))
        self.assertTrue(any("not JSON" in x for x in problems))


class RunnerTraceTest(unittest.TestCase):
    def make(self, trace_cfg):
        base = pathlib.Path(tempfile.mkdtemp())
        sut = base / "sut"
        (sut / "tests").mkdir(parents=True)
        (sut / "tests/oracle.py").write_text('"""\n  O1 x\n"""\n')
        (sut / "s").mkdir()
        (sut / "s/g1.sh").write_text("echo '== Case A'; sleep 0.3; echo '== Case B'; sleep 0.3; exit 0\n")
        (sut / "s/oracle.sh").write_text("echo 'oracle: PASS'\n")
        # a source whose records fall inside case B's window (written by the driver while it runs)
        (sut / "s/rows.sh").write_text("cat /tmp/" + base.name + "-rows.json 2>/dev/null || echo '[]'\n")
        (sut / "s/g1.sh").write_text(
            "echo '== Case A'; sleep 0.4; echo '== Case B'; sleep 0.1; "
            f"python3 -c \"import json,time;json.dump([{{'id':1,'txn':'T9','ms':int(time.time()*1000),'auth':'Bearer abcdefghijklmnopqrstuv'}}],open('/tmp/{base.name}-rows.json','w'))\"; "
            "sleep 0.3; exit 0\n")
        h = base / "harness" / "targets" / "demo"
        h.mkdir(parents=True)
        (h / "target.yaml").write_text(yaml.safe_dump({"name": "demo", "sut_root": "../../../sut", "checks": {"list": ["O1"]},
                                                      "trace": trace_cfg}))
        (h / "groups.yaml").write_text(yaml.safe_dump({"stacks": {"main": {"env": "compose"}}, "groups": {
            "g1": {"stack": "main", "order": 1, "command": "bash s/g1.sh"},
            "ora": {"stack": "main", "order": 2, "kind": "oracle", "command": "bash s/oracle.sh"}}}))
        (h / "classes.yaml").write_text(yaml.safe_dump({"always": [], "classes": {"c": {"title": "C", "paths": ["x"]}}}))
        (h / "coverage.yaml").write_text(yaml.safe_dump({"items": {}}))
        for sid, case in (("RN-A", "A"), ("RN-B", "B")):
            d = {"id": sid, "suite": "rainy-partner", "title": f"Scenario {sid} title", "tags": ["t"], "classes": ["c"], "env": "compose",
                 "implemented": True, "driver": {"group": "g1", "case": case}, "profiles": ["ci"], "then": {"oracle": ["O1"]},
                 "no_rerun": True, "timeout_s": 60}
            (h / "scenarios/rainy-partner").mkdir(parents=True, exist_ok=True)
            (h / f"scenarios/rainy-partner/{sid}.yaml").write_text(yaml.safe_dump(d))
        return runner.lint.Target(h), base

    SRC = {"sources": [{"name": "rows", "type": "command", "key": "id", "command": "bash s/rows.sh",
                        "map": {"ts": {"field": "ms", "format": "epoch_ms"}, "txn": {"field": "txn"}, "kind": {"const": "state"},
                                "event": {"const": "ROW"}, "detail": ["auth"]}}]}

    def test_trace_written_attributed_and_clean(self):
        t, base = self.make(self.SRC)
        args = runner.parse(["--profile", "ci", "--reports", str(base / "reports")])
        m, v, out = runner.run(args, t)
        lines = [json.loads(x) for x in (out / "trace.jsonl").read_text().splitlines()]
        row = next(e for e in lines if e["event"] == "ROW")
        self.assertEqual((row["scenario"], row["case"], row["group"]), ("RN-B", "B", "g1"))
        self.assertEqual(row["detail"]["auth"], "[redacted]")
        steps = [(e["event"], e.get("case")) for e in lines if e["kind"] == "step"]
        self.assertEqual(steps, [("case_started", "A"), ("case_started", "B"), ("case_passed", "A"), ("case_passed", "B")])
        self.assertTrue(any(e["event"] == "oracle_clean" for e in lines))
        self.assertEqual(m["trace"]["lint"], "PASS")
        self.assertEqual(v["verdict"], "PASS")
        self.assertIn("## Trace", (out / "summary.md").read_text())

    def _steps_for(self, report, script, cases=None):
        t, base = self.make(self.SRC)
        g = {"stack": "main", "order": 1, "command": "bash s/g1.sh", "report": report}
        if cases:
            g["cases"] = cases
        (base / "harness/targets/demo/groups.yaml").write_text(yaml.safe_dump({"stacks": {"main": {"env": "compose"}}, "groups": {
            "g1": g, "ora": {"stack": "main", "order": 2, "kind": "oracle", "command": "bash s/oracle.sh"}}}))
        (base / "sut/s/g1.sh").write_text(script)
        m, v, out = runner.run(runner.parse(["--profile", "ci", "--reports", str(base / "reports")]), runner.lint.Target(t.dir))
        return [(e["event"], e.get("scenario"), e["ts"]) for e in (json.loads(x) for x in (out / "trace.jsonl").read_text().splitlines())
                if e["kind"] == "step" or e["event"] == "group_started"]

    def test_whole_group_starts_all_its_checks_with_the_group(self):
        steps = self._steps_for("whole", "sleep 0.3; exit 0\n")
        names = [(e, s) for e, s, _ in steps]
        self.assertEqual(names[:3], [("group_started", None), ("case_started", "RN-A"), ("case_started", "RN-B")])
        self.assertEqual(names[3:], [("case_passed", "RN-A"), ("case_passed", "RN-B")])

    def test_selftest_starts_the_next_check_after_each_result_line(self):
        steps = self._steps_for("selftest", "sleep 0.2; echo '== First: PASS'; sleep 0.4; echo '== Second: PASS'; exit 0\n",
                                cases={"A": "First", "B": "Second"})
        names = [(e, s) for e, s, _ in steps]
        self.assertEqual(names, [("group_started", None), ("case_started", "RN-A"), ("case_started", "RN-B"),
                                 ("case_passed", "RN-A"), ("case_passed", "RN-B")])
        ts = {(e, s): t for e, s, t in steps}
        gap = (runner.dt.datetime.fromisoformat(ts[("case_started", "RN-B")].replace("Z", "+00:00"))
               - runner.dt.datetime.fromisoformat(ts[("case_started", "RN-A")].replace("Z", "+00:00"))).total_seconds()
        self.assertGreater(gap, 0.15)   # B starts when A's result line is printed, not with the group

    def test_step_mode_waits_for_next_and_auto_plays_the_rest(self):
        t, base = self.make(self.SRC)
        args = runner.parse(["--profile", "ci", "--step", "--run-id", "STEP", "--reports", str(base / "reports")])
        out = base / "reports" / "STEP"
        box = {}
        th = threading.Thread(target=lambda: box.update(r=runner.run(args, runner.lint.Target(t.dir))))
        th.start()
        live = out / "live.jsonl"
        def events():
            return [json.loads(x) for x in live.read_text().splitlines()] if live.exists() else []
        def wait(pred, secs=10):
            end = time.time() + secs
            while time.time() < end:
                if pred(events()):
                    return True
                time.sleep(0.1)
            return False
        self.assertTrue(wait(lambda ev: any(e["event"] == "waiting_next" and e.get("group") == "g1" for e in ev)))
        time.sleep(0.5)
        self.assertFalse(any(e["event"] == "group_started" for e in events()))   # nothing runs until "Run next"
        (out / "next").write_text("")
        self.assertTrue(wait(lambda ev: any(e["event"] == "group_started" for e in ev)))
        (out / "auto").write_text("")      # the oracle group then runs without pausing
        th.join(30)
        m, v, _ = box["r"]
        self.assertTrue(m["step"])
        self.assertEqual(v["verdict"], "PASS")

    def test_evidence_per_check_and_one_report_and_a_friendly_name(self):
        t, base = self.make(self.SRC)
        m, v, out = runner.run(runner.parse(["--profile", "ci", "--reports", str(base / "reports")]), t)
        self.assertEqual(m["evidence"]["checks"], 2, m["evidence"])
        b = json.loads((out / "evidence" / "RN-B.json").read_text())
        self.assertEqual((b["status"], b["events"]), ("passed", 1))       # the row written while B ran is B's evidence
        self.assertIn("--scenario RN-B", b["reproduce"])
        self.assertTrue(any("Case B" in x for x in b["log"]))
        self.assertFalse(any("Case A" in x for x in b["log"]))           # only B's part of the group log
        report = (out / "evidence-report.html").read_text()
        self.assertIn('id="RN-A"', report)
        self.assertIn('id="RN-B"', report)
        self.assertNotIn("abcdefghijklmnopqrstuv", report + (out / "evidence" / "RN-B.html").read_text())   # no token
        self.assertRegex(m["name"], r"^Full check · [A-Z][a-z]+ [A-Z][a-z]+$")
        m2, _, _ = runner.run(runner.parse(["--scenario", "RN-A", "--name", "My  check", "--reports", str(base / "reports")]), t)
        self.assertEqual(m2["name"], "My check")

    def test_evidence_log_lines_are_scrubbed(self):
        import evidence
        self.assertEqual(evidence.scrub_line("apictl login e2e -u admin -p admin -k"), "apictl login e2e -u admin -p [redacted] -k")
        self.assertEqual(evidence.scrub_line("Container lab-postgres-1 Started"), "Container lab-postgres-1 Started")
        self.assertEqual(evidence.scrub_line("PGPASSWORD=x psql"), "PGPASSWORD=[redacted] psql")
        self.assertNotIn("eyJ", evidence.scrub_line("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NSJ9.c2lnbmF0dXJlLXZhbHVl"))

    def test_no_trace_keeps_runner_events_only(self):
        t, base = self.make(self.SRC)
        args = runner.parse(["--profile", "ci", "--no-trace", "--reports", str(base / "reports")])
        m, v, out = runner.run(args, t)
        lines = [json.loads(x) for x in (out / "trace.jsonl").read_text().splitlines()]
        self.assertFalse(any(e["source"] == "rows" for e in lines))
        self.assertTrue(any(e["event"] == "group_finished" for e in lines))


if __name__ == "__main__":
    unittest.main()
