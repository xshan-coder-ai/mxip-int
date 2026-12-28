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

SCREEN, MID, BANK = "http://localhost:8700", "http://localhost:8702", "http://localhost:8703"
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


def waited(txn):
    """Seconds from the ledger's ATTEMPT_STARTED to its OUTCOME_AMBIGUOUS; "answered" if MI took the late answer after all."""
    at = {e["entry"]: e["at"] for e in http("GET", f"{MID}/api/payment/{txn}")["events"] if e["k"] == "journal"}
    if "OUTCOME_AMBIGUOUS" in at:
        return (at["OUTCOME_AMBIGUOUS"] - at["ATTEMPT_STARTED"]) / 1000
    return "answered" if "OUTCOME_COMPLETED" in at else None


def pay(token, amount):
    n = http("POST", SCREEN + "/api/do/orbit/api/next", {})
    body = json.dumps({"op_payment_ref": n["ref"], "amount": amount, "currency": "IQD", "creditor": {"ngb_account": "NGB0012345678"}, "purpose": "TRANSFER"})
    run = http("POST", SCREEN + "/api/do/orbit/api/run", {"send": {"method": "POST", "path": "/payments/v1/", "auth": "bearer", "token": token, "body": body,
               "headers": [{"k": "Content-Type", "v": "application/json"}, {"k": "Idempotency-Key", "v": n["key"]}]}})["run"]
    return wait_for("the tracking number", lambda: http("GET", f"{SCREEN}/api/story/{run}")["txn"], 20)


def main():
    limit = int(ET.parse(ENDPOINT).getroot().find(".//{*}timeout/{*}duration").text) / 1000
    most = limit + SWEEP + MARGIN
    http("POST", SCREEN + "/api/case/ok", {})                                  # everything back to normal, and a fresh token
    token = next(t["value"] for t in http("GET", SCREEN + "/api/state")["orbit"]["tokens"] if t["name"] == "Current token")
    refs = []
    for i in range(PAYMENTS):
        started = time.time()
        http("POST", BANK + "/api/mode", {"mode": "late"})
        refs.append(pay(token, str(1001 + i)))
        wait_for("the bank to get the payment", lambda: True if http("GET", BANK + "/api/state")["mode"] == "ok" else None, 15)
        time.sleep(max(0, APART - (time.time() - started)))
    waits = [wait_for(f"the outcome of {r}", lambda r=r: waited(r), 60) for r in refs]
    print(f"NgbCoreBankEP's timeout: {limit:g} s. Allowed: {limit:g} to {most:g} s. Measured waits: {waits}")

    log = subprocess.run(["docker", "logs", "--since", "3m", "mxip-mi-1"], capture_output=True, text=True)
    lines = [x for x in (log.stdout + log.stderr).splitlines() if "Expiring message ID" in x]
    print("When the sweeper expired them (MI's log):")
    times = [datetime.strptime(m[1], "%Y-%m-%d %H:%M:%S,%f") for x in lines if (m := re.search(r"\[([\d-]+ [\d:]+,\d+)\]", x))]
    for a, b in zip(times, [None] + times):
        print(f"  {a:%H:%M:%S.%f}"[:-3] + (f"   {(a - b).total_seconds():.3f} s after the one before" if b else ""))
    for r in refs:                                     # leave nothing unsettled for the next check
        wait_for(f"{r} to be settled", lambda r=r: http("GET", f"{MID}/api/payment/{r}")["ngb_ref"], 120)

    bad = [w for w in waits if w == "answered" or not limit <= w <= most]
    print(f"FAIL: {len(bad)} of {PAYMENTS} outside the allowed range" if bad else "ok: MI waits as long as the endpoint says")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
