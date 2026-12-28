"""Self-test for the console server (core/console.py) and the live event file, on a fake target and SUT: API, loopback
and token guards, run documents, trace replay, SSE replay and live follow, preset save refusals, starting runs."""
import http.client
import json
import os
import pathlib
import sys
import threading
import time
import unittest
from unittest import mock

import yaml

CORE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import console  # noqa: E402
import runner  # noqa: E402
import test_runner  # noqa: E402  (module import: its TestCase is not collected twice)
import tracer  # noqa: E402

sc = test_runner.sc
CONSOLE = {"title": "Demo Harness", "subtitle": "fake", "suites": {"rainy-partner": {"name": "When partners misbehave"}},
           "plain": "plain.yaml", "states": {"COMPLETED": "completed"},
           "say": [{"kind": "state", "text": "The notebook marked {pay} as {state}"}],
           "stop_hints": [{"match": "rabbit", "title": "The waiting line couldn't start", "plain": "It stopped.", "node": "gw"}],
           "kinds": [{"id": "all", "title": "Everything", "suites": ["rainy-partner"]}],
           "days": [{"preset": "B1", "title": "Normal day"}],
           "topology": {"nodes": [{"id": "gw", "label": "Gateway", "role": "system", "x": 0, "y": 0},
                                  {"id": "bank", "label": "Bank mock", "role": "mock", "x": 1, "y": 0}],
                        "edges": [{"from": "gw", "to": "bank"}]},
           "components": {"bank-mock": "bank"}, "metrics": [{"id": "f", "title": "In flight", "event": "in_flight", "field": "n", "limit": "L"}],
           "fault_levels": {"tcp": "proxy"}}


