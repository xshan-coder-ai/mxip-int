#!/usr/bin/env python3
"""Runs the whole demo against the running stack (./start.sh) and fails if anything is not as the handbook says.

1. every situation on the presenter's screen, with the steps the audience must see
2. the tiers are really separate: who can reach whom, tried from inside the containers
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

STAGE = "http://localhost:8700"
START = ["app-press", "app-pass", "mid-gate", "mid-check", "mid-ledger", "app-receipt", "mid-queue", "mid-send", "bank-in", "bank-post"]
END = ["mid-notify", "app-result"]
STEPS = {   # which steps, by name; START's order is checked where one step causes the next
    "normal": START + ["mid-outcome"] + END,
    "refused": START + ["mid-outcome"] + END,
    "double": START + ["app-again", "mid-outcome"] + END,
    "offline": START[:8] + ["mid-retry", "mid-send-again", "bank-in", "bank-post", "mid-outcome"] + END,
    "late": START + ["mid-unknown", "bank-ask", "mid-resolved"] + END,
    "stranger": ["app-press", "app-gate"],
}
CAUSES = [("app-press", "app-pass"), ("app-pass", "mid-gate"), ("mid-gate", "mid-check"), ("mid-check", "mid-ledger"),
          ("mid-ledger", "app-receipt"), ("mid-ledger", "mid-queue"), ("mid-queue", "mid-send"), ("mid-send", "bank-in"),
          ("bank-in", "bank-post"), ("bank-post", "mid-outcome"), ("mid-outcome", "mid-notify"), ("mid-notify", "app-result"),
          ("mid-send", "mid-retry"), ("mid-retry", "mid-send-again"), ("mid-send-again", "bank-in"),
          ("mid-unknown", "bank-ask"), ("bank-ask", "mid-resolved"), ("mid-resolved", "mid-notify")]
bad = []


def http(method, url):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method=method, data=b"" if method == "POST" else None), timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def check(ok, text):
    print(("  ok   " if ok else "  FAIL ") + text, flush=True)
    if not ok:
        bad.append(text)


def name(step):
    """bank-7-in -> bank-in; a status question to the bank -> bank-ask."""
    if step["id"].startswith("bank-"):
        tail = step["id"].split("-")[2:]
        return "bank-" + (tail[0] if tail else "ask")
    return step["id"]


def play(sid):
    print(f"\n{sid}", flush=True)
    status, r = http("POST", f"{STAGE}/api/run/{sid}")
    if status != 202:
        return check(False, f"{sid}: did not start: {r}")
    end, j = time.time() + 150, {}
    while time.time() < end and not j.get("done"):
        time.sleep(1)
        j = http("GET", f"{STAGE}/api/journey/{r['ref']}")[1]
    for i, s in enumerate(j.get("steps", []), 1):
        print(f"    {i:>2}  {s['tier']:<7} {s['actor']:<22} {s['title']}")
    if os.environ.get("DUMP"):
        print("JOURNEY " + json.dumps(j))       # the full record, for the log
    if not j.get("done"):
        return check(False, f"{sid}: not finished after 150 s (status {j.get('status')})")
    for c in j["verdict"]["checks"]:
        check(c["ok"], c["text"])
    if not j["verdict"]["ok"] and j["steps"]:
        print("    last record: " + json.dumps(j["steps"][-1]["proof"])[:600])
    names = [name(s) for s in j["steps"]]
    check(sorted(names) == sorted(STEPS[sid]), f"{sid}: exactly the expected steps" + (
        "" if sorted(names) == sorted(STEPS[sid]) else f"; missing {set(STEPS[sid]) - set(names)}, extra {set(names) - set(STEPS[sid])}, got {names}"))
    wrong = [(a, b) for a, b in CAUSES if a in names and b in names and names.index(a) > names.index(b)]
    check(not wrong, f"{sid}: cause before effect" + (f"; wrong order: {wrong}" if wrong else ""))
    check(all(s["proof"] and all(p["body"].strip() for p in s["proof"]) for s in j["steps"]), f"{sid}: every step has its proof")


def inside(container, code):
    r = subprocess.run(["docker", "exec", container, "python3", "-c", code], capture_output=True, text=True, timeout=60)
    return r.stdout.strip() or r.stderr.strip()[-200:]


def reach(container, host, port):
    return inside(container, f"import socket\ntry:\n socket.create_connection(('{host}',{port}),3); print('reached')\nexcept OSError: print('no')")


def separation():
    print("\nwho can reach whom", flush=True)
    app, bank, stage = "mxdemo-client-client-app-1", "mxdemo-bank-bank-1", "mxdemo-stage-stage-1"
    check(reach(app, "apim", 8243) == "reached", "the client app reaches the front gate")
    # control: the same probe does reach these from a container that is allowed to, so "no" below means "blocked"
    for host, port in (("bank", 8080), ("ledger", 8080), ("postgres", 5432), ("rabbitmq", 5672)):
        check(reach(stage, host, port) == "reached", f"(control) {host}:{port} is up")
        check(reach(app, host, port) == "no", f"the client app cannot reach {host}")
    check(reach(bank, "client-app", 8080) == "no", "the bank cannot reach the client app")
    check(reach(bank, "ledger", 8080) == "no", "the bank cannot reach the ledger")
    code = ("import urllib.request,urllib.error\ntry: print(urllib.request.urlopen('http://mi:8290/payments/v1/01ARZ3NDEKTSV4RRFFQ69G5FAV',"
            "timeout=5).status)\nexcept urllib.error.HTTPError as e: print(e.code)")
    check(inside(app, code) == "401", "walking around the gate straight to the integrator gets 401")


if __name__ == "__main__":
    http("POST", STAGE + "/api/reset")
    for sid in sys.argv[1:] or STEPS:
        play(sid)
    if len(sys.argv) == 1:
        separation()
    print(f"\n{len(bad)} problem(s)" if bad else "\nEverything behaved as the handbook says.")
    sys.exit(bool(bad))
