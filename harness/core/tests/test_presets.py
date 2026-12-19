"""Self-test for harness/core/presets.py and its use by the runner: resolution order and origins, type and range
checks, platform limits refused, env templates, saving, the built-in lock, the void rule and driver environment."""
import json
import pathlib
import sys
import tempfile
import unittest

import yaml

CORE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))
import lint  # noqa: E402
import presets  # noqa: E402
import runner  # noqa: E402

PARAMS = {"rate": {"type": "int", "min": 1, "max": 100, "default": 10, "unit": "req/s"},
          "mode": {"type": "str", "options": ["open", "closed"], "default": "open"},
          "lat": {"type": "str", "options": ["fixed", "none"], "default": "fixed"},
          "ms": {"type": "int", "min": 0, "max": 5000, "default": 100},
          "ratio": {"type": "float", "min": 0, "max": 1, "default": 0.5},
          "on": {"type": "bool", "default": False},
          "seed": {"type": "int", "min": 0, "max": 99999, "default": 7},
          "sample": {"type": "int", "min": 1, "max": 100, "default": 1}}
ENV = {"LOAD_RATE": "{rate}", "LATENCY": {"choose": "lat", "templates": {"fixed": "fixed:{ms}", "none": "none"}}}
LIMITS = {"L": {"value": 8, "env": "BANK_LIMIT", "source": "lab config"}}


