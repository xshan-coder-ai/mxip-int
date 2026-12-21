"""Self-test for change-class selection (classes.py), the runner's --files/--changed-from, --stack and profile runner
guard, and the CI job planner (ci_plan.py), on a fake target and SUT."""
import json
import os
import pathlib
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET

import yaml

CORE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ci_plan  # noqa: E402
import classes  # noqa: E402
import runner  # noqa: E402
import test_runner  # noqa: E402  (module import: its TestCase is not collected twice)

sc = test_runner.sc

CLASSES = {"always": ["lint", "self-test"], "commands": {"self-test": "bash s/self.sh"},
           "classes": {"ledger": {"title": "Ledger", "paths": ["svc/ledger/**"]},
                       "flow": {"title": "Flow", "paths": ["flow/**", "**/Dockerfile*"]},
                       "docs": {"title": "Docs", "paths": ["docs/**", "*.md"]}}}


class GlobTest(unittest.TestCase):
    def test_glob(self):
        m = lambda p, x: bool(classes.glob_re(p).match(x))   # noqa: E731
        self.assertTrue(m("svc/ledger/**", "svc/ledger/src/A.java"))
        self.assertFalse(m("svc/ledger/**", "svc/ledgerx/A.java"))
        self.assertTrue(m("**/Dockerfile*", "Dockerfile"))
        self.assertTrue(m("**/Dockerfile*", "svc/ledger/Dockerfile.migrations"))
        self.assertTrue(m("*.md", "README.md"))
        self.assertFalse(m("*.md", "docs/README.md"))

    def test_classify(self):
        hits, un = classes.classify(CLASSES, ["docs/a.md", "README.md", "svc/ledger/Dockerfile", "new/thing.txt"])
        self.assertEqual(sorted(hits), ["docs", "flow", "ledger"])
        self.assertEqual(un, ["new/thing.txt"])

    def test_lint_classes(self):
        self.assertEqual(classes.lint_classes(CLASSES), [])
        errs = classes.lint_classes({"always": ["lint", "drift"], "commands": {"x": "true"}, "classes": {}})
        self.assertEqual(len(errs), 2)


