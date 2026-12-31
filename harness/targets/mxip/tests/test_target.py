"""MXIP target checks: the CI plan keeps the e2e order, and MXIP stays independent of the harness."""
import pathlib
import sys
import tempfile
import unittest

TARGET = pathlib.Path(__file__).resolve().parents[1]
CORE = TARGET.parent.parent / "core"
sys.path.insert(0, str(CORE))
import lint  # noqa: E402
import runner  # noqa: E402
import seam_check  # noqa: E402


class MxipTargetTest(unittest.TestCase):
    def setUp(self):
        self.t = lint.Target(TARGET)

    def test_ci_plan_matches_the_e2e_order(self):
        args = runner.parse(["--profile", "ci", "--dry-run", "--reports", tempfile.mkdtemp()])
        m, v, out = runner.run(args, self.t)
        e2e = next(p for p in m["plan"] if p["stack"] == "e2e-main")
        names = [g["group"] for g in e2e["groups"]]
        self.assertEqual(names[0], "baseline")
        self.assertLess(names.index("oracle-dc1"), names.index("dr-drill"))
        self.assertEqual(names[-1], "oracle-dc2")
        self.assertEqual({p["stack"] for p in m["plan"]}, {"e2e-main", "kind", "ledger-it", "authz-lab"})

    def test_mxip_does_not_depend_on_the_harness(self):
        errors, notes, skipped = seam_check.check(self.t)
        self.assertEqual(errors, [], "\n".join(errors))

    def test_catalogue_lints_clean(self):
        errs, c, cov = lint.lint(self.t)
        self.assertEqual(errs, [], "\n".join(errs))


if __name__ == "__main__":
    unittest.main()


class StackVarsMatchSutCi(unittest.TestCase):
    """The finality stack's vars copy the env of the SUT's own finality job; a drift would run another window."""
    def test_finality_vars(self):
        import yaml
        sut = pathlib.Path(__file__).resolve().parents[4]
        wf = sut / ".github/workflows/nightly-soak.yml"
        if not wf.exists():
            self.skipTest("SUT workflow not present (harness copied out)")
        job_env = yaml.safe_load(wf.read_text())["jobs"]["finality"]["env"]
        vars_ = yaml.safe_load((pathlib.Path(__file__).resolve().parents[1] / "groups.yaml").read_text())["stacks"]["finality"]["vars"]
        self.assertEqual({k: str(v) for k, v in job_env.items()}, vars_)


class MxipStopHintsTest(unittest.TestCase):
    """The console's stop hints match the failure texts seen on real runs (STATUS.md, 2026-12-20), first match wins."""
    SEEN = {
        "a compose stack from an earlier run is still up (17 containers).": None,
        "stopped by the person running the test": None,
        "preflight: tools not installed on this computer: kind helm. Install them, or leave out the checks": None,
        "stack e2e-main did not start: container mxip-rabbitmq-1 exited (1)": "rabbitmq",
        "dependency rabbitmq failed to start: container mxip-rabbitmq-1 is unhealthy": "rabbitmq",
        "Bind for 0.0.0.0:5672 failed: port is already allocated": None,
        "write /var/lib/docker/tmp: no space left on device": None,
    }

    def test_seen_failures_pick_the_right_hint(self):
        import re
        import yaml
        hints = yaml.safe_load((TARGET / "target.yaml").read_text())["console"]["stop_hints"]
        for text, node in self.SEEN.items():
            hit = next((h for h in hints if re.search(h["match"], text, re.I)), None)
            self.assertIsNotNone(hit, text)
            if node:
                self.assertEqual(hit.get("node"), node, text)