class PresetTest(unittest.TestCase):
    def make(self, builtins=None, users=None, lock=True, extra=None):
        base = pathlib.Path(tempfile.mkdtemp())
        sut = base / "sut"
        (sut / "s").mkdir(parents=True)
        (sut / "s/g1.sh").write_text('echo "== Case A rate=$LOAD_RATE lat=$LATENCY seed=$HARNESS_SEED limit=${BANK_LIMIT:-unset}"; exit 0\n')
        (sut / "s/cfg.txt").write_text("v1\n")
        h = base / "harness" / "targets" / "demo"
        (h / "presets/builtin").mkdir(parents=True)
        cfg = {"name": "demo", "sut_root": "../../../sut", "checks": {"list": ["O1"]}, "config_files": ["s/cfg.txt"],
               "parameters": PARAMS, "limits": LIMITS, "env": ENV, "trace_sample_param": "sample"}
        cfg.update(extra or {})
        (h / "target.yaml").write_text(yaml.safe_dump(cfg))
        for name, values in (builtins or {"P1": {"rate": 20}, "P2": {"rate": 40, "lat": "none"}}).items():
            (h / f"presets/builtin/{name}.yaml").write_text(yaml.safe_dump({"name": name, "builtin": True, "values": values}))
        for name, doc in (users or {}).items():
            (h / f"presets/{presets.slug(name)}.yaml").write_text(yaml.safe_dump(dict(doc, name=name)))
        (h / "groups.yaml").write_text(yaml.safe_dump({"stacks": {"main": {"env": "compose"}},
                                                       "groups": {"g1": {"stack": "main", "order": 1, "command": "bash s/g1.sh"}}}))
        (h / "classes.yaml").write_text(yaml.safe_dump({"always": [], "classes": {"c": {"title": "C", "paths": ["x"]}}}))
        (h / "coverage.yaml").write_text(yaml.safe_dump({"items": {}}))
        sc = {"id": "ST-A", "suite": "stress", "title": "Stress scenario A", "tags": ["t"], "classes": ["c"], "env": "compose",
              "implemented": True, "driver": {"group": "g1", "case": "A"}, "profiles": ["nightly"], "then": {"oracle": []},
              "no_rerun": True, "timeout_s": 60, "preset": "P2"}
        (h / "scenarios/stress").mkdir(parents=True)
        (h / "scenarios/stress/ST-A.yaml").write_text(yaml.safe_dump(sc))
        t = lint.Target(h)
        if lock:
            presets.write_lock(t)
        return t

    def test_resolution_order_and_origins(self):
        t = self.make(users={"Fast bank": {"base": "P2", "overrides": {"lat": "fixed", "ms": 30}}})
        r = presets.resolve(t, "Fast bank", {"rate": "55"})
        self.assertEqual(r["values"]["rate"], 55)
        self.assertEqual(r["origins"], {"rate": "set", "mode": "default", "lat": "preset:Fast bank", "ms": "preset:Fast bank",
                                        "ratio": "default", "on": "default", "seed": "default", "sample": "default"})
        self.assertEqual((r["name"], r["base"]), ("Fast bank", "P2"))
        self.assertEqual(presets.resolve(t, "P2")["origins"]["rate"], "base:P2")
        self.assertEqual(presets.resolve(t, "fast-bank")["name"], "Fast bank")      # slug works too

    def test_types_ranges_options(self):
        t = self.make()
        for sets, msg in (({"rate": "abc"}, "expected int"), ({"rate": "101"}, "above the maximum 100 req/s"),
                          ({"rate": "0"}, "below the minimum"), ({"mode": "half"}, "not one of"),
                          ({"on": "maybe"}, "expected bool"), ({"rtae": "5"}, "did you mean 'rate'")):
            with self.assertRaises(presets.PresetError) as cm:
                presets.resolve(t, "P1", sets)
            self.assertIn(msg, str(cm.exception))
        r = presets.resolve(t, None, {"on": "yes", "ratio": "0.25"})
        self.assertEqual((r["values"]["on"], r["values"]["ratio"]), (True, 0.25))

    def test_platform_limits_refused_by_name_and_env(self):
        t = self.make()
        for key in ("L", "l", "BANK_LIMIT"):
            with self.assertRaises(presets.PresetError) as cm:
                presets.resolve(t, "P1", {key: "12"})
            self.assertIn("platform limit L", str(cm.exception))
        t = self.make(users={"Sneaky": {"base": "P1", "overrides": {"L": 99}}})
        self.assertTrue(any("platform limit" in e for e in presets.lint_presets(t)))

    def test_env_templates(self):
        t = self.make()
        env = presets.resolve(t, "P1", {"ms": "250"})["env"]
        self.assertEqual((env["LOAD_RATE"], env["LATENCY"], env["HARNESS_PARAM_MS"]), ("20", "fixed:250", "250"))
        self.assertEqual(presets.resolve(t, "P2")["env"]["LATENCY"], "none")
        t = self.make(extra={"env": {"BANK_LIMIT": "{rate}"}})
        self.assertTrue(any("platform limit" in e for e in presets.lint_presets(t)))

    def test_save(self):
        t = self.make()
        path = presets.save(t, "P2 · fast bank", "P2", {"ms": "30", "rate": "40"}, "faster bank", saved_by="tester", config_hash="h1")
        doc = yaml.safe_load(path.read_text())
        self.assertEqual(path.name, "p2-fast-bank.yaml")
        self.assertEqual(doc["overrides"], {"ms": 30})                      # rate=40 equals the base: not stored
        self.assertEqual((doc["base"], doc["saved_by"], doc["config_hash"]), ("P2", "tester", "h1"))
        for name, base, msg in (("P1", "P1", "built-in"), ("x", "P1", "2 to 40"), ("ok name", "P9", "not a built-in"),
                                ("P2 · fast bank", "P2", "exists")):
            with self.assertRaises(presets.PresetError) as cm:
                presets.save(t, name, base)
            self.assertIn(msg, str(cm.exception))
        presets.save(t, "P2 · fast bank", "P2", {"ms": "40"}, force=True)
        self.assertEqual(yaml.safe_load(path.read_text())["overrides"], {"ms": 40})
        self.assertEqual(presets.lint_presets(t), [])

    def test_builtin_lock(self):
        t = self.make()
        self.assertEqual(presets.lint_presets(t), [])
        p = t.dir / "presets/builtin/P1.yaml"
        p.write_text(p.read_text().replace("20", "21"))
        self.assertTrue(any("without updating builtin.lock" in e for e in presets.lint_presets(t)))
        presets.write_lock(t)
        self.assertEqual(presets.lint_presets(t), [])
        (t.dir / "presets/builtin/P3.yaml").write_text(yaml.safe_dump({"name": "P3", "builtin": True, "values": {}}))
        self.assertTrue(any("P3.yaml" in e for e in presets.lint_presets(t)))
        t2 = self.make(lock=False)
        self.assertTrue(presets.lint_presets(t2))
        (t2.dir / "presets/builtin/P1.yaml").write_text(yaml.safe_dump({"name": "P1", "values": {}}))
        presets.write_lock(t2)
        self.assertTrue(any("builtin: true" in e for e in presets.lint_presets(t2)))

    def test_runner_preset_env_selection_and_manifest(self):
        t = self.make()
        rep = tempfile.mkdtemp()
        args = runner.parse(["--preset", "P2", "--set", "lat=fixed", "--set", "ms=300", "--reports", rep])
        m, v, out = runner.run(args, t)
        self.assertEqual(m["selected"], ["ST-A"])                           # --preset alone selects scenarios declaring P2
        self.assertEqual(m["preset"]["origins"]["ms"], "set")
        self.assertEqual(m["preset"]["env"]["LATENCY"], "fixed:300")
        self.assertNotIn("HARNESS_PARAM_MS", m["preset"]["env"])
        log = (out / "logs/1-g1.log").read_text()
        self.assertIn("rate=40 lat=fixed:300 seed=7 limit=unset", log)      # drivers got the env; the limit never set
        self.assertEqual(m["seed"], 7)
        self.assertEqual(v["verdict"], "PASS")

    def test_no_preset_keeps_driver_defaults(self):
        t = self.make()
        args = runner.parse(["--profile", "nightly", "--reports", tempfile.mkdtemp()])
        m, v, out = runner.run(args, t)
        self.assertIn("rate= lat= seed=4711", (out / "logs/1-g1.log").read_text())
        self.assertIsNone(m["preset"])

    def test_void_when_config_changed_since_save(self):
        t = self.make()
        chash, _ = runner.config_hash(t.sut, t.config_files)
        presets.save(t, "Saved here", "P1", {"ms": "50"}, config_hash=chash)
        args = runner.parse(["--preset", "Saved here", "--scenario", "ST-A", "--reports", tempfile.mkdtemp()])
        self.assertEqual(runner.run(args, t)[1]["verdict"], "PASS")
        (t.sut / "s/cfg.txt").write_text("v2\n")
        args = runner.parse(["--preset", "Saved here", "--scenario", "ST-A", "--reports", tempfile.mkdtemp()])
        m, v, out = runner.run(args, t)
        self.assertEqual(v["verdict"], "VOID")
        self.assertIn("void", m["void"])

    def test_preset_errors_stop_before_running(self):
        t = self.make()
        with self.assertRaises(SystemExit) as cm:
            runner.run(runner.parse(["--preset", "P1", "--set", "L=9", "--reports", tempfile.mkdtemp()]), t)
        self.assertIn("platform limit", str(cm.exception))
        with self.assertRaises(SystemExit):
            runner.run(runner.parse(["--preset", "nope", "--reports", tempfile.mkdtemp()]), t)

    def test_trace_sampling_from_preset(self):
        t = self.make()
        args = runner.parse(["--preset", "P2", "--set", "sample=25", "--reports", tempfile.mkdtemp()])
        m, v, out = runner.run(args, t)
        self.assertEqual(m["trace"]["sample"], 25)

    def test_bundled_targets_presets_lint_clean(self):
        for d in (CORE.parent / "targets").iterdir():
            if (d / "target.yaml").exists():
                self.assertEqual(presets.lint_presets(lint.Target(d)), [], d.name)


if __name__ == "__main__":
    unittest.main()