class SelectionTest(unittest.TestCase):
    make = test_runner.RunnerTest.make
    go = test_runner.RunnerTest.go

    def setUp(self):
        G = "echo '== Case A'; echo '== Case B'; exit 0\n"
        flow = sc("RN-B", "g1", "B")
        flow["classes"] = ["flow"]
        drill_only = sc("CX-Z", "g3", "Z", profiles=("drill",), suite="chaos")
        both = sc("CX-Y", "g1", "A", profiles=("ci", "drill"), suite="chaos")
        both["classes"] = ["flow"]
        self.make({"g1": G, "g2": "exit 0\n", "g3": "echo '== Z'; exit 0\n", "self": "exit 0\n"},
                  [sc("RN-A", "g1", "A"), flow, drill_only, both],
                  extra_groups={"g3": {"stack": "other", "order": 1, "command": "bash s/g3.sh"}})
        h = self.target.dir
        g = yaml.safe_load((h / "groups.yaml").read_text())
        g["stacks"]["other"] = {"env": "compose", "setup": "echo up", "teardown": "echo down"}
        (h / "groups.yaml").write_text(yaml.safe_dump(g))
        (h / "classes.yaml").write_text(yaml.safe_dump(CLASSES))
        t = yaml.safe_load((h / "target.yaml").read_text())
        t["profiles"] = {"drill": {"runner": "lab-runner", "exclude_profiles": ["ci"]}}
        (h / "target.yaml").write_text(yaml.safe_dump(t))
        self.target = runner.lint.Target(h)
        self.assertEqual(runner.lint.lint(self.target)[0], [])
        os.environ.pop("HARNESS_RUNNER", None)

    def tearDown(self):
        os.environ.pop("HARNESS_RUNNER", None)

    def test_decide(self):
        d = classes.decide(self.target, ["svc/ledger/A.java"])
        self.assertEqual(d["classes"], ["ledger"])
        self.assertEqual(d["scenarios"], ["RN-A"])
        self.assertEqual(classes.decide(self.target, ["flow/x.xml"])["scenarios"], ["CX-Y", "RN-B"])
        self.assertEqual(classes.decide(self.target, ["flow/x.xml"], skip_suites=["chaos"])["scenarios"], ["RN-B"])
        self.assertEqual(classes.decide(self.target, ["docs/a.md"])["count"], 0)
        un = classes.decide(self.target, ["new/file"])          # unknown kind of change: every ci scenario
        self.assertEqual(un["classes"], ["unclassified"])
        self.assertEqual(un["scenarios"], ["CX-Y", "RN-A", "RN-B"])
        self.assertEqual(un["stacks"], ["main"])

    def test_docs_only_is_an_empty_pass(self):
        m, v, out = self.go("--files", "docs/a.md")
        self.assertEqual(v["verdict"], "PASS")
        self.assertEqual(m["selected"], [])
        self.assertEqual(m["change"]["classes"], ["docs"])
        self.assertIn("nothing to run", (out / "summary.md").read_text())
        self.assertEqual(ET.parse(out / "junit.xml").getroot().get("tests"), "0")

    def test_class_selection_runs(self):
        m, v, out = self.go("--files", "svc/ledger/A.java")
        self.assertEqual(m["profile"], "ci")
        self.assertEqual(m["selected"], ["RN-A"])
        self.assertEqual(v["verdict"], "PASS")
        self.assertEqual(v["results"]["RN-A"]["status"], "passed")

    def test_stack_filter(self):
        m, v, out = self.go("--profile", "ci", "--stack", "main")
        self.assertEqual(sorted(m["selected"]), ["CX-Y", "RN-A", "RN-B"])
        m, v, out = self.go("--profile", "ci", "--stack", "other")        # nothing ci on that stack
        self.assertEqual(v["verdict"], "PASS")
        self.assertIn("other", m["empty"])
        with self.assertRaises(SystemExit):
            self.go("--profile", "ci", "--stack", "nope")

    def test_drill_guard_and_exclusion(self):
        with self.assertRaises(SystemExit) as e:
            self.go("--profile", "drill", "--run-id", "d1")
        self.assertIn("lab-runner", str(e.exception))
        m, _, _ = self.go("--profile", "drill", "--dry-run", "--run-id", "d2")   # planning is allowed anywhere
        self.assertEqual(m["selected"], ["CX-Z"])                               # CX-Y also in ci: left to PR CI
        os.environ["HARNESS_RUNNER"] = "lab-runner"
        m, v, out = self.go("--profile", "drill", "--run-id", "d3")
        self.assertEqual(v["verdict"], "PASS")
        self.assertEqual(v["results"]["CX-Z"]["status"], "passed")
        self.assertNotIn("CX-Y", m["selected"])

    def test_stack_vars_apply_to_their_stack_only(self):
        h = self.target.dir
        g = yaml.safe_load((h / "groups.yaml").read_text())
        g["stacks"]["other"]["vars"] = {"WINDOW": "90s"}
        (h / "groups.yaml").write_text(yaml.safe_dump(g))
        (self.root / "s/g3.sh").write_text('echo "${WINDOW:-unset}" > "$HARNESS_REPORTS/g3.txt"; echo "== Z"; exit 0\n')
        (self.root / "s/g1.sh").write_text('echo "${WINDOW:-unset}" > "$HARNESS_REPORTS/g1.txt"; echo "== Case A"; echo "== Case B"; exit 0\n')
        self.target = runner.lint.Target(h)
        os.environ["HARNESS_RUNNER"] = "lab-runner"
        m, v, out = self.go("--scenario", "CX-Z,RN-A", "--run-id", "vars")
        self.assertEqual((out / "g3.txt").read_text().strip(), "90s")
        self.assertEqual((out / "g1.txt").read_text().strip(), "unset")

    def test_sources_scoped_to_stack_env(self):
        import tracer
        col = tracer.Collector({"sources": [{"name": "a", "type": "command", "command": "true", "envs": ["compose"], "map": {}},
                                            {"name": "b", "type": "command", "command": "true", "map": {}}]}, self.root, [], "r")
        self.assertEqual([x["name"] for x in col.sources("checkpoint", "kind")], ["b"])
        self.assertEqual([x["name"] for x in col.sources("checkpoint", "compose")], ["a", "b"])

    def test_preflight_refusal_skips_setup_and_teardown(self):
        h = self.target.dir
        g = yaml.safe_load((h / "groups.yaml").read_text())
        g["stacks"]["main"]["preflight"] = 'echo "an old stack is still up"; exit 1'
        g["stacks"]["main"]["setup"] = 'touch "$HARNESS_REPORTS/setup-ran"'
        g["stacks"]["main"]["teardown"] = 'touch "$HARNESS_REPORTS/teardown-ran"'
        (h / "groups.yaml").write_text(yaml.safe_dump(g))
        self.target = runner.lint.Target(h)
        m, v, out = self.go("--scenario", "RN-A", "--run-id", "pre1")
        self.assertEqual(v["verdict"], "FAIL")
        self.assertEqual(v["results"]["RN-A"]["status"], "not-run")
        self.assertIn("preflight: an old stack is still up", v["results"]["RN-A"]["reason"])
        self.assertFalse((out / "setup-ran").exists())
        self.assertFalse((out / "teardown-ran").exists())
        self.assertEqual(m["group_runs"][0]["group"], "(preflight)")
        g["stacks"]["main"]["preflight"] = "true"
        (h / "groups.yaml").write_text(yaml.safe_dump(g))
        self.target = runner.lint.Target(h)
        m, v, out = self.go("--scenario", "RN-A", "--run-id", "pre2")
        self.assertEqual(v["verdict"], "PASS")
        self.assertTrue((out / "setup-ran").exists() and (out / "teardown-ran").exists())

    def test_on_failure_diagnostics_before_teardown(self):
        h = self.target.dir
        g = yaml.safe_load((h / "groups.yaml").read_text())
        g["stacks"]["main"]["on_failure"] = 'echo "container rabbitmq exited (1)"; test ! -e "$HARNESS_REPORTS/teardown-ran"'
        g["stacks"]["main"]["teardown"] = 'touch "$HARNESS_REPORTS/teardown-ran"'
        (h / "groups.yaml").write_text(yaml.safe_dump(g))
        (self.root / "s/g1.sh").write_text("echo '== Case A'; exit 1\n")
        self.target = runner.lint.Target(h)
        m, v, out = self.go("--scenario", "RN-A", "--run-id", "diag", "--no-prereqs")
        diag = [x for x in m["group_runs"] if x["group"] == "(diagnostics)"]
        self.assertEqual(len(diag), 1)
        self.assertEqual(diag[0]["rc"], 0)                    # ran before the teardown
        self.assertIn("rabbitmq exited", (out / diag[0]["log"]).read_text())

    def test_run_always(self):
        self.assertEqual(classes.run_always(self.target, CLASSES), [])
        (self.root / "s/self.sh").write_text("exit 3\n")
        self.assertEqual(classes.run_always(self.target, CLASSES), ["self-test"])

    def test_ci_plan_nightly(self):
        inc, notes = ci_plan.plan_nightly(self.target, ["rainy-partner", "chaos"], [])
        ids = {e["id"]: e for e in inc}
        self.assertEqual(sorted(ids), ["nightly-main", "nightly-other"])
        self.assertIn("--stack main", ids["nightly-main"]["args"])
        self.assertGreaterEqual(ids["nightly-main"]["timeout"], 90)

    def test_ci_plan_pr(self):
        git = lambda *a: subprocess.run(["git", *a], cwd=self.root, check=True, capture_output=True, text=True)  # noqa: E731
        git("init", "-q", "-b", "main")
        git("-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")
        base = git("rev-parse", "HEAD").stdout.strip()
        (self.root / "flow").mkdir()
        (self.root / "flow/x.xml").write_text("<x/>")
        git("-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "flow change")
        inc, notes, d = ci_plan.plan_pr(self.target, base)
        self.assertEqual(d["classes"], ["flow"])
        self.assertEqual([e["id"] for e in inc], ["pr-main"])
        self.assertEqual(inc[0]["args"], f"--changed-from {base} --stack main")
        m, v, _ = self.go(*inc[0]["args"].split(), "--dry-run")
        self.assertEqual(sorted(m["selected"]), ["CX-Y", "RN-B"])
        self.assertTrue(json.dumps({"include": inc}))


class AnnotateTest(unittest.TestCase):
    def test_lines(self):
        import ci_annotate
        m = {"run_id": "r", "verdict": "PASS", "selected": ["A"], "config_hash": "sha256:x",
             "trace": {"events": 9, "lint": "PASS", "sources": {"journal": {"events": 4, "errors": []},
                                                              "queues": {"events": 0, "errors": ["exit 1: not running"]}}}}
        out = ci_annotate.lines(m)
        self.assertEqual([x[0] for x in out], ["notice", "notice", "warning"])
        self.assertIn("journal 4", out[1][2])
        self.assertIn("queues: exit 1", out[2][2])
        self.assertEqual(ci_annotate.lines({"verdict": "FAIL", "state": "finished"})[0][0], "error")
        m["trace"]["sources"]["journal-dc2"] = {"events": 0, "errors": ["service not running"], "optional": True}
        out = ci_annotate.lines(m)
        self.assertNotIn("journal-dc2", out[2][2])                     # optional and absent: not a warning
        self.assertIn("optional, not on this stack: journal-dc2", out[1][2])

    def test_tails_of_failed_groups(self):
        import ci_annotate
        import tempfile
        d = pathlib.Path(tempfile.mkdtemp())
        (d / "logs").mkdir()
        (d / "logs/1-soak.log").write_text("\n".join(f"line {i}" for i in range(200)))
        m = {"group_runs": [{"stack": "s", "group": "(setup)", "rc": 0, "log": "logs/1-s-setup.log"},
                            {"stack": "s", "group": "soak", "rc": 1, "log": "logs/1-soak.log"}]}
        out = ci_annotate.tails(d, m, 5)
        self.assertEqual(out[0], "::group::s/soak exit 1: last 5 of 200 lines of logs/1-soak.log")
        self.assertEqual(out[1:6], [f"line {i}" for i in range(195, 200)])
        self.assertEqual(out[-1], "::endgroup::")
        # diagnostics list the stopped parts' logs first: their head is shown
        (d / "logs/1-s-diagnostics.log").write_text("\n".join(["== containers", "rabbitmq exited (1)"] + ["x"] * 900))
        m["group_runs"].append({"stack": "s", "group": "(diagnostics)", "rc": 0, "log": "logs/1-s-diagnostics.log"})
        out = ci_annotate.tails(d, m, 5)
        i = out.index("::group::s/(diagnostics) exit 0: first 400 of 902 lines of logs/1-s-diagnostics.log")
        self.assertEqual(out[i + 2], "rabbitmq exited (1)")

    def test_env_omit_if(self):
        import presets

        class T:
            cfg = {"env": {"SPIKE": {"value": "{spike}", "omit_if": ["0"]}, "RATE": "{rate}"}, "limits": {}}
        self.assertEqual({k: v for k, v in presets.env_for(T, {"spike": 0, "rate": 5}).items() if not k.startswith("HARNESS_")},
                         {"RATE": "5"})
        self.assertEqual(presets.env_for(T, {"spike": 70, "rate": 5})["SPIKE"], "70")


if __name__ == "__main__":
    unittest.main()


class WatchdogTest(unittest.TestCase):
    def test_missed_only_without_a_recent_scheduled_run(self):
        import datetime as dt
        import ci_watchdog
        now = dt.datetime(2026, 12, 21, 8, 37, tzinfo=dt.timezone.utc)
        late = {"event": "schedule", "created_at": "2026-12-21T06:16:14Z", "display_title": "harness"}
        old = {"event": "schedule", "created_at": "2026-12-19T00:50:00Z", "display_title": "harness"}
        push = {"event": "push", "created_at": "2026-12-21T05:49:01Z", "display_title": "harness"}
        own = {"event": "schedule", "created_at": "2026-12-21T08:37:05Z", "display_title": "harness nightly watchdog"}
        self.assertFalse(ci_watchdog.missed([late, push], now, 26, "harness nightly watchdog"))   # a late run still counts
        self.assertTrue(ci_watchdog.missed([old, push, own], now, 26, "harness nightly watchdog"))   # the watchdog is not one
        self.assertTrue(ci_watchdog.missed([], now, 26))

