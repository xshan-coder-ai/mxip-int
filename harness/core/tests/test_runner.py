"""Self-test for harness/core/runner.py on a fake target and SUT: selection, prerequisites, case attribution, oracle
verdict, the D-CH57-1 flaky policy, --repeat, --dry-run and the reports."""
import json
import pathlib
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

import yaml

CORE = pathlib.Path(__file__).resolve().parents[1]
HARNESS = CORE.parent
sys.path.insert(0, str(CORE))
import runner  # noqa: E402


def sc(id, group, case, oracle=("O1",), suite="rainy-partner", no_rerun=True, implemented=True, profiles=("ci",), refs=("CH-38",)):
    d = {"id": id, "suite": suite, "title": f"Scenario {id} title", "tags": ["t"], "classes": ["ledger"], "env": "compose",
         "implemented": implemented, "profiles": list(profiles), "then": {"oracle": list(oracle)}, "no_rerun": no_rerun,
         "refs": {"handbook": list(refs)}, "timeout_s": 60}
    if implemented:
        d["driver"] = {"group": group, "case": case}
    else:
        d["gap"] = "not written yet, planned"
    return d


class RunnerTest(unittest.TestCase):
    def make(self, scripts, scenarios, oracle_out="oracle: PASS\n", oracle_rc=0, setup_rc=0, extra_groups=None):
        base = pathlib.Path(tempfile.mkdtemp())
        root = base / "sut"                          # the SUT: scripts and oracle, no harness files
        (root / "tests/oracle").mkdir(parents=True)
        (root / "tests/oracle/check_invariants.py").write_text('"""\n  O1 x\n  O9 y\n"""\n')
        (root / "s").mkdir()
        (root / "s/setup.sh").write_text(f"echo setup; exit {setup_rc}\n")
        (root / "s/oracle.sh").write_text(f"cat <<'X'\n{oracle_out}X\nexit {oracle_rc}\n")
        groups = {"g1": {"stack": "main", "order": 1, "command": "bash s/g1.sh"},
                  "g2": {"stack": "main", "order": 2, "command": "bash s/g2.sh"},
                  "ora": {"stack": "main", "order": 3, "kind": "oracle", "command": "bash s/oracle.sh"}}
        groups.update(extra_groups or {})
        for name, body in scripts.items():
            (root / f"s/{name}.sh").write_text(body)
        h = base / "harness" / "targets" / "demo"   # the target adapter, outside the SUT
        h.mkdir(parents=True)
        (h / "target.yaml").write_text(yaml.safe_dump({"name": "demo", "sut_root": "../../../sut", "config_files": ["s/*.sh"],
                                                      "checks": {"from_docstring": "tests/oracle/check_invariants.py"}}))
        (h / "groups.yaml").write_text(yaml.safe_dump({"stacks": {
            "main": {"env": "compose", "setup": "bash s/setup.sh", "teardown": "echo down"}}, "groups": groups}))
        (h / "classes.yaml").write_text(yaml.safe_dump({"always": ["lint"], "classes": {"ledger": {"title": "L", "paths": ["x/**"]}}}))
        (h / "coverage.yaml").write_text(yaml.safe_dump({"items": {"CH-38": {}}}))
        for s in scenarios:
            p = h / "scenarios" / s["suite"] / f"{s['id']}.yaml"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(yaml.safe_dump(s))
        self.root = root
        self.target = runner.lint.Target(h)
        return root

    def go(self, *argv):
        args = runner.parse(list(argv) + ["--reports", str(self.root.parent / "reports")])
        return runner.run(args, self.target)

    def status(self, v, sid):
        return v["results"][sid]["status"]

    G_OK = "echo '== Case A'; echo '== Case B'; exit 0\n"

    def test_all_pass(self):
        self.make({"g1": self.G_OK, "g2": "echo '== W1'; exit 0\n"},
                  [sc("RN-A", "g1", "A"), sc("RN-B", "g1", "B"), sc("SN-W1", "g2", "W1", ("O9",), suite="sunny")])
        m, v, out = self.go("--profile", "ci")
        self.assertEqual(v["verdict"], "PASS")
        for f in ("manifest.json", "junit.xml", "oracle.json", "summary.md", "coverage-matrix.md", "baseline-diff.md", "results.json"):
            self.assertTrue((out / f).exists(), f)
        tree = ET.parse(out / "junit.xml")
        self.assertEqual(len(tree.findall(".//testcase")), 3)
        self.assertTrue(json.loads((out / "oracle.json").read_text())["clean"])
        commands = [g["group"] for g in v["groups"]]
        self.assertEqual(commands, ["(setup)", "g1", "g2", "(teardown)"])

    def test_a_test_plan_runs_its_scenarios_and_the_lint_checks_it(self):
        self.make({"g1": self.G_OK, "g2": "echo '== W1'; exit 0\n"},
                  [sc("RN-A", "g1", "A"), sc("RN-B", "g1", "B"), sc("SN-W1", "g2", "W1", ("O9",), suite="sunny")])
        h = self.target.dir
        (h / "plans.yaml").write_text(yaml.safe_dump({"plans": {"gate": {"title": "Gate", "scenarios": ["SN-W1", "RN-A"]}}}))
        self.target = runner.lint.Target(h)
        self.assertEqual(runner.lint.lint(self.target)[0], [])
        m, v, out = self.go("--plan", "gate")
        self.assertEqual(sorted(m["selected"]), ["RN-A", "SN-W1"])
        self.assertEqual(m["filters"]["plan"], ["gate"])
        self.assertTrue(m["name"].startswith("Gate · "))
        self.assertEqual(v["verdict"], "PASS")
        with self.assertRaises(SystemExit):
            self.go("--plan", "nope")
        (h / "plans.yaml").write_text(yaml.safe_dump({"plans": {"gate": {"title": "Gate", "doc": "missing.md",
                                                                         "scenarios": ["SN-W1", "SN-W1", "NOPE"]}}}))
        errs = " | ".join(runner.lint.lint(runner.lint.Target(h))[0])
        for want in ("SN-W1 listed twice", "unknown scenario NOPE", "doc missing.md does not exist"):
            self.assertIn(want, errs)

    def test_stop_signal_tears_the_stack_down_and_runs_nothing_more(self):
        self.make({"g1": self.G_OK, "g2": "echo '== W1'; exit 0\n"},
                  [sc("RN-A", "g1", "A"), sc("RN-B", "g1", "B"), sc("SN-W1", "g2", "W1", ("O9",), suite="sunny")])

        def ex(command, cwd, env, timeout, log_path, on_line=None):
            out = runner.default_exec(command, cwd, env, timeout, log_path, on_line)
            if command == "bash s/g1.sh":
                runner.on_stop_signal(15, None)      # as if the console pressed Stop while g1 ran
            return out
        try:
            args = runner.parse(["--profile", "ci", "--reports", str(self.root.parent / "reports")])
            m, v, out = runner.run(args, self.target, executor=ex)
        finally:
            runner.STOP.clear()
        self.assertEqual([g["group"] for g in v["groups"]], ["(setup)", "g1", "(teardown)"])
        for sid in ("RN-A", "RN-B", "SN-W1"):
            self.assertEqual(self.status(v, sid), "not-run", sid)
        self.assertEqual(v["results"]["RN-A"]["reason"], runner.STOPPED)
        self.assertEqual(v["verdict"], "FAIL")
        self.assertEqual(json.loads((out / "manifest.json").read_text())["stopped"], runner.STOPPED)
        self.assertFalse(runner.ACTIVE.is_set())
        with self.assertRaises(KeyboardInterrupt):    # outside a run a signal quits at once
            runner.on_stop_signal(2, None)

    def test_failure_reason_prefers_the_error_line(self):
        out = "== 0. Cluster\nscripts/k8s-e2e/run.sh: line 39: kind: command not found\n== DIAGNOSTICS\n" + \
              "\n".join(f"kube-system pod-{i} 1/1 Running" for i in range(9)) + "\nNo resources found\n"
        self.assertEqual(runner.last_lines(out), "scripts/k8s-e2e/run.sh: line 39: kind: command not found")
        k6 = 'time="x" level=error msg="thresholds on metrics \'checks\' have been crossed"\nCASE FAILED: k6 burst (batch)\n'
        self.assertIn("thresholds", runner.last_lines(k6))

    def test_kube_context_lock(self):
        d = pathlib.Path(tempfile.mkdtemp())
        cfg = lambda ctx, server: yaml.safe_dump({"current-context": ctx, "clusters": [{"name": "c", "cluster": {"server": server}}]})
        (d / "ok").write_text(cfg("kind-lab", "https://127.0.0.1:43211"))
        (d / "other").write_text(cfg("docker-desktop", "https://127.0.0.1:6443"))
        (d / "far").write_text(cfg("kind-lab", "https://prod-api.example.com:443"))
        self.assertIsNone(runner.kube_context_problem(d / "ok", "kind-lab"))
        self.assertIn("not the lab cluster", runner.kube_context_problem(d / "other", "kind-lab"))
        self.assertIn("non-lab API server", runner.kube_context_problem(d / "far", "kind-lab"))
        self.assertIn("no kubeconfig", runner.kube_context_problem(d / "missing", "kind-lab"))

    def test_kube_stack_gets_a_private_kubeconfig_and_stops_off_the_lab_cluster(self):
        self.make({"g1": "echo \"ctx $KUBECONFIG\"; echo '== Case A'; echo '== Case B'; exit 0\n", "g2": "echo '== W1'; exit 0\n"},
                  [sc("RN-A", "g1", "A"), sc("RN-B", "g1", "B"), sc("SN-W1", "g2", "W1", suite="sunny")])
        # setup writes a kubeconfig whose current context is not the lab's: no group may run
        (self.root / "s/setup.sh").write_text(
            "printf 'current-context: docker-desktop\\nclusters: [{name: d, cluster: {server: \"https://127.0.0.1:6443\"}}]\\n' > \"$KUBECONFIG\"\n")
        h = self.target.dir
        g = yaml.safe_load((h / "groups.yaml").read_text())
        g["stacks"]["main"]["kube_context"] = "kind-lab"
        (h / "groups.yaml").write_text(yaml.safe_dump(g))
        self.target = runner.lint.Target(h)
        m, v, out = self.go("--profile", "ci")
        self.assertEqual([x["group"] for x in v["groups"]], ["(setup)", "(teardown)"])
        self.assertIn("lab cluster lock", v["results"]["RN-A"]["reason"])
        self.assertEqual(v["verdict"], "FAIL")
        self.assertFalse(any("harness-kube-" in str(p) for p in out.rglob("*")))   # its keys never reach the reports

    def test_inventory_records_images_and_flags_floating_tags(self):
        rows = runner.parse_inventory("rabbitmq rabbitmq:4-management-alpine sha256:aa\n"
                                      "postgres postgres:18-alpine sha256:bb\nflyway flyway/flyway:12.11-alpine sha256:cc\n"
                                      "ledger acme/ledger:dev sha256:dd\ngrafana grafana/grafana:latest sha256:ee\n"
                                      "pinned busybox@sha256:ff x\nnoise line\n")
        flag = {r["part"]: r["floating"] for r in rows}
        self.assertEqual(flag, {"rabbitmq": True, "postgres": True, "flyway": False, "ledger": False, "grafana": True,
                                "pinned": False})

    def test_headers_attribution(self):
        self.make({"g1": "echo '== Case A'; echo '== Case B'; echo 'CASE FAILED: B wrong'; exit 1\n", "g2": "exit 0\n"},
                  [sc("RN-A", "g1", "A"), sc("RN-B", "g1", "B"), sc("RN-C", "g1", "C")],
                  extra_groups=None)
        # C is never printed: the script stopped at B
        (self.root / "s/g1.sh").write_text("echo '== Case A'; echo '== Case B'; echo 'CASE FAILED: B wrong'; exit 1\n# C\n")
        m, v, out = self.go("--profile", "ci")
        self.assertEqual((self.status(v, "RN-A"), self.status(v, "RN-B"), self.status(v, "RN-C")), ("passed", "failed", "not-run"))
        self.assertIn("CASE FAILED: B wrong", v["results"]["RN-B"]["reason"])
        self.assertEqual(v["verdict"], "FAIL")
        fail = ET.parse(out / "junit.xml").find(".//failure")
        self.assertTrue(fail.get("message").startswith("driver"))

    def test_printed_range_fails_as_a_block(self):
        self.assertEqual(runner.expand_ranges("== R1-R4: pull"), "== R1 R2 R3 R4: pull")
        body = "echo '== R1-R4: MI pulls the file'; echo 'CASE FAILED: R3 break missing'; exit 1\necho R5\n"
        self.make({"g1": body, "g2": "exit 0\n"},
                  [sc("RN-R1", "g1", "R1"), sc("RN-R2", "g1", "R2"), sc("RN-R4", "g1", "R4"), sc("RN-R5", "g1", "R5")])
        m, v, out = self.go("--profile", "ci")
        self.assertEqual([self.status(v, x) for x in ("RN-R1", "RN-R2", "RN-R4", "RN-R5")], ["failed", "failed", "failed", "not-run"])

    def test_oracle_break_fails_listed_scenarios_and_the_run(self):
        self.make({"g1": self.G_OK, "g2": "exit 0\n"},
                  [sc("RN-A", "g1", "A", ("O1",)), sc("RN-B", "g1", "B", ("O9",))],
                  oracle_out="BREAK O1 2 SubmitTransfer calls at the mock for MXE1\noracle: FAIL (1 breaks)\n", oracle_rc=1)
        m, v, out = self.go("--profile", "ci")
        self.assertEqual(self.status(v, "RN-A"), "failed")
        self.assertEqual(v["results"]["RN-A"]["oracle_failed"], ["O1"])
        self.assertEqual(self.status(v, "RN-B"), "passed")
        self.assertEqual(v["verdict"], "FAIL")
        o = json.loads((out / "oracle.json").read_text())
        self.assertFalse(o["clean"])
        self.assertIn("O1", o["breaks_by_check"])
        self.assertIn("O1", ET.parse(out / "junit.xml").find(".//failure").get("message"))
        self.assertIn("O1 2 SubmitTransfer", (out / "summary.md").read_text())

    def test_break_on_unlisted_check_still_fails_the_run(self):
        self.make({"g1": self.G_OK, "g2": "exit 0\n"}, [sc("RN-A", "g1", "A", ("O9",))],
                  oracle_out="BREAK O1 something\n", oracle_rc=1)
        m, v, out = self.go("--profile", "ci")
        self.assertEqual(self.status(v, "RN-A"), "passed")
        self.assertEqual(v["verdict"], "FAIL")

    def test_oracle_crash_is_a_failure(self):
        self.make({"g1": self.G_OK, "g2": "exit 0\n"}, [sc("RN-A", "g1", "A")], oracle_out="Traceback: boom\n", oracle_rc=1)
        m, v, out = self.go("--profile", "ci")
        self.assertEqual(v["verdict"], "FAIL")
        self.assertEqual(v["oracle"][0]["breaks"][0]["check"], "ORACLE")

    def test_flaky_only_when_rerun_allowed(self):
        flip = "if [ -f /tmp/{m} ]; then echo '== Case A'; exit 0; else touch /tmp/{m}; echo '== Case A'; echo 'CASE FAILED'; exit 1; fi\n"
        marker = f"flip-{id(self)}"
        self.make({"g1": flip.format(m=marker), "g2": "exit 0\n"}, [sc("SN-A", "g1", "A", (), suite="sunny", no_rerun=False)])
        m, v, out = self.go("--profile", "ci")
        self.assertEqual(self.status(v, "SN-A"), "flaky")
        self.assertTrue(any(g["rerun"] for g in v["groups"]))
        marker2 = marker + "b"
        self.make({"g1": flip.format(m=marker2), "g2": "exit 0\n"}, [sc("RN-A", "g1", "A", no_rerun=True)])
        m, v, out = self.go("--profile", "ci")
        self.assertEqual(self.status(v, "RN-A"), "failed")
        self.assertFalse(any(g["rerun"] for g in v["groups"]))
        for x in (marker, marker2):
            pathlib.Path(f"/tmp/{x}").unlink(missing_ok=True)

    def test_selftest_attribution(self):
        groups = {"demo": {"stack": "main", "order": 0, "command": "bash s/demo.sh --selftest normal late", "report": "selftest",
                           "cases": {"normal": "Send a normal payment", "late": "The bank answers too late"}}}
        self.make({"g1": self.G_OK, "g2": "exit 0\n",
                   "demo": "echo '== Send a normal payment: PASS'; echo '== The bank answers too late: FAIL'; exit 1\n"},
                  [sc("SN-N", "demo", "normal", (), suite="sunny"), sc("RN-L", "demo", "late", ())], extra_groups=groups)
        m, v, out = self.go("--profile", "ci")
        self.assertEqual((self.status(v, "SN-N"), self.status(v, "RN-L")), ("passed", "failed"))

    def test_prereqs_and_no_prereqs(self):
        self.make({"g1": self.G_OK, "g2": "echo '== W1'; exit 0\n"}, [sc("RN-A", "g1", "A"), sc("SN-W1", "g2", "W1", suite="sunny")])
        m, v, out = self.go("--scenario", "SN-W1", "--dry-run")
        self.assertEqual([g["group"] for g in m["plan"][0]["groups"]], ["g1", "g2", "ora"])
        m, v, out = self.go("--scenario", "SN-W1", "--dry-run", "--no-prereqs")
        self.assertEqual([g["group"] for g in m["plan"][0]["groups"]], ["g2", "ora"])
        self.assertIsNone(v)
        self.assertFalse((out / "junit.xml").exists())

    def test_alias_selection_and_unknown_id(self):
        s = sc("RN-A", "g1", "A")
        s["aliases"] = ["Case A"]
        self.make({"g1": self.G_OK, "g2": "exit 0\n"}, [s])
        m, v, out = self.go("--scenario", "Case A", "--dry-run")
        self.assertEqual(m["selected"], ["RN-A"])
        with self.assertRaises(SystemExit):
            self.go("--scenario", "NOPE", "--dry-run")

    def test_setup_failure(self):
        self.make({"g1": self.G_OK, "g2": "exit 0\n"}, [sc("RN-A", "g1", "A")], setup_rc=1)
        m, v, out = self.go("--profile", "ci")
        self.assertEqual(self.status(v, "RN-A"), "not-run")
        self.assertEqual(v["verdict"], "FAIL")

    def test_repeat_keeps_a_failure(self):
        marker = f"rep-{id(self)}"
        body = f"if [ -f /tmp/{marker} ]; then echo '== Case A'; echo 'CASE FAILED'; exit 1; else touch /tmp/{marker}; echo '== Case A'; exit 0; fi\n"
        self.make({"g1": body, "g2": "exit 0\n"}, [sc("RN-A", "g1", "A")])
        m, v, out = self.go("--profile", "ci", "--repeat", "2")
        pathlib.Path(f"/tmp/{marker}").unlink(missing_ok=True)
        self.assertEqual(self.status(v, "RN-A"), "failed")
        self.assertEqual(sum(1 for g in v["groups"] if g["group"] == "g1"), 2)

    def test_planned_scenario_is_skipped(self):
        self.make({"g1": self.G_OK, "g2": "exit 0\n"},
                  [sc("RN-A", "g1", "A"), sc("RN-P", None, None, implemented=False)],
                  )
        (self.target.dir / "coverage.yaml").write_text(yaml.safe_dump({"items": {"CH-38": {}}}))
        m, v, out = self.go("--profile", "ci")
        self.assertEqual(self.status(v, "RN-P"), "planned")
        self.assertEqual(v["verdict"], "PASS")
        self.assertIsNotNone(ET.parse(out / "junit.xml").find(".//skipped"))

    def test_baseline_diff(self):
        self.make({"g1": self.G_OK, "g2": "exit 0\n"}, [sc("RN-A", "g1", "A"), sc("RN-B", "g1", "B")])
        self.go("--profile", "ci", "--run-id", "2026-01-01T000000")
        (self.root / "s/g1.sh").write_text("echo '== Case A'; echo '== Case B'; echo 'CASE FAILED'; exit 1\n")
        m, v, out = self.go("--profile", "ci", "--run-id", "2026-01-02T000000")
        diff = (out / "baseline-diff.md").read_text()
        self.assertIn("2026-01-01T000000", diff)
        self.assertIn("| RN-B | passed | failed |", diff)

    def test_cli_guards(self):
        with self.assertRaises(SystemExit):
            runner.parse([])
        with self.assertRaises(SystemExit):
            runner.parse(["--profile", "ci", "--repeat", "0"])
        self.assertTrue(runner.parse(["--watch"]).watch)           # console only: no selection needed

    def test_config_hash_changes_with_config(self):
        self.make({"g1": self.G_OK, "g2": "exit 0\n"}, [sc("RN-A", "g1", "A")])
        h1, files = runner.config_hash(self.root, ["s/*.sh"])
        (self.root / "s/setup.sh").write_text("echo changed\n")
        h2, _ = runner.config_hash(self.root, ["s/*.sh"])
        self.assertNotEqual(h1, h2)
        self.assertIn("s/setup.sh", files)

    def test_sut_untouched_and_reports_outside_it(self):
        self.make({"g1": self.G_OK, "g2": "exit 0\n"}, [sc("RN-A", "g1", "A")])
        before = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*"))
        m, v, out = self.go("--profile", "ci")
        after = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*"))
        self.assertEqual(before, after)
        self.assertNotIn(str(self.root), str(out))
        self.assertEqual(m["target"], "demo")

    def test_bundled_target_plans_in_order(self):
        targets = [d for d in (HARNESS / "targets").iterdir() if (d / "target.yaml").exists()]
        for d in targets:
            t = runner.lint.Target(d)
            args = runner.parse(["--profile", "ci", "--dry-run", "--reports", tempfile.mkdtemp()])
            m, v, out = runner.run(args, t)
            for p in m["plan"]:
                orders = [t_ for t_ in p["groups"]]
                self.assertTrue(orders, p)
        e2e = next(p for p in m["plan"] if p["stack"] == "e2e-main")
        names = [g["group"] for g in e2e["groups"]]
        self.assertEqual(names[0], "baseline")
        self.assertLess(names.index("oracle-dc1"), names.index("dr-drill"))
        self.assertEqual(names[-1], "oracle-dc2")


if __name__ == "__main__":
    unittest.main()
