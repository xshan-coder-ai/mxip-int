#!/usr/bin/env python3
"""Preset engine: stress and load parameters, resolved in order and checked before anything runs.

Generic core. The target declares its parameters (`parameters:` in target.yaml: type, range or options, default,
group, unit), its read-only platform limits (`limits:`) and how resolved values reach its drivers (`env:` templates).
Presets live in targets/<name>/presets/: built-ins under builtin/ (read-only: their hashes are pinned in
builtin/builtin.lock and the lint fails on any change that does not update it), user presets beside them.

Resolution: parameter defaults -> the built-in base -> the user preset's overrides -> --set. Every resolved value
carries its origin (default, base:P2, preset:<name>, set). Unknown keys, wrong types, out-of-range values and any
attempt to set a platform limit fail with a clear error before a run starts.
Usage: harness/core/presets.py [--target NAME] list | show NAME [--set k=v ...] | save NAME --base P2 [--set k=v ...]
                               [--description TEXT] [--force] | lock
"""
import argparse
import datetime as dt
import difflib
import hashlib
import json
import os
import pathlib
import re
import sys

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import lint  # noqa: E402

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._·-]{1,39}$")


class PresetError(ValueError):
    pass


def slug(name):
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s or "preset"


def preset_dir(target):
    return target.dir / "presets"


def parameters(target):
    return target.cfg.get("parameters", {})


def limits(target):
    return target.cfg.get("limits", {})


def load_presets(target):
    """{name: preset dict with _path, _builtin}; built-ins first."""
    out = {}
    d = preset_dir(target)
    for builtin, folder in ((True, d / "builtin"), (False, d)):
        if not folder.is_dir():
            continue
        for p in sorted(folder.glob("*.yaml")):
            data = yaml.safe_load(p.read_text()) or {}
            data["_path"], data["_builtin"] = p, builtin
            out.setdefault(str(data.get("name", p.stem)), data)
    return out


def coerce(key, spec, value, origin):
    """Value converted to the parameter's type and checked against its range or options."""
    t = spec.get("type", "str")
    try:
        if t == "int":
            v = int(str(value).strip())
        elif t == "float":
            v = float(str(value).strip())
        elif t == "bool":
            if isinstance(value, bool):
                v = value
            elif str(value).lower() in ("true", "yes", "1", "on"):
                v = True
            elif str(value).lower() in ("false", "no", "0", "off"):
                v = False
            else:
                raise ValueError
        else:
            v = str(value)
    except (TypeError, ValueError):
        raise PresetError(f"{key}={value!r} ({origin}): expected {t}")
    if "options" in spec and v not in spec["options"]:
        raise PresetError(f"{key}={v!r} ({origin}): not one of {', '.join(map(str, spec['options']))}")
    if t in ("int", "float"):
        if "min" in spec and v < spec["min"]:
            raise PresetError(f"{key}={v} ({origin}): below the minimum {spec['min']} {spec.get('unit', '')}".rstrip())
        if "max" in spec and v > spec["max"]:
            raise PresetError(f"{key}={v} ({origin}): above the maximum {spec['max']} {spec.get('unit', '')}".rstrip())
    return v


def check_key(target, key, origin):
    params, lims = parameters(target), limits(target)
    low = {k.lower(): k for k in lims}
    low.update({str(v["env"]).lower(): k for k, v in lims.items() if v.get("env")})
    if key.lower() in low:
        lim = lims[low[key.lower()]]
        raise PresetError(f"{key} ({origin}) is the platform limit {low[key.lower()]} and is read-only: presets and --set "
                          f"can never change it (value {lim.get('value')} from {lim.get('source', 'the platform')})")
    if key not in params:
        hint = difflib.get_close_matches(key, list(params), n=1)
        raise PresetError(f"unknown parameter {key!r} ({origin})" + (f"; did you mean {hint[0]!r}?" if hint else ""))


