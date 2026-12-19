#!/usr/bin/env python3
"""Harness catalogue lint (M1): schemas, IDs, drivers, oracle checks, change classes, coverage gate and lab-only hosts.

Checks, each an error unless stated:
  schema     every scenario and map file validates against harness/schema (a small built-in validator, no deps)
  ids        unique scenario IDs; file name = <id>.yaml under scenarios/<suite>/; aliases unique and never an ID
  drivers    implemented scenarios name an existing group and case and carry no gap; planned ones carry a gap and no
             driver; the group's stack exists and its env matches the scenario; the group's script exists
  oracle     every then.oracle entry is a check the oracle implements (read from tests/oracle/check_invariants.py)
  classes    every scenario class is defined in classes.yaml
  coverage   every refs.handbook item is registered in coverage.yaml; every item has an implemented scenario or a
             `gap:` with its reason (the coverage gate); listed scenarios exist
  hosts      any URL in harness/ points at a lab host (localhost, compose service, kind service), never a partner
Usage: harness/lint/lint.py [--root .] [--markdown reports/coverage-matrix.md] [--quiet]
"""
import argparse
import json
import pathlib
import re
import sys

import yaml

LAB_HOSTS = {"localhost", "127.0.0.1", "[::1]", "0.0.0.0", "postgres", "postgres-dc2", "mxtl", "mxtl-dc2", "mi", "apim",
             "ngb-mock", "cpr-mock", "orbitpay-mock", "toxiproxy", "rabbitmq", "sftp", "otel-collector", "jaeger",
             "prometheus", "grafana", "webhook-signer", "json-schema.org"}
LAB_SUFFIXES = (".localhost", ".test", ".svc", ".svc.cluster.local", ".kind")
URL_RE = re.compile(r"\bhttps?://([A-Za-z0-9.\-\[\]:]+?)(?::\d+)?(?=[/\s\"'`)>,]|$)")
TEXT_EXT = {".yaml", ".yml", ".json", ".sh", ".py", ".js", ".ts", ".html", ".css", ".md", ".txt", ".toml"}


# ---------------------------------------------------------------- minimal JSON Schema subset
def validate(inst, schema, root, path="$"):
    errs = []
    if "$ref" in schema:
        node = root
        for part in schema["$ref"].lstrip("#/").split("/"):
            node = node[part]
        return validate(inst, node, root, path)
    t = schema.get("type")
    types = {"object": dict, "array": list, "string": str, "boolean": bool, "integer": int, "number": (int, float)}
    if t:
        ok = isinstance(inst, types[t]) and not (t in ("integer", "number") and isinstance(inst, bool))
        if not ok:
            return [f"{path}: expected {t}, got {type(inst).__name__}"]
    if "enum" in schema and inst not in schema["enum"]:
        errs.append(f"{path}: {inst!r} not one of {schema['enum']}")
    if isinstance(inst, str):
        if "pattern" in schema and not re.search(schema["pattern"], inst):
            errs.append(f"{path}: {inst!r} does not match {schema['pattern']}")
        if len(inst) < schema.get("minLength", 0):
            errs.append(f"{path}: shorter than {schema['minLength']}")
    if isinstance(inst, (int, float)) and not isinstance(inst, bool):
        if "minimum" in schema and inst < schema["minimum"]:
            errs.append(f"{path}: below {schema['minimum']}")
        if "maximum" in schema and inst > schema["maximum"]:
            errs.append(f"{path}: above {schema['maximum']}")
    if isinstance(inst, list):
        if len(inst) < schema.get("minItems", 0):
            errs.append(f"{path}: fewer than {schema['minItems']} items")
        if "items" in schema:
            for i, v in enumerate(inst):
                errs += validate(v, schema["items"], root, f"{path}[{i}]")
    if isinstance(inst, dict):
        for r in schema.get("required", []):
            if r not in inst:
                errs.append(f"{path}: missing {r}")
        props = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        for k, v in inst.items():
            if k in props:
                errs += validate(v, props[k], root, f"{path}.{k}")
            elif extra is False:
                errs.append(f"{path}: unknown key {k}")
            elif isinstance(extra, dict):
                errs += validate(v, extra, root, f"{path}.{k}")
    return errs


# ---------------------------------------------------------------- loading
def oracle_checks(root: pathlib.Path):
    """Check IDs the oracle implements, from its docstring (O1, O20-O22, ...)."""
    src = (root / "tests/oracle/check_invariants.py").read_text()
    doc = src.split('"""')[1]
    ids = set()
    for a, b in re.findall(r"\bO(\d+)(?:-O(\d+))?\b", doc):
        ids.update(f"O{n}" for n in range(int(a), int(b or a) + 1))
    return ids


