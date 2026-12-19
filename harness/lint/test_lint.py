"""Self-test for harness/lint/lint.py: every check fires on a bad catalogue, and the real catalogue passes."""
import pathlib
import sys
import tempfile
import textwrap
import unittest

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import lint  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parents[2]


def scenario(**over):
    s = {"id": "RN-NGB-B", "suite": "rainy-partner", "title": "Posted, reply lost", "tags": ["ngb"], "classes": ["ledger"],
         "env": "compose", "implemented": True, "driver": {"group": "fault", "case": "B"}, "profiles": ["ci"],
         "then": {"oracle": ["O1"]}, "no_rerun": True, "refs": {"handbook": ["CH-38 Case B"]}, "timeout_s": 120}
    s.update(over)
    return {k: v for k, v in s.items() if v is not None}


class LintTest(unittest.TestCase):
    def make(self, scenarios, coverage=None, extra_files=None):
        tmp = pathlib.Path(tempfile.mkdtemp())
        (tmp / "tests/oracle").mkdir(parents=True)
        (tmp / "tests/oracle/check_invariants.py").write_text('"""Checks:\n  O1  one submit\n  O20-O22 failover\n"""\n')
        (tmp / "scripts").mkdir()
        (tmp / "scripts/fault.sh").write_text("log \"Case A\"\nlog \"Case B\"\n")
        h = tmp / "harness"
        (h / "schema").mkdir(parents=True)
        for f in ("scenario.schema.json", "maps.schema.json"):
            (h / "schema" / f).write_text((REPO / "harness/schema" / f).read_text())
        (h / "groups.yaml").write_text(yaml.safe_dump({
            "stacks": {"main": {"env": "compose", "setup": "scripts/fault.sh"}},
            "groups": {"fault": {"stack": "main", "order": 1, "command": "scripts/fault.sh"}}}))
        (h / "classes.yaml").write_text(yaml.safe_dump({"always": ["lint"], "classes": {"ledger": {"title": "L", "paths": ["x/**"]}}}))
        (h / "coverage.yaml").write_text(yaml.safe_dump(coverage or {"items": {"CH-38 Case B": {}}}))
        for s in scenarios:
            p = h / "scenarios" / s.get("suite", "rainy-partner") / f"{s.get('id', 'X')}.yaml"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(yaml.safe_dump(s))
        for rel, text in (extra_files or {}).items():
            (h / rel).parent.mkdir(parents=True, exist_ok=True)
            (h / rel).write_text(text)
        return tmp

    def errors(self, *a, **k):
        return lint.lint(self.make(*a, **k))[0]

    def assertFires(self, errs, needle):
        self.assertTrue(any(needle in e for e in errs), f"expected an error containing {needle!r}, got {errs}")

    def test_valid_minimal_catalogue_passes(self):
        self.assertEqual(self.errors([scenario()]), [])

    def test_oracle_ranges_are_expanded(self):
        self.assertEqual(self.errors([scenario(then={"oracle": ["O21"]})]), [])

    def test_unknown_oracle_check(self):
        self.assertFires(self.errors([scenario(then={"oracle": ["O99"]})]), "O99 is not implemented")

    def test_schema_enum(self):
        self.assertFires(self.errors([scenario(env="prod")]), "not one of")

    def test_duplicate_id_and_alias(self):
        a = scenario(aliases=["B"])
        b = scenario(suite="sunny", aliases=["B"])
        errs = self.errors([a, b])
        self.assertFires(errs, "duplicate id")
        self.assertFires(errs, "alias 'B'")

    def test_planned_needs_gap_and_no_driver(self):
        self.assertFires(self.errors([scenario(implemented=False)]), "planned scenario has a driver")
        self.assertFires(self.errors([scenario(implemented=False, driver=None)]), "needs a gap reason")

    def test_implemented_carries_no_gap(self):
        self.assertFires(self.errors([scenario(gap="still open somehow")]), "carry no gap")

    def test_unknown_group_and_missing_case(self):
        self.assertFires(self.errors([scenario(driver={"group": "nope", "case": "B"})]), "unknown driver group")
        self.assertFires(self.errors([scenario(driver={"group": "fault", "case": "Z"})]), "case 'Z' not found")

    def test_case_ranges(self):
        self.assertEqual(lint.case_labels("D1-D3"), ["D1", "D2", "D3"])
        self.assertEqual(lint.case_labels("NEG-1"), ["NEG-1"])

    def test_unknown_class(self):
        self.assertFires(self.errors([scenario(classes=["warp"])]), "unknown class warp")

    def test_unregistered_ref(self):
        self.assertFires(self.errors([scenario(refs={"handbook": ["CH-99"]})]), "not registered in coverage.yaml")

    def test_coverage_gate(self):
        planned = scenario(implemented=False, driver=None, gap="driver not written yet")
        self.assertFires(self.errors([planned]), "coverage gate: CH-38 Case B")
        ok = self.errors([planned], coverage={"items": {"CH-38 Case B": {"gap": "driver not written yet"}}})
        self.assertEqual(ok, [])

    def test_stale_gap(self):
        errs = self.errors([scenario()], coverage={"items": {"CH-38 Case B": {"gap": "was open before"}}})
        self.assertFires(errs, "remove the gap")

    def test_non_lab_host(self):
        errs = self.errors([scenario()], extra_files={"runner/x.py": 'U = "https://api.bank.example.com/x"\n'})
        self.assertFires(errs, "non-lab host api.bank.example.com")
        ok = self.errors([scenario()], extra_files={"runner/y.py": 'U = "http://localhost:8089/__admin"\nV = "http://ngb-mock:8080"\n'})
        self.assertEqual(ok, [])

    def test_file_name_must_match(self):
        tmp = self.make([scenario()])
        p = tmp / "harness/scenarios/rainy-partner/RN-NGB-B.yaml"
        p.rename(p.with_name("other.yaml"))
        self.assertFires(lint.lint(tmp)[0], "must be scenarios/rainy-partner/RN-NGB-B.yaml")

    def test_markdown_matrix(self):
        tmp = self.make([scenario()])
        errs, c, cov = lint.lint(tmp)
        md = lint.coverage_markdown(c, cov)
        self.assertIn("| CH-38 Case B |", md)
        self.assertIn("1 of 1 handbook items", md)

    def test_repository_catalogue_passes(self):
        errs, c, _ = lint.lint(REPO)
        self.assertEqual(errs, [], "\n".join(errs))
        self.assertGreater(len(c["scenarios"]), 100)


if __name__ == "__main__":
    unittest.main()