def parse_sets(items):
    out = {}
    for item in items or []:
        if "=" not in item:
            raise PresetError(f"--set {item!r}: expected key=value")
        k, v = item.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def resolve(target, preset=None, sets=None):
    """Resolved parameters: {"name", "base", "values", "origins", "env", "config_hash", "builtin"}."""
    params = parameters(target)
    presets = load_presets(target)
    values, origins = {}, {}
    for k, spec in params.items():
        values[k], origins[k] = coerce(k, spec, spec.get("default"), "default"), "default"
    chain, base, user = [], None, None
    if preset:
        if preset not in presets:
            by_slug = {slug(n): n for n in presets}
            if slug(preset) in by_slug:
                preset = by_slug[slug(preset)]
            else:
                raise PresetError(f"no preset {preset!r} (have: {', '.join(presets) or 'none'})")
        p = presets[preset]
        if p["_builtin"]:
            base = preset
            chain = [(f"base:{preset}", p.get("values", {}))]
        else:
            user = preset
            base = p.get("base")
            if base not in presets or not presets[base]["_builtin"]:
                raise PresetError(f"preset {preset!r}: base {base!r} is not a built-in preset")
            chain = [(f"base:{base}", presets[base].get("values", {})), (f"preset:{preset}", p.get("overrides", {}))]
    chain.append(("set", sets or {}))
    for origin, layer in chain:
        for k, v in (layer or {}).items():
            check_key(target, k, origin)
            values[k], origins[k] = coerce(k, params[k], v, origin), origin
    return {"name": user or base, "base": base, "builtin": bool(base and not user), "values": values,
            "origins": origins, "env": env_for(target, values),
            "config_hash": presets[user].get("config_hash") if user else None}


def env_for(target, values):
    """Environment for the drivers: the target's env templates, plus HARNESS_PARAM_<KEY> for every parameter."""
    env = {f"HARNESS_PARAM_{k.upper()}": str(v) for k, v in values.items()}
    lim_names = {k.upper() for k in limits(target)} | {str(v.get("env", "")).upper() for v in limits(target).values()}
    for name, spec in (target.cfg.get("env") or {}).items():
        if name.upper() in lim_names:
            raise PresetError(f"env {name} would set a platform limit; remove it from target.yaml env")
        omit = []
        if isinstance(spec, dict) and "choose" in spec:
            tmpl = spec["templates"].get(str(values.get(spec["choose"])))
            if tmpl is None:
                continue
        elif isinstance(spec, dict) and "value" in spec:
            # {value: TEMPLATE, omit_if: [..]}: leave the variable unset for these rendered values, so the driver
            # keeps its own default (e.g. a rate of 0 that the driver would treat as a real rate, not as "none")
            tmpl, omit = spec["value"], [str(x) for x in spec.get("omit_if", [])]
        else:
            tmpl = spec
        try:
            rendered = str(tmpl).format_map(values)
        except KeyError as e:
            raise PresetError(f"env {name}: unknown parameter {e} in its template")
        if rendered in omit:
            continue
        env[name] = rendered
    return env


def save(target, name, base, sets=None, description="", saved_by=None, force=False, config_hash=None):
    """Write a user preset (only the keys that differ from its base). Returns its path."""
    if not NAME_RE.match(name or ""):
        raise PresetError("preset name: 2 to 40 characters, letters, digits, spaces, dots, dashes")
    presets = load_presets(target)
    if name in presets and presets[name]["_builtin"]:
        raise PresetError(f"{name!r} is a built-in preset and cannot be overwritten")
    if base not in presets or not presets[base]["_builtin"]:
        raise PresetError(f"base {base!r} is not a built-in preset")
    path = preset_dir(target) / f"{slug(name)}.yaml"
    if (path.exists() or name in presets) and not force:
        raise PresetError(f"preset {name!r} exists; pass force to overwrite")
    r = resolve(target, base, sets)
    base_vals = resolve(target, base)["values"]
    overrides = {k: v for k, v in r["values"].items() if v != base_vals[k]}
    doc = {"name": name, "base": base, "description": description or f"Based on {base}",
           "saved_by": saved_by or os.environ.get("USER", "unknown"),
           "saved_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "config_hash": config_hash, "overrides": overrides}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True))
    return path


def builtin_hashes(target):
    d = preset_dir(target) / "builtin"
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(d.glob("*.yaml"))} if d.is_dir() else {}