def load(root: pathlib.Path):
    h = root / "harness"
    scen = {}
    for p in sorted((h / "scenarios").glob("*/*.yaml")):
        scen[p] = yaml.safe_load(p.read_text())
    return {
        "scenarios": scen,
        "groups": yaml.safe_load((h / "groups.yaml").read_text()),
        "classes": yaml.safe_load((h / "classes.yaml").read_text()),
        "coverage": yaml.safe_load((h / "coverage.yaml").read_text()),
        "schema": json.loads((h / "schema/scenario.schema.json").read_text()),
        "maps": json.loads((h / "schema/maps.schema.json").read_text()),
    }


# ---------------------------------------------------------------- checks
def lint(root: pathlib.Path):
    c = load(root)
    errs, rel = [], lambda p: p.relative_to(root).as_posix()
    for name in ("groups", "classes", "coverage"):
        errs += [f"harness/{name}.yaml {e}" for e in validate(c[name], {"$ref": f"#/$defs/{name}"}, c["maps"])]
    stacks = c["groups"].get("stacks", {})
    groups = c["groups"].get("groups", {})
    for g, d in groups.items():
        if d.get("stack") not in stacks:
            errs.append(f"groups.yaml {g}: unknown stack {d.get('stack')}")
        cmd = d.get("command", "").split()
        script = next((x for x in cmd if x.endswith((".sh", ".py"))), None)
        if script and not (root / script).exists():
            errs.append(f"groups.yaml {g}: {script} does not exist")
    known_checks = oracle_checks(root)
    classes = set(c["classes"].get("classes", {}))
    items = c["coverage"].get("items", {})
    ids, aliases = {}, {}
    implemented_by_item = {k: [] for k in items}
    planned_by_item = {k: [] for k in items}
    for p, s in c["scenarios"].items():
        where = rel(p)
        e = validate(s, c["schema"], c["schema"])
        errs += [f"{where} {x}" for x in e]
        if e or not isinstance(s, dict):
            continue
        sid = s["id"]
        if sid in ids:
            errs.append(f"{where}: duplicate id {sid} (also {ids[sid]})")
        ids[sid] = where
        if p.name != f"{sid}.yaml" or p.parent.name != s["suite"]:
            errs.append(f"{where}: must be scenarios/{s['suite']}/{sid}.yaml")
        for a in s.get("aliases", []):
            if a in aliases:
                errs.append(f"{where}: alias {a!r} also used by {aliases[a]}")
            aliases[a] = sid
        if s["implemented"]:
            d = s.get("driver")
            if not d:
                errs.append(f"{where}: implemented without a driver")
            elif d["group"] not in groups:
                errs.append(f"{where}: unknown driver group {d['group']}")
            else:
                env = stacks.get(groups[d["group"]]["stack"], {}).get("env")
                if env and env != s["env"]:
                    errs.append(f"{where}: env {s['env']} but group {d['group']} runs on {env}")
                missing = missing_case(root, groups[d["group"]]["command"], d["case"], groups[d["group"]].get("source"))
                if missing:
                    errs.append(f"{where}: case {missing!r} not found in driver group {d['group']}")
            if "gap" in s:
                errs.append(f"{where}: implemented scenarios carry no gap")
        else:
            if "driver" in s:
                errs.append(f"{where}: planned scenario has a driver; set implemented: true")
            if not s.get("gap"):
                errs.append(f"{where}: planned scenario needs a gap reason")
        for o in s["then"]["oracle"]:
            if o not in known_checks:
                errs.append(f"{where}: oracle check {o} is not implemented by tests/oracle/check_invariants.py")
        for k in s["classes"]:
            if k not in classes:
                errs.append(f"{where}: unknown class {k}")
        for ref in s.get("refs", {}).get("handbook", []):
            if ref not in items:
                errs.append(f"{where}: handbook ref {ref!r} not registered in coverage.yaml")
            else:
                (implemented_by_item if s["implemented"] else planned_by_item)[ref].append(sid)
    for a in aliases:
        if a in ids:
            errs.append(f"alias {a!r} equals a scenario id")
    impl_ids = {s["id"] for s in c["scenarios"].values() if isinstance(s, dict) and s.get("implemented")}
    for k, it in items.items():
        for sid in it.get("scenarios", []):
            if sid not in ids:
                errs.append(f"coverage.yaml {k}: unknown scenario {sid}")
            elif sid in impl_ids:
                implemented_by_item[k].append(sid)
            else:
                planned_by_item[k].append(sid)
        if not implemented_by_item[k] and not it.get("gap"):
            errs.append(f"coverage gate: {k} has no implemented scenario and no gap reason")
        if implemented_by_item[k] and it.get("gap"):
            errs.append(f"coverage.yaml {k}: gap listed but {implemented_by_item[k][0]} implements it; remove the gap")
    errs += lint_hosts(root)
    cov = {"items": items, "implemented": implemented_by_item, "planned": planned_by_item}
    return errs, c, cov


