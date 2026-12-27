"""Self-test for harness/core/lint.py: every check fires on a bad catalogue; targets in this harness pass."""
import pathlib
import shutil
import sys
import tempfile
import textwrap
import unittest

import yaml

CORE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))
import lint  # noqa: E402

HARNESS = CORE.parent
TERM = "acme" + "pay"    # a SUT term built at run time, so this file never contains it


def scenario(**over):
    s = {"id": "RN-BANK-B", "suite": "rainy-partner", "title": "Posted, reply lost", "tags": ["bank"], "classes": ["ledger"],
         "env": "compose", "implemented": True, "driver": {"group": "fault", "case": "B"}, "profiles": ["ci"],
         "then": {"oracle": ["O1"]}, "no_rerun": True, "refs": {"handbook": ["CH-38 Case B"]}, "timeout_s": 120}
    s.update(over)
    return {k: v for k, v in s.items() if v is not None}


class LintTest(unittest.TestCase):
    def make(self, scenarios, coverage=None, extra_files=None):
        tmp = pathlib.Path(tempfile.mkdtemp())
        sut = tmp / "sut"                              # the system under test: knows nothing of the harness
        (sut / "tests/oracle").mkdir(parents=True)
        (sut / "tests/oracle/check_invariants.py").write_text('"""Checks:\n  O1  one submit\n  O20-O22 failover\n"""\n')
        (sut / "scripts").mkdir()
        (sut / "scripts/fault.sh").write_text("log \"Case A\"\nlog \"Case B\"\n")
        h = tmp / "harness" / "targets" / "demo"      # the target adapter, in a separate tree
        h.mkdir(parents=True)
        (h / "target.yaml").write_text(yaml.safe_dump({"name": "demo", "sut_root": "../../../sut",
                                                      "checks": {"from_docstring": "tests/oracle/check_invariants.py"},
                                                      "lab_hosts": ["bank-mock"], "sut_terms": [TERM]}))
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
        return lint.Target(h)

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

    def test_plan_doc_is_found_in_a_renamed_copy_of_the_harness(self):
        plan = {"title": "Gate", "text": "The ones that matter.", "doc": "docs/GATE.md", "scenarios": ["RN-BANK-B"]}
        target = self.make([scenario()], extra_files={"plans.yaml": yaml.safe_dump({"plans": {"gate": plan}})})
        self.assertFires(lint.lint(target)[0], "doc docs/GATE.md does not exist")
        (target.harness / "docs").mkdir()
        (target.harness / "docs/GATE.md").write_text("# Gate\n")
        self.assertEqual(lint.lint(target)[0], [])
        copy = target.harness.with_name("harness-standalone")
        shutil.copytree(target.harness, copy)
        shutil.rmtree(target.harness)                  # so that only the copy can satisfy the check
        self.assertEqual(lint.lint(lint.Target(copy / "targets/demo"))[0], [])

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
        errs = self.errors([scenario()], extra_files={"drivers/x.py": 'U = "https://api.bank.example.com/x"\n'})
        self.assertFires(errs, "non-lab host api.bank.example.com")
        ok = self.errors([scenario()], extra_files={"drivers/y.py": 'U = "http://localhost:8089/__admin"\nV = "http://bank-mock:8080"\n'})
        self.assertEqual(ok, [])

    def test_sut_root_override(self):
        t = self.make([scenario()])
        moved = t.dir.parent.parent.parent / "elsewhere"
        (t.dir.parent.parent.parent / "sut").rename(moved)
        self.assertFires(lint.lint(lint.Target(t.dir))[0], "does not exist in the SUT")
        self.assertEqual(lint.lint(lint.Target(t.dir, sut=moved))[0], [])

    def test_core_never_names_the_sut(self):
        t = self.make([scenario()])
        t.sut_terms = ["schema"]                 # a word the core does use: the seam check must catch it
        self.assertTrue(lint.core_seam(t))
        t.sut_terms = [TERM]
        self.assertEqual(lint.core_seam(t), [])

    def test_file_name_must_match(self):
        t = self.make([scenario()])
        p = t.dir / "scenarios/rainy-partner/RN-BANK-B.yaml"
        p.rename(p.with_name("other.yaml"))
        self.assertFires(lint.lint(t)[0], "must be scenarios/rainy-partner/RN-BANK-B.yaml")

    def test_markdown_matrix(self):
        t = self.make([scenario()])
        errs, c, cov = lint.lint(t)
        md = lint.coverage_markdown(c, cov)
        self.assertIn("| CH-38 Case B |", md)
        self.assertIn("1 of 1 handbook items", md)

    def test_every_target_in_this_harness_passes(self):
        targets = [d for d in (HARNESS / "targets").iterdir() if (d / "target.yaml").exists()]
        self.assertTrue(targets)
        for d in targets:
            errs, c, _ = lint.lint(lint.Target(d))
            self.assertEqual(errs, [], "\n".join(errs))
            self.assertTrue(c["scenarios"])


if __name__ == "__main__":
    unittest.main()
