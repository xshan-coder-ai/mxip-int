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
        self.assertEqual({p["stack"] for p in m["plan"]}, {"e2e-main", "kind", "ledger-it"})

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