class ConsoleTest(unittest.TestCase):
    make = test_runner.RunnerTest.make
    go = test_runner.RunnerTest.go

    def setUp(self):
        self.make({"g1": "echo '== Case A'; echo '== Case B'; exit 0\n", "g2": "exit 0\n"},
                  [sc("RN-A", "g1", "A"), sc("RN-B", "g1", "B")])
        h = self.target.dir
        t = yaml.safe_load((h / "target.yaml").read_text())
        t.update(console=CONSOLE, parameters={"rate": {"type": "int", "min": 1, "max": 50, "default": 5, "group": "load"}},
                 limits={"L": {"value": 8, "env": "BANK_L", "source": "fixture"}})
        (h / "target.yaml").write_text(yaml.safe_dump(t))
        (h / "plain.yaml").write_text(yaml.safe_dump({"rules": {}, "scenarios": {
            "RN-A": {"title": "A payment goes through", "why": "The basic job.", "steps": [["Ask", "It is accepted"], ["Pay", "The bank says yes"]]}}}))
        (h / "presets/builtin").mkdir(parents=True)
        (h / "presets/builtin/B1.yaml").write_text(yaml.safe_dump({"name": "B1", "builtin": True, "title": "Base", "values": {"rate": 10}}))
        self.target = runner.lint.Target(h)
        console.presets.write_lock(self.target)
        self.assertEqual(runner.lint.lint(self.target)[0], [])
        self.reports = self.root.parent / "reports"
        self.srv, self.con = console.serve(self.target, 0, self.reports, background=True)
        self.port = self.srv.server_address[1]

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        if self.con.proc and self.con.proc.poll() is None:
            self.con.proc.kill()

    def req(self, method, path, body=None, host=None, token=True):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Host": host or f"127.0.0.1:{self.port}"}
        data = None
        if body is not None:
            data = json.dumps(body)
            headers["Content-Type"] = "application/json"
            if token:
                headers["X-Harness-Token"] = self.con.token
        c.request(method, path, data, headers)
        r = c.getresponse()
        raw = r.read()
        c.close()
        try:
            return r.status, json.loads(raw)
        except ValueError:
            return r.status, raw

    def sse(self, path, until_end=True, timeout=10):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        c.request("GET", path, headers={"Host": f"127.0.0.1:{self.port}"})
        r = c.getresponse()
        events, cur = [], {}
        while True:
            line = r.fp.readline().decode()
            if not line:
                break
            line = line.rstrip("\n")
            if line.startswith("event: "):
                cur["event"] = line[7:]
            elif line.startswith("data: "):
                cur["data"] = json.loads(line[6:])
            elif line == "" and cur:
                events.append(cur)
                if cur.get("event") == "end" and until_end:
                    break
                cur = {}
        c.close()
        return events

    # ------------------------------------------------------------------ tests
    def test_lint_console(self):
        self.assertEqual(console.lint_console(yaml.safe_load((self.target.dir / "target.yaml").read_text())), [])
        bad = {"limits": {}, "console": {"topology": {"nodes": [{"id": "a"}, {"id": "a"}], "edges": [{"from": "a", "to": "z"}]},
                                         "components": {"x": "nope"}, "metrics": [{"id": "m", "limit": "L"}]}}
        self.assertEqual(len(console.lint_console(bad)), 4)
        h = self.target.dir
        (h / "plain.yaml").write_text(yaml.safe_dump({"rules": {"O99": "x"}, "scenarios": {"NOPE": {"title": "t"}, "RN-A": {"why": "no title"}}}))
        errs = console.lint_console(yaml.safe_load((h / "target.yaml").read_text()), self.target, {"RN-A", "RN-B"}, {"O1"}, {"B1"})
        self.assertEqual(len(errs), 3, errs)

    def test_static_and_meta(self):
        st, page = self.req("GET", "/")
        self.assertEqual(st, 200)
        self.assertIn(b"app.js", page)
        st, m = self.req("GET", "/api/meta")
        self.assertEqual(m["title"], "Demo Harness")
        self.assertEqual(m["limits"]["L"]["value"], 8)
        self.assertEqual(m["topology"]["edges"], [{"from": "gw", "to": "bank"}])
        st, cat = self.req("GET", "/api/catalogue")
        self.assertEqual([s["id"] for s in cat["scenarios"]], ["RN-A", "RN-B"])
        self.assertEqual(cat["scenarios"][0]["stack"], "main")
        a = next(x for x in cat["scenarios"] if x["id"] == "RN-A")
        self.assertEqual((a["plain_title"], a["why"], len(a["steps"])), ("A payment goes through", "The basic job.", 2))
        b = next(x for x in cat["scenarios"] if x["id"] == "RN-B")
        self.assertEqual(b["plain_title"], b["title"])                      # falls back to the engineer title
        self.assertEqual(m["stop_hints"][0]["node"], "gw")
        self.assertEqual(m["kinds"][0]["id"], "all")
        st, page = self.req("GET", "/classic/")
        self.assertEqual(st, 200)
        self.assertIn(b"/classic/app.js", page)
        st, ps = self.req("GET", "/api/presets")
        self.assertEqual(ps[0]["name"], "B1")

    def test_guards(self):
        self.assertEqual(self.req("GET", "/api/meta", host="evil.example:80")[0], 403)      # DNS rebinding
        self.assertEqual(self.req("POST", "/api/runs", {"profile": "ci"}, token=False)[0], 403)
        self.assertEqual(self.req("GET", "/api/runs/..%2F..%2Fetc")[0], 404)
        with self.assertRaises(SystemExit):
            console.serve(self.target, 0, self.reports, host="0.0.0.0")

    def test_resolve_and_save(self):
        st, r = self.req("GET", "/api/resolve?preset=B1&set=rate=20")
        self.assertEqual((r["values"]["rate"], r["origins"]["rate"]), (20, "set"))
        st, r = self.req("GET", "/api/resolve?preset=B1&set=BANK_L=9")
        self.assertIn("limit", r["error"])                                                      # limits refused
        self.assertEqual(self.req("POST", "/api/presets", {"name": "B1", "base": "B1"})[0], 400)  # built-in kept
        st, out = self.req("POST", "/api/presets", {"name": "Fast one", "base": "B1", "sets": {"rate": 30}})
        self.assertEqual(st, 200, out)
        saved = yaml.safe_load((self.target.harness / out["saved"]).read_text())
        self.assertEqual((saved["overrides"], saved["base"]), ({"rate": 30}, "B1"))
        self.assertTrue(saved["config_hash"].startswith("sha256:"))
        self.assertEqual(self.req("POST", "/api/presets", {"name": "Bad", "base": "B1", "sets": {"L": 9}})[0], 400)

    def test_run_documents_trace_and_replay(self):
        m, v, out = self.go("--profile", "ci", "--run-id", "r1")
        self.assertEqual(v["verdict"], "PASS")
        self.assertFalse((out / "live.jsonl").exists())                    # removed at finish; trace.jsonl stays
        st, runs = self.req("GET", "/api/runs")
        self.assertEqual([(r["id"], r["verdict"], r["state"]) for r in runs], [("r1", "PASS", "finished")])
        st, doc = self.req("GET", "/api/runs/r1")
        self.assertEqual({r["id"]: r["status"] for r in doc["results"]}, {"RN-A": "passed", "RN-B": "passed"})
        self.assertEqual(doc["junit"]["counts"], {"passed": 2})
        self.assertIn("junit.xml", doc["files"])
        st, tr = self.req("GET", "/api/runs/r1/trace")
        names = [e["event"] for e in tr["events"]]
        self.assertIn("run_started", names)
        self.assertIn("case_passed", names)
        self.assertIn("run_finished", names)
        evs = self.sse("/api/runs/r1/events")
        self.assertEqual(evs[-1]["event"], "end")
        self.assertEqual(evs[-1]["data"]["verdict"], "PASS")
        self.assertEqual(len([e for e in evs if e["event"] == "trace"]), len(tr["events"]))
        st, raw = self.req("GET", "/api/runs/r1/file/junit.xml")
        self.assertEqual(st, 200)
        self.assertEqual(self.req("GET", "/api/runs/r1/file/logs")[0], 404)
        self.assertIn("1-g1.log", doc["logs"])
        st, raw = self.req("GET", "/api/runs/r1/log/1-g1.log")
        self.assertEqual(st, 200)
        self.assertIn(b"Case A", raw)
        self.assertEqual(self.req("GET", "/api/runs/r1/log/..%2Fmanifest.json")[0], 404)
        self.assertEqual(self.req("GET", "/api/runs/nope")[0], 404)

    def test_live_follow(self):
        d = self.reports / "live1"
        d.mkdir(parents=True)
        (d / "manifest.json").write_text(json.dumps({"run_id": "live1", "state": "running", "selected": []}))
        ev = lambda n: json.dumps({"ts": "2026-12-19T00:00:0%d.000Z" % n, "run": "live1", "iteration": 0, "stack": "main",  # noqa: E731
                                   "source": "runner", "component": "harness", "kind": "meta", "event": f"e{n}"})
        (d / "live.jsonl").write_text(ev(1) + "\n" + ev(2) + "\n")
        got = []
        th = threading.Thread(target=lambda: got.extend(self.sse("/api/runs/live1/events")))
        th.start()
        time.sleep(1.0)
        with open(d / "live.jsonl", "a") as f:
            f.write(ev(3) + "\n")
        time.sleep(1.0)
        (d / "live.jsonl").unlink()
        (d / "manifest.json").write_text(json.dumps({"run_id": "live1", "state": "finished", "verdict": "FAIL"}))
        th.join(timeout=10)
        self.assertEqual([e["data"]["event"] for e in got if e["event"] == "trace"], ["e1", "e2", "e3"])
        self.assertEqual(got[-1], {"event": "end", "data": {"verdict": "FAIL", "state": "finished"}})

    def test_preset_pinned_to_a_runner(self):
        import ci_plan
        h = self.target.dir
        t = yaml.safe_load((h / "target.yaml").read_text())
        t["preset_runners"] = {"B1": "lab"}
        (h / "target.yaml").write_text(yaml.safe_dump(t))
        self.target = runner.lint.Target(h)
        self.assertEqual(runner.lint.lint(self.target)[0], [])
        os.environ.pop("HARNESS_RUNNER", None)
        with self.assertRaises(SystemExit) as e:
            self.go("--preset", "B1", "--scenario", "RN-A", "--run-id", "pin1")
        self.assertIn("runs only on the 'lab' runner", str(e.exception))
        inc, notes = ci_plan.plan_nightly(self.target, [], ["B1"])
        self.assertEqual(inc, [])
        self.assertIn("only on the lab runner", notes[0])
        t["preset_runners"] = {"NOPE": "lab"}
        (h / "target.yaml").write_text(yaml.safe_dump(t))
        self.assertTrue(any("NOPE" in x for x in runner.lint.lint(runner.lint.Target(h))[0]))

    def test_start_run(self):
        self.assertEqual(self.req("POST", "/api/runs", {"profile": "prod"})[0], 400)
        self.assertEqual(self.req("POST", "/api/runs", {"scenarios": ["NOPE"]})[0], 400)
        self.assertEqual(self.req("POST", "/api/runs", {"preset": "B1", "sets": {"BANK_L": 12}})[0], 400)
        self.assertEqual(self.req("POST", "/api/runs", {})[0], 400)
        st, r = self.req("POST", "/api/runs", {"scenarios": ["RN-A"], "dry_run": True})
        self.assertEqual(st, 200, r)
        self.con.proc.wait(timeout=60)
        self.assertEqual(self.con.proc.returncode, 0, (self.reports / r["run"] / "console.log").read_text())
        m = json.loads((self.reports / r["run"] / "manifest.json").read_text())
        self.assertEqual(m["selected"], ["RN-A"])
        self.assertEqual(self.req("POST", f"/api/runs/{r['run']}/stop", {})[0], 404)       # finished: nothing to stop


    def test_trace_is_whole_compressed_and_follows_from_an_offset(self):
        import gzip as gz
        d = self.reports / "big-1"
        (d / "logs").mkdir(parents=True)
        (d / "manifest.json").write_text(json.dumps({"run_id": "big-1", "state": "running", "selected": []}))
        line = lambda i: json.dumps({"ts": f"2026-12-21T00:00:{i % 60:02d}Z", "kind": "call", "event": f"e{i}", "component": "x"})
        (d / "live.jsonl").write_text("\n".join(line(i) for i in range(60005)) + "\n" + '{"ts": "partial')
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        c.request("GET", "/api/runs/big-1/trace", headers={"Host": f"127.0.0.1:{self.port}", "Accept-Encoding": "gzip"})
        r = c.getresponse()
        self.assertEqual(r.getheader("Content-Encoding"), "gzip")
        body = json.loads(gz.decompress(r.read()))
        self.assertEqual(len(body["events"]), 60005)              # all of them (the old cap stopped at 50,000)
        self.assertEqual(body["events"][-1]["event"], "e60004")     # the line caught mid-write is left out
        self.assertFalse(body["truncated"])
        # follow from where the trace ended: only what comes next, then the end
        import threading
        def finish():
            time.sleep(1.2)
            with open(d / "live.jsonl", "w") as f:
                f.write("\n".join(line(i) for i in range(60007)) + "\n")   # the partial line completed, one more
            time.sleep(1.2)
            (d / "live.jsonl").unlink()
            (d / "manifest.json").write_text(json.dumps({"run_id": "big-1", "state": "finished", "verdict": "PASS"}))
        threading.Thread(target=finish, daemon=True).start()
        evs = self.sse("/api/runs/big-1/events?from=60005", timeout=30)
        self.assertEqual([e["data"]["event"] for e in evs if e["event"] == "trace"], ["e60005", "e60006"])
        self.assertEqual(evs[-1]["event"], "end")

    def test_test_plans_are_test_lists_in_their_own_order(self):
        (self.target.dir / "plans.yaml").write_text(yaml.safe_dump({"plans": {"gate": {"title": "Gate", "text": "t",
                                                                                         "scenarios": ["SN-W1", "RN-A"]}}}))
        self.con._stamp_last = None
        kinds = self.req("GET", "/api/meta")[1]["kinds"]
        plan = [k for k in kinds if k.get("plan") == "gate"]
        self.assertEqual(plan, [{"id": "plan-gate", "title": "Gate", "text": "t", "plan": "gate", "scenarios": ["SN-W1", "RN-A"]}])

    def test_lab_state_walks_the_target_files_at_most_once(self):
        walks, walk = [], self.con._walk
        def slow_walk():
            walks.append(1)
            time.sleep(0.2)                    # long enough for every thread below to arrive meanwhile
            return walk()
        with mock.patch.object(console, "STAMP_TTL_S", 3600), mock.patch.object(self.con, "_walk", slow_walk):
            with self.con._stamp_lock:         # after a walk that the lab's thread may have under way
                self.con._stamp_last = None
            askers = [threading.Thread(target=self.con._stamp) for _ in range(4)]    # as the lab's own threads do
            for t in askers:
                t.start()
            for _ in range(3):
                self.req("GET", "/api/lab")
            for t in askers:
                t.join()
        self.assertEqual(len(walks), 1)        # it was 100+ walks per request: tens of seconds on Windows

    def test_catalogue_is_cached_until_a_target_file_changes(self):
        first = self.con.catalogue_doc()
        self.assertIs(self.con.catalogue_doc(), first)
        p = self.con.target.dir / "plain.yaml"
        p.write_text(p.read_text() + "\n# touched\n")
        os.utime(p, ns=(time.time_ns() + 10**9, time.time_ns() + 10**9))
        self.assertIs(self.con.catalogue_doc(), first)          # the files are looked at most every STAMP_TTL_S
        self.con._stamp_last = (self.con._stamp_last[0] - console.STAMP_TTL_S, self.con._stamp_last[1])
        self.assertIsNot(self.con.catalogue_doc(), first)

    def test_stop_is_sent_once(self):
        (self.root / "s/g1.sh").write_text("echo '== Case A'; sleep 20; echo '== Case B'\n")
        st, r = self.req("POST", "/api/runs", {"scenarios": ["RN-A"]})
        self.assertEqual(st, 200, r)
        rid = r["run"]
        for _ in range(100):                         # wait until the runner is inside g1
            if (self.reports / rid / "live.jsonl").exists() and "group_started" in (self.reports / rid / "live.jsonl").read_text():
                break
            time.sleep(0.1)
        st1, r1 = self.req("POST", f"/api/runs/{rid}/stop", {})
        st2, r2 = self.req("POST", f"/api/runs/{rid}/stop", {})
        self.assertEqual((st1, st2), (200, 200))
        self.assertNotIn("already", r1)
        self.assertTrue(r2.get("already"))           # the second press sends nothing: the teardown is not cut
        self.con.proc.wait(timeout=60)
        m = json.loads((self.reports / rid / "manifest.json").read_text())
        self.assertEqual(m.get("stopped"), "stopped by the person running the test")
        groups = [g["group"] for g in json.loads((self.reports / rid / "results.json").read_text()).get("groups", [])] or \
                 [g["group"] for g in m.get("group_runs", [])]
        self.assertIn("(teardown)", groups)

    def test_cleanup_runs_the_stack_teardown(self):
        m, v, out = self.go("--scenario", "RN-A")
        rid = m["run_id"]
        self.assertEqual(self.req("POST", "/api/runs/nope-1/cleanup", {})[0], 404)
        self.assertEqual(self.req("GET", f"/api/runs/{rid}/cleanup")[1]["state"], "none")
        st, r = self.req("POST", f"/api/runs/{rid}/cleanup", {})
        self.assertEqual(st, 200, r)
        self.assertEqual(r["stacks"], ["main"])
        for _ in range(100):
            state = self.req("GET", f"/api/runs/{rid}/cleanup")[1]["state"]
            if state != "running":
                break
            time.sleep(0.1)
        self.assertEqual(state, "done")
        self.assertEqual((out / "logs" / "cleanup-main.log").read_text().strip(), "down")
        self.assertIn("cleanup-main.log", self.req("GET", f"/api/runs/{rid}")[1]["logs"])


    def _wait(self, pred, secs=30):
        end = time.time() + secs
        while time.time() < end:
            v = pred()
            if v:
                return v
            time.sleep(0.1)
        return None

    def test_a_finished_run_is_cleaned_up_by_itself(self):
        st, r = self.req("POST", "/api/runs", {"scenarios": ["RN-A"]})
        self.assertEqual(st, 200, r)
        rid = r["run"]
        self.con.proc.wait(timeout=60)
        state = self._wait(lambda: (lambda x: x if x["state"] in ("done", "failed") else None)(self.req("GET", f"/api/runs/{rid}/cleanup")[1]))
        self.assertEqual((state["state"], state["auto"], state["stacks"]), ("done", True, ["main"]))
        self.assertEqual((self.reports / rid / "logs" / "cleanup-main.log").read_text().strip(), "down")

    def test_step_mode_runs_a_batch_per_press_then_plays_the_rest(self):
        st, r = self.req("POST", "/api/runs", {"scenarios": ["RN-A"], "step": True})
        self.assertEqual(st, 200, r)
        rid, live = r["run"], self.reports / r["run"] / "live.jsonl"
        self.assertIn("--step", r["args"])
        done = self.reports / rid / "trace.jsonl"      # the live file is removed when the run ends
        text = lambda: live.read_text() if live.exists() else done.read_text() if done.exists() else ""
        self.assertTrue(self._wait(lambda: "waiting_next" in text()))
        time.sleep(0.4)
        self.assertNotIn("group_started", text())
        self.assertEqual(self.req("POST", f"/api/runs/{rid}/next", {})[0], 200)
        self.assertTrue(self._wait(lambda: "group_started" in text()))
        self.req("POST", f"/api/runs/{rid}/auto", {})     # plays the rest, if any is left by now (200, or 404 if over)
        self.con.proc.wait(timeout=60)
        self.assertEqual(self.req("POST", f"/api/runs/{rid}/next", {})[0], 404)      # over: nothing to release
        self.assertTrue(json.loads((self.reports / rid / "manifest.json").read_text())["step"])
        # the run's automatic clean-up refuses new starts (409) while it goes: wait for it, as a person would
        self.assertTrue(self._wait(lambda: self.req("GET", f"/api/runs/{rid}/cleanup")[1]["state"] in ("done", "failed")))
        self.assertNotIn("--step", self.req("POST", "/api/runs", {"scenarios": ["RN-A"], "step": True, "dry_run": True})[1]["args"])


