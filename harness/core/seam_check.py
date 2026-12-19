#!/usr/bin/env python3
"""Seam check: the system under test (SUT) never depends on the harness, so the harness can be removed or moved out.

Fails when a tracked SUT file outside the harness directory names the harness directory (a path such as
'harness/...' or a call into it), except the files the target declares as harness-owned (its CI workflow). Markdown
mentions are reported as notes only: a pointer in a README breaks nothing when the harness is removed.

Removing the harness is then: delete its directory and its owned files; nothing left in the SUT refers to them.
Usage: harness/core/seam_check.py [--target NAME] [--sut DIR]
"""
import argparse
import pathlib
import re
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import lint  # noqa: E402

TEXT_EXT = lint.TEXT_EXT | {".yml", ".cfg", ".ini", ".xml", ".properties", ".java", ".gradle", ""}


def tracked_files(root: pathlib.Path):
    try:
        out = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True, check=True).stdout.split()
        return [root / f for f in out]
    except Exception:
        return [p for p in root.rglob("*") if p.is_file() and ".git" not in p.parts]


def check(target: lint.Target):
    sut = target.sut
    try:
        hdir = target.harness.relative_to(sut).as_posix()
    except ValueError:
        return [], [], "harness lives outside the SUT: nothing in the SUT can reference it"
    owned = set(target.cfg.get("owned_files", []))
    pattern = re.compile(rf"(?<![A-Za-z0-9_.-]){re.escape(hdir)}(/|\b)")
    errors, notes = [], []
    for p in tracked_files(sut):
        rel = p.relative_to(sut).as_posix()
        if rel == hdir or rel.startswith(hdir + "/") or rel in owned or not p.is_file():
            continue
        if p.suffix not in TEXT_EXT:
            continue
        for n, line in enumerate(p.read_text(errors="replace").splitlines(), 1):
            if pattern.search(line):
                (notes if p.suffix == ".md" else errors).append(f"{rel}:{n}: {line.strip()[:160]}")
    return errors, notes, None


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--target")
    ap.add_argument("--sut")
    a = ap.parse_args(argv)
    target = lint.find_target(a.target, a.sut)
    errors, notes, skipped = check(target)
    if skipped:
        print("seam:", skipped)
        return 0
    for n in notes:
        print("NOTE (docs only, harmless on removal)", n)
    for e in errors:
        print("ERROR SUT references the harness:", e)
    owned = target.cfg.get("owned_files", [])
    print(f"seam: SUT {target.sut} does not depend on the harness" if not errors else f"seam: FAIL ({len(errors)} references)")
    print(f"  to remove the harness: delete {target.harness.relative_to(target.sut).as_posix()}/"
          + (" and " + ", ".join(owned) if owned else ""))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
