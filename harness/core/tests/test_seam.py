"""Self-test for harness/core/seam_check.py: a SUT file that calls into the harness fails; docs and owned files don't."""
import pathlib
import sys
import tempfile
import unittest

import yaml

CORE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))
import lint  # noqa: E402
import seam_check  # noqa: E402


class SeamTest(unittest.TestCase):
    def make(self, files):
        sut = pathlib.Path(tempfile.mkdtemp())
        h = sut / "harness" / "targets" / "demo"
        h.mkdir(parents=True)
        (h / "target.yaml").write_text(yaml.safe_dump({"name": "demo", "sut_root": "../../..", "checks": {"list": ["O1"]},
                                                      "owned_files": [".ci/harness.yml"]}))
        for rel, text in files.items():
            (sut / rel).parent.mkdir(parents=True, exist_ok=True)
            (sut / rel).write_text(text)
        return lint.Target(h)

    def test_clean_sut(self):
        errors, notes, skipped = seam_check.check(self.make({"Makefile": "test:\n\tpytest\n"}))
        self.assertEqual((errors, notes, skipped), ([], [], None))

    def test_code_reference_fails(self):
        errors, notes, _ = seam_check.check(self.make({"Makefile": "check:\n\t./harness/run.sh --profile ci\n"}))
        self.assertEqual(len(errors), 1)
        self.assertIn("Makefile:2", errors[0])

    def test_docs_are_notes_and_owned_files_are_ignored(self):
        errors, notes, _ = seam_check.check(self.make({"README.md": "See harness/README.md\n",
                                                       ".ci/harness.yml": "run: harness/run.sh\n"}))
        self.assertEqual(errors, [])
        self.assertEqual(len(notes), 1)

    def test_similar_names_are_not_references(self):
        errors, notes, _ = seam_check.check(self.make({"x.sh": "use test-harness/ and my_harness/ here\n"}))
        self.assertEqual(errors, [])

    def test_harness_outside_the_sut(self):
        t = self.make({})
        t.sut = pathlib.Path(tempfile.mkdtemp())
        self.assertIsNotNone(seam_check.check(t)[2])


if __name__ == "__main__":
    unittest.main()