class LiveFileTest(unittest.TestCase):
    def test_live_file_follows_and_is_removed(self):
        base = pathlib.Path(__import__("tempfile").mkdtemp())
        col = tracer.Collector({"sample": 2}, base, [], "r")
        col.open_live(base / "live.jsonl")
        ctx = {"iteration": 0, "stack": "s"}
        col.emit(ctx, "meta", "hello")
        col.add({"ts": tracer.iso(1), "ts_ms": 1, "run": "r", "iteration": 0, "stack": "s", "source": "x", "component": "c",
                 "kind": "state", "event": "e", "txn": "keep-me-or-not"})
        lines = (base / "live.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(lines[0])["event"], "hello")
        self.assertTrue(all("ts_ms" not in json.loads(x) for x in lines))
        kept = col.keep(col.events[1])
        self.assertEqual(len(lines), 2 if kept else 1)                 # sampled the same way as the trace
        col.finish(base / "trace.jsonl")
        self.assertFalse((base / "live.jsonl").exists())
        self.assertEqual(tracer.lint_trace(base / "trace.jsonl"), [])

    def test_live_checkpoint_sources_are_polled_too(self):
        cfg = {"sources": [{"name": "calls", "type": "command", "command": "echo '[{\"id\": 1}, {\"id\": 2}]'", "key": "id",
                            "live": True, "map": {"component": {"const": "c"}, "kind": {"const": "call"}, "event": {"const": "e"}}},
                           {"name": "late", "type": "command", "command": "echo '[]'", "map": {}}]}
        col = tracer.Collector(cfg, pathlib.Path("."), [], "r")
        self.assertEqual([s["name"] for s in col.sources("poll")], ["calls"])
        self.assertEqual([s["name"] for s in col.sources("checkpoint")], ["calls", "late"])
        ctx = {"run": "r", "iteration": 0, "stack": "s"}
        col.read(cfg["sources"][0], ctx)            # as the poller would
        col.checkpoint(ctx)                          # then the checkpoint: no duplicates
        self.assertEqual(len([e for e in col.events if e["source"] == "calls"]), 2)


    def test_source_recovers_after_startup_errors(self):
        flag = pathlib.Path(__import__("tempfile").mkdtemp()) / "up"
        src = {"name": "mock", "type": "command", "command": f"test -e {flag} && echo '[]' || exit 7", "map": {}}
        col = tracer.Collector({"sources": [src]}, pathlib.Path("."), [], "r")
        ctx = {"run": "r", "iteration": 0, "stack": "s"}
        col.read(src, ctx)                       # still starting
        flag.write_text("")
        col.read(src, ctx)                       # readable now, nothing recorded yet
        names = [e["event"] for e in col.events]
        self.assertEqual(names, ["source_error", "source_ok"])
        st = col.stats["mock"]
        self.assertEqual((st["reads"], st["failed_reads"], st["last"], st["events"]), (1, 1, "ok", 0))


if __name__ == "__main__":
    unittest.main()


class LabTest(unittest.TestCase):
    """The console's lab: nothing on launch, Prep (clean then setup), Play on the warm stack, one job at a time, Run all
    cleans up after, idle clean-up, a failed warm-up is an error with its reason."""
    make = test_runner.RunnerTest.make

    def setUp(self, setup_rc=0):
        self._tick = console.LAB_TICK_S
        console.LAB_TICK_S = 0.2
        self.make({"g1": "echo '== Case A'; echo '== Case B'; exit 0\n", "g2": "echo '== W1'; exit 0\n"},
                  [sc("SN-BASE", "base", "setup"), sc("RN-A", "g1", "A"), sc("RN-B", "g1", "B"), sc("SN-W1", "g2", "W1")],
                  setup_rc=setup_rc, extra_groups={"base": {"stack": "main", "order": 0, "command": "bash s/setup.sh", "report": "whole"}})
        self.reports = self.root.parent / "reports"
        self.srv, self.con = console.serve(self.target, 0, self.reports, background=True)
        self.port = self.srv.server_address[1]

    def tearDown(self):
        console.LAB_TICK_S = self._tick
        self.srv.shutdown()
        self.srv.server_close()
        if self.con.proc and self.con.proc.poll() is None:
            self.con.proc.kill()

    req = ConsoleTest.req

    def lab(self):
        return self.req("GET", "/api/lab")[1]

    def settle(self, secs=60):
        end = time.time() + secs
        while time.time() < end:
            d = self.lab()
            if not d["busy"]:
                return d
            time.sleep(0.2)
        self.fail("the lab job did not finish")

    def test_nothing_runs_on_launch_then_play_warms_up_first(self):
        d = self.lab()
        self.assertEqual((d["state"], d["active"], d["busy"], d["session"]), ("cold", None, False, []))
        self.assertEqual(d["default_stack"], "main")
        st, r = self.req("POST", "/api/lab/play", {"scenarios": ["RN-A"]})
        self.assertEqual(st, 200, r)
        self.assertEqual(self.req("POST", "/api/lab/play", {"scenarios": ["SN-W1"]})[0], 409)   # one at a time
        d = self.settle()
        self.assertEqual(d["state"], "ready", d)
        self.assertEqual(len(d["session"]), 2)                      # the warm-up, then the play
        self.assertEqual(d["results"]["SN-BASE"]["status"], "passed")    # the warm-up's own check
        self.assertEqual(d["results"]["RN-A"]["status"], "passed")
        prep, play = (json.loads((self.reports / r / "manifest.json").read_text()) for r in d["session"])
        self.assertTrue(prep["prep"])
        self.assertTrue(prep["name"].startswith("Warm-up"))
        self.assertTrue(play["warm"])
        groups = [g["group"] for g in play["group_runs"]]
        self.assertNotIn("(teardown)", groups)                      # the system stays warm
        self.assertNotIn("base", groups)                            # no second setup
        self.assertNotIn("(teardown)", [g["group"] for g in prep["group_runs"]])
        self.assertTrue(list((self.reports / "lab").glob("*-cleanup-main.log")))   # Prep cleaned up first
        # a second play reuses the warm system: no new warm-up
        self.assertEqual(self.req("POST", "/api/lab/play", {"scenarios": ["SN-W1"]})[0], 200)
        d = self.settle()
        self.assertEqual((d["state"], len(d["session"]), d["results"]["SN-W1"]["status"]), ("ready", 3, "passed"))
        # the old start is refused while the lab is warm (its preflight would refuse a stack that is up)
        self.assertEqual(self.req("POST", "/api/runs", {"scenarios": ["RN-A"]})[0], 409)
        page = self.req("GET", "/api/lab/evidence")[1].decode()
        self.assertIn('id="RN-A"', page)
        self.assertIn('id="SN-W1"', page)
        self.assertEqual(self.req("POST", "/api/lab/clean", {})[0], 200)
        self.assertEqual(self.settle()["state"], "cold")

    def test_a_run_started_outside_the_lab_blocks_prep_and_clean_up(self):
        d = self.reports / "2026-12-21T000000"
        d.mkdir(parents=True)
        (d / "manifest.json").write_text(json.dumps({"run_id": d.name, "state": "running", "selected": []}))
        (d / "live.jsonl").write_text("")
        self.assertEqual(self.lab()["outside"], d.name)
        for what in ("prep", "clean"):
            st, r = self.req("POST", f"/api/lab/{what}", {})
            self.assertEqual((st, r.get("run")), (409, d.name))
        os.utime(d / "live.jsonl", (time.time() - 600, time.time() - 600))   # a crashed run's old file does not block
        self.assertIsNone(self.lab()["outside"])

    def test_run_all_cleans_up_after_and_idle_cleans_up(self):
        self.assertEqual(self.req("POST", "/api/lab/all", {"scenarios": ["SN-BASE", "RN-A", "RN-B", "SN-W1"]})[0], 200)
        d = self.settle()
        self.assertEqual(d["state"], "cold", d)
        self.assertEqual({k: v["status"] for k, v in d["results"].items()},
                         {"SN-BASE": "passed", "RN-A": "passed", "RN-B": "passed", "SN-W1": "passed"})
        self.con.lab_idle_s = 0.5
        self.assertEqual(self.req("POST", "/api/lab/prep", {})[0], 200)
        self.assertEqual(self.settle()["state"], "ready")
        end = time.time() + 10
        while time.time() < end and self.lab()["state"] != "cold":
            time.sleep(0.2)
        self.assertEqual(self.lab()["state"], "cold")               # nothing played for a while: cleaned up by itself

    def test_a_failed_warm_up_is_an_error_with_its_reason(self):
        self.tearDown()
        self.setUp(setup_rc=1)
        self.assertEqual(self.req("POST", "/api/lab/play", {"scenarios": ["RN-A"]})[0], 200)
        d = self.settle()
        self.assertEqual(d["state"], "error", d)
        self.assertTrue(d["error"])
        self.assertNotIn("RN-A", d["results"])                      # never played on a system that did not start
        self.assertEqual(self.req("POST", "/api/lab/play", {"scenarios": ["NOPE"]})[0], 400)