def case_labels(case: str):
    """'D1-D3' -> D1, D2, D3; 'Q1-Q2' -> Q1, Q2; 'NEG-1' and single labels stay as they are."""
    m = re.fullmatch(r"([A-Z]+)(\d+)-\1(\d+)", case)
    if m:
        return [f"{m.group(1)}{n}" for n in range(int(m.group(2)), int(m.group(3)) + 1)]
    return [case]


def missing_case(root: pathlib.Path, command: str, case: str, source: str = None):
    """The first case label that the group's script (or its selftest command line, or its `source` tree) never mentions."""
    parts = command.split()
    script = next((x for x in parts if x.endswith((".sh", ".py"))), None)
    if source:
        base = root / source
        if not base.exists():
            return f"(source {source} missing)"
        text = "\n".join(p.read_text(errors="replace") for p in base.rglob("*") if p.is_file())
    elif "--selftest" in parts:
        text = command
    elif script and (root / script).exists():
        text = (root / script).read_text()
    else:
        return None
    for label in case_labels(case):
        if not re.search(rf"(?<![A-Za-z0-9]){re.escape(label)}(?![A-Za-z0-9])", text):
            return label
    return None


def lint_hosts(root: pathlib.Path):
    errs = []
    for p in sorted((root / "harness").rglob("*")):
        if not p.is_file() or p.suffix not in TEXT_EXT or "fixtures" in p.parts or p.name == "test_lint.py":
            continue
        for n, line in enumerate(p.read_text(errors="replace").splitlines(), 1):
            for host in URL_RE.findall(line):
                h = host.lower().split(":")[0] if not host.startswith("[") else host.lower()
                if h in LAB_HOSTS or h.endswith(LAB_SUFFIXES):
                    continue
                errs.append(f"{p.relative_to(root).as_posix()}:{n}: non-lab host {host} (harness targets lab hosts only)")
    return errs


def coverage_markdown(c, cov):
    items, impl, plan = cov["items"], cov["implemented"], cov["planned"]
    covered = sum(1 for k in items if impl[k])
    lines = [f"# Coverage matrix", "", f"{covered} of {len(items)} handbook items have an implemented scenario; "
             f"{len(items) - covered} are open gaps.", "",
             "| Handbook item | Title | Implemented scenarios | Planned | Gap |", "|---|---|---|---|---|"]
    for k in sorted(items):
        it = items[k]
        lines.append(f"| {k} | {it.get('title', '')} | {', '.join(impl[k]) or '—'} | {', '.join(plan[k]) or '—'} | "
                     f"{it.get('gap', '')} |")
    suites = {}
    for s in c["scenarios"].values():
        if isinstance(s, dict):
            t = suites.setdefault(s.get("suite"), [0, 0])
            t[0 if s.get("implemented") else 1] += 1
    lines += ["", "| Suite | Implemented | Planned |", "|---|---|---|"]
    lines += [f"| {k} | {v[0]} | {v[1]} |" for k, v in sorted(suites.items())]
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(pathlib.Path(__file__).resolve().parents[2]))
    ap.add_argument("--markdown", help="write the coverage matrix here")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)
    root = pathlib.Path(a.root)
    errs, c, cov = lint(root)
    n = len(c["scenarios"])
    impl = sum(1 for s in c["scenarios"].values() if isinstance(s, dict) and s.get("implemented"))
    items = cov["items"]
    covered = sum(1 for k in items if cov["implemented"][k])
    gaps = [k for k in items if not cov["implemented"][k]]
    if a.markdown:
        out = pathlib.Path(a.markdown)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(coverage_markdown(c, cov))
    print(f"catalogue: {n} scenarios ({impl} implemented, {n - impl} planned); coverage {covered}/{len(items)} "
          f"handbook items implemented, {len(gaps)} open gaps")
    if not a.quiet and gaps:
        for k in sorted(gaps):
            print(f"  gap {k}: {items[k].get('gap')}")
    for e in errs:
        print("ERROR", e)
    print("lint:", "PASS" if not errs else f"FAIL ({len(errs)} errors)")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