def write_lock(target):
    p = preset_dir(target) / "builtin" / "builtin.lock"
    p.write_text("# sha256 of each built-in preset. Changing a built-in needs this file updated on purpose\n"
                 "# (harness/core/presets.py lock) and the reviewed approval the harness workflow checks.\n"
                 + json.dumps(builtin_hashes(target), indent=2) + "\n")
    return p


def lint_presets(target):
    """Errors in the target's presets: built-ins changed without the lock, invalid values, bad bases or names."""
    errs = []
    params = parameters(target)
    if not params:
        return errs
    known = load_presets(target)
    errs += [f"target.yaml preset_runners: {n!r} is not a built-in preset" for n in (target.cfg.get("preset_runners") or {})
             if n not in known or not known[n]["_builtin"]]
    for k, spec in params.items():
        try:
            coerce(k, spec, spec.get("default"), "default")
        except PresetError as e:
            errs.append(f"target.yaml parameters: {e}")
        if k in limits(target):
            errs.append(f"target.yaml: {k} is both a parameter and a platform limit")
    try:
        env_for(target, {k: s.get("default") for k, s in params.items()})
    except PresetError as e:
        errs.append(f"target.yaml env: {e}")
    lock = preset_dir(target) / "builtin" / "builtin.lock"
    pinned = {}
    if lock.exists():
        text = "\n".join(x for x in lock.read_text().splitlines() if not x.startswith("#"))
        pinned = json.loads(text or "{}")
    actual = builtin_hashes(target)
    for f in sorted(set(pinned) | set(actual)):
        if pinned.get(f) != actual.get(f):
            errs.append(f"presets/builtin/{f}: built-in preset changed, added or removed without updating builtin.lock "
                        "(built-ins are read-only; changing one needs `presets.py lock` and approval)")
    presets = load_presets(target)
    for name, p in presets.items():
        where = f"presets/{'builtin/' if p['_builtin'] else ''}{p['_path'].name}"
        if p["_builtin"]:
            if not p.get("builtin"):
                errs.append(f"{where}: built-in presets carry builtin: true")
            if p["_path"].stem != name:
                errs.append(f"{where}: file name must be {name}.yaml")
        else:
            if p["_path"].stem != slug(name):
                errs.append(f"{where}: file name must be {slug(name)}.yaml")
            if p.get("builtin"):
                errs.append(f"{where}: only files under builtin/ are built-in")
        try:
            resolve(target, name)
        except PresetError as e:
            errs.append(f"{where}: {e}")
    return errs


def table(r):
    width = max((len(k) for k in r["values"]), default=4)
    lines = [f"preset {r['name'] or '(defaults)'}" + (f" (base {r['base']})" if r["base"] and r["base"] != r["name"] else "")]
    for k, v in r["values"].items():
        lines.append(f"  {k:<{width}}  {str(v):<28} {r['origins'][k]}")
    lines.append("  env: " + " ".join(f"{k}={v}" for k, v in r["env"].items() if not k.startswith("HARNESS_PARAM_")))
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="presets.py")
    ap.add_argument("--target")
    ap.add_argument("--sut")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    s = sub.add_parser("show")
    s.add_argument("name", nargs="?")
    s.add_argument("--set", action="append", dest="sets")
    s = sub.add_parser("save")
    s.add_argument("name")
    s.add_argument("--base", required=True)
    s.add_argument("--set", action="append", dest="sets")
    s.add_argument("--description", default="")
    s.add_argument("--force", action="store_true")
    sub.add_parser("lock")
    a = ap.parse_args(argv)
    target = lint.find_target(a.target, a.sut)
    try:
        if a.cmd == "list":
            for name, p in load_presets(target).items():
                kind = "built-in" if p["_builtin"] else f"user, base {p.get('base')}"
                print(f"{name:<24} {kind:<18} {p.get('title') or p.get('description', '')}")
        elif a.cmd == "show":
            print(table(resolve(target, a.name, parse_sets(a.sets))))
        elif a.cmd == "save":
            sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
            import runner
            chash, _ = runner.config_hash(target.sut, target.config_files)
            print("saved", save(target, a.name, a.base, parse_sets(a.sets), a.description, force=a.force, config_hash=chash))
        elif a.cmd == "lock":
            print("wrote", write_lock(target))
    except PresetError as e:
        print("ERROR", e)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
