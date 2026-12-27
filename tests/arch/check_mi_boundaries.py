#!/usr/bin/env python3
"""Architecture conformance for MI artifacts (T30-01, T30-06 guard).

Fails the build when an MI artifact:
  * touches a database (dblookup, dbreport, JDBC message stores, data services) - D-CH28-1
  * contains a script mediator (logic belongs in MXTL or a tested Java extension), or a class mediator other than
    the allow-listed, unit-tested extensions in integration/mi-extensions
  * logs a payload ($body, full message) - D-CH29-3
  * hardcodes a secret-looking value
Usage: check_mi_boundaries.py <artifacts-dir>
"""
import pathlib
import re
import sys
import xml.etree.ElementTree as ET

NS = "{http://ws.apache.org/ns/synapse}"
FORBIDDEN_ELEMENTS = {"dblookup", "dbreport", "script", "class"}
# Class mediators allowed only from integration/mi-extensions, each with its own unit tests (M16: WS-Security signing).
ALLOWED_CLASS_MEDIATORS = {"io.meridian.mi.wssec.WsSecuritySignMediator",
                           "io.meridian.mi.bank.BankTokenMediator"}           # P-020: the platform's token at the bank
FORBIDDEN_TEXT = [
    (re.compile(r"jdbc:", re.I), "JDBC URL in an MI artifact"),
    (re.compile(r'level="full"'), "full-message log"),
    (re.compile(r"\$body"), "payload in an expression that may be logged"),
    (re.compile(r'(password|secret|token)"\s*>\s*[^<${\s][^<]*<', re.I), "literal secret value"),
]


def check(path: pathlib.Path) -> list[str]:
    problems = []
    text = path.read_text(encoding="utf-8")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        return [f"{path}: not well-formed XML: {e}"]
    for el in root.iter():
        tag = el.tag.replace(NS, "")
        if tag in FORBIDDEN_ELEMENTS and not (tag == "class" and el.get("name") in ALLOWED_CLASS_MEDIATORS):
            problems.append(f"{path}: forbidden mediator <{tag}>")
        if tag == "messageStore" and "jdbc" in (el.get("class") or "").lower():
            problems.append(f"{path}: JDBC message store")
        if tag == "api" and el.get("version-type") == "context" and "{version}" not in (el.get("context") or ""):
            problems.append(f"{path}: version-type=context needs {{version}} in the context")
        if tag == "filter":
            kids = [c.tag.replace(NS, "") for c in el]
            if "else" in kids and (not kids or kids[0] != "then"):
                # Synapse only parses <else> as a branch after <then>; otherwise deployment fails
                # with "Unknown mediator ... else" and the whole CApp is rolled back.
                problems.append(f"{path}: <filter> with <else> must start with <then>")
        if tag == "log":
            for prop in el.iter(f"{NS}property"):
                if "$body" in (prop.get("expression") or "") or "json-eval($)" in (prop.get("expression") or ""):
                    problems.append(f"{path}: payload logged in <log>")
    for rx, why in FORBIDDEN_TEXT:
        if rx.search(text):
            problems.append(f"{path}: {why}")
    return problems


def check_registry_refs(base: pathlib.Path, files) -> list[str]:
    """Every gov:/conf: key used by an artifact must be listed in resources/registry/artifact.xml,
    otherwise the CAR plugin leaves it out and the mediator fails at runtime."""
    reg = base.parent / "resources" / "registry" / "artifact.xml"
    listed = set()
    if reg.exists():
        for item in ET.parse(reg).getroot().iter("item"):
            path, name = item.findtext("path", ""), item.findtext("file", "")
            for prefix, short in (("/_system/governance", "gov:"), ("/_system/config", "conf:")):
                if path.startswith(prefix):
                    listed.add(f"{short}{path[len(prefix):]}/{name}")
    problems = []
    for f in files:
        for key in re.findall(r'key="((?:gov|conf):[^"]+)"', f.read_text(encoding="utf-8")):
            if key not in listed:
                problems.append(f"{f}: registry key {key} is not listed in {reg}")
    return problems


def main() -> int:
    base = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "integration/mi/src/main/wso2mi/artifacts")
    files = sorted(base.rglob("*.xml"))
    if not files:
        print(f"no artifacts under {base}", file=sys.stderr)
        return 2
    problems = [p for f in files for p in check(f)]
    problems += check_registry_refs(base, files)
    for p in problems:
        print("FAIL", p)
    print(f"{len(files)} artifacts checked, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
