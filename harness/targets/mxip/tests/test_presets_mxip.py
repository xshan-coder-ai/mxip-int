"""MXIP presets: P1-P6 resolve, reach soak.sh through the variables it reads, and never set the platform limit L."""
import pathlib
import re
import sys
import unittest

TARGET = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TARGET.parent.parent / "core"))
import lint  # noqa: E402
import presets  # noqa: E402


class MxipPresetsTest(unittest.TestCase):
    def setUp(self):
        self.t = lint.Target(TARGET)

    def test_builtins_are_p1_to_p6_and_lint_clean(self):
        ps = presets.load_presets(self.t)
        self.assertEqual(sorted(n for n, p in ps.items() if p["_builtin"]), ["P1", "P2", "P3", "P4", "P5", "P6"])
        self.assertEqual(presets.lint_presets(self.t), [])

    def test_ch52_values(self):
        r = {n: presets.resolve(self.t, n)["values"] for n in ("P1", "P2", "P3", "P5", "P6")}
        self.assertEqual((r["P1"]["post"], r["P1"]["get"], r["P1"]["steady"]), (10, 10, 60))
        self.assertEqual((r["P2"]["post"], r["P2"]["step"]), (25, 120))
        self.assertEqual((r["P3"]["fi"], r["P3"]["fdur"]), ("ngb_slow_14s", 30))
        self.assertEqual((r["P5"]["post"], r["P5"]["spike_rate"], r["P5"]["spike_min"]), (50, 70, 2))
        self.assertEqual(r["P6"]["fi"], "ngb_down")

    def test_env_matches_what_soak_reads_and_never_sets_l(self):
        soak = (self.t.sut / "scripts/e2e/soak.sh").read_text()
        read = set(re.findall(r'\$\{([A-Z_]+):-', soak))
        for name in ("P1", "P2", "P3", "P4", "P5", "P6"):
            env = {k: v for k, v in presets.resolve(self.t, name)["env"].items() if not k.startswith("HARNESS_")}
            self.assertNotIn("NGB_L", env)
            self.assertTrue(set(env) <= read, set(env) - read)
        env = presets.resolve(self.t, "P2", {"med": "300", "lat": "lognormal"})["env"]
        self.assertEqual(env["NGB_LATENCY"], "lognormal:300:0.6")
        with self.assertRaises(presets.PresetError):
            presets.resolve(self.t, "P2", {"NGB_L": "16"})

    def test_stress_scenarios_name_existing_presets(self):
        names = set(presets.load_presets(self.t))
        c = lint.load(self.t)
        for s in c["scenarios"].values():
            if s.get("preset"):
                self.assertIn(s["preset"], names, s["id"])


if __name__ == "__main__":
    unittest.main()
