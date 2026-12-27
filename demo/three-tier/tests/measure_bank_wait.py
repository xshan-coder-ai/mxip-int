#!/usr/bin/env python3
"""Measures how long MI really waits for a silent bank, on the running demo (./start.sh), and fails if it is not what
NgbCoreBankEP says.

MI does not time each call by itself. A sweeper (Synapse's TimeoutHandler) wakes at a fixed interval and expires the calls
that are overdue, so the real wait is the endpoint's timeout plus up to one interval. One payment could pass by luck of
timing. Five payments, 2.3 s apart, cannot: they fall 9.2 s apart on the sweeper's clock.
"""
import json
import pathlib
import re
import subprocess
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime

APP, MID, BANK = "http://localhost:8701", "http://localhost:8702", "http://localhost:8703"
ENDPOINT = pathlib.Path(__file__).resolve().parents[3] / "integration/mi/src/main/wso2mi/artifacts/endpoints/NgbCoreBankEP.xml"
PAYMENTS, APART, SWEEP, MARGIN = 5, 2.3, 1.0, 1.5     # MARGIN: calling the bank, writing the outcome, a busy test machine


def http(method, url, body=None):
    data = json.dumps(body).encode() if body is not None else (b"" if method == "POST" else None)
    with urllib.request.urlopen(urllib.request.Request(url, method=method, data=data), timeout=20) as r:
        return json.loads(r.read())


def wait_for(what, fn, seconds):
    end = time.time() + seconds
    while time.time() < end:
        if (value := fn()) is not None:
            return value
        time.sleep(0.1)
    sys.exit(f"gave up after {seconds} s: {what}")


def waited(ref):
    """Seconds from the ledger's ATTEMPT_STARTED to its OUTCOME_AMBIGUOUS; "answered" if MI took the late answer after all."""
    at = {s["id"]: s["at"] for s in http("GET", f"{MID}/api/journey/{ref}")["steps"]}
    if "mid-unknown" in at:
        return (at["mid-unknown"] - at["mid-send"]) / 1000
    return "answered" if "mid-outcome" in at else None


def main():
    limit = int(ET.parse(ENDPOINT).getroot().find(".//{*}timeout/{*}duration").text) / 1000
    most = limit + SWEEP + MARGIN
    refs = []
    for i in range(PAYMENTS):
        started = time.time()
        http("POST", BANK + "/api/slow-next")
        refs.append(http("POST", APP + "/api/pay", {"account": "NGB0012345678", "amount": str(1001 + i)})["ref"])
        wait_for("the bank to get the payment", lambda: None if http("GET", BANK + "/api/state")["slow_next"] else True, 15)
        time.sleep(max(0, APART - (time.time() - started)))
    waits = [wait_for(f"the outcome of {r}", lambda r=r: waited(r), 60) for r in refs]
    print(f"NgbCoreBankEP's timeout: {limit:g} s. Allowed: {limit:g} to {most:g} s. Measured waits: {waits}")

    log = subprocess.run(["docker", "logs", "--since", "3m", "mxdemo-middle-mi-1"], capture_output=True, text=True)
    lines = [x for x in (log.stdout + log.stderr).splitlines() if "Expiring message ID" in x]
    print("When the sweeper expired them (MI's log):")
    times = [datetime.strptime(m[1], "%Y-%m-%d %H:%M:%S,%f") for x in lines if (m := re.search(r"\[([\d-]+ [\d:]+,\d+)\]", x))]
    for a, b in zip(times, [None] + times):
        print(f"  {a:%H:%M:%S.%f}"[:-3] + (f"   {(a - b).total_seconds():.3f} s after the one before" if b else ""))
    for r in refs:                                     # leave nothing unsettled for the next check
        wait_for(f"{r} to be settled", lambda r=r: http("GET", f"{MID}/api/journey/{r}").get("delivered") or None, 120)

    bad = [w for w in waits if w == "answered" or not limit <= w <= most]
    print(f"FAIL: {len(bad)} of {PAYMENTS} outside the allowed range" if bad else "ok: MI waits as long as the endpoint says")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
