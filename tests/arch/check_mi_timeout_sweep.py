#!/usr/bin/env python3
"""Every MI configuration in the repository sets the timeout sweep to 1 s (P-019).

An endpoint timeout is only checked when Synapse's TimeoutHandler wakes. Left at its 15 s default, a 10 s timeout means
10 to 25 s. The running stacks prove the effect (fault case E); this also covers the production file, which no lab runs.
"""
import pathlib
import sys
import tomllib

ROOT = pathlib.Path(__file__).resolve().parents[2]
SKIP = {".git", "node_modules", "target"}
files = [p for p in ROOT.rglob("*deployment*.toml") if not SKIP & set(p.parts) and "mi" in p.relative_to(ROOT).as_posix()]
bad = []
for p in sorted(files):
    value = tomllib.loads(p.read_text()).get("synapse_properties", {}).get("synapse.timeout_handler_interval")
    print(f"{p.relative_to(ROOT)}: {value}")
    if value != "1000":
        bad.append(p)
if len(files) < 4 or bad:
    sys.exit(f"FAIL: {len(bad)} of {len(files)} MI configurations without the 1 s sweep (at least 4 files expected)")
