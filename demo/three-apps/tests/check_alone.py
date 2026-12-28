#!/usr/bin/env python3
"""On the running demo (./start.sh): every app stops and starts alone, the others carry on, and no payment is lost or paid twice.
It uses each app's own start.sh and stop.sh. Also checks who can reach whom on the network."""
import json
import pathlib
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCREEN = "http://localhost:8700"
failed = []


def http(method, path, body=None, base=SCREEN, seconds=150):
    req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=seconds) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")
    except OSError:
        return 0, {}


def check(ok, what):
    print(f"{'ok    ' if ok else 'FAILED'} {what}", flush=True)
    if not ok:
        failed.append(what)


def app(script, *args):
    r = subprocess.run([ROOT / script, *args], capture_output=True, text=True)
    if r.returncode:
        print(r.stdout[-800:], r.stderr[-1500:])
    check(r.returncode == 0, f"{script} {' '.join(args)}".strip())


def running():
    s = http("GET", "/api/state")[1]
    return {"orbit": bool(s.get("orbit")), "mxip": bool(s.get("mxip")), **{c: bool(b) for c, b in s.get("banks", {}).items()}}


def start(case):
    """Prepares a case and sends it, like the page does."""
    status, c = http("POST", f"/api/case/{case}", {})
    if status != 200:
        return None, c.get("error")
    r = http("POST", "/api/do/orbit/api/run", {"ask": c["ask"], "send": {**{k: c[k] for k in ("method", "path", "auth", "token", "body", "renew", "again")}, "headers": [{"k": h["k"], "v": h["v"]} for h in c["headers"] if h["on"]]}})[1]
    return r["run"], None


def until(run, seconds, good=lambda s: s["done"]):
    end, s = time.time() + seconds, {}
    while time.time() < end:
        s = http("GET", f"/api/story/{run}")[1]
        if s.get("steps") and good(s):
            break
        time.sleep(1)
    return s


def paid(run, seconds=90):
    s = until(run, seconds, lambda s: (s["fin"] or {}).get("t") in ("COMPLETED", "FAILED"))
    return (s.get("fin") or {}).get("t") == "COMPLETED" and s.get("moved") == 1


def reach(container, url):
    """Can this container open that address?"""
    code = f"import urllib.request as u,urllib.error as e\ntry: u.urlopen('{url}',timeout=4)\nexcept e.HTTPError: pass"
    return subprocess.run(["docker", "exec", container, "python3", "-c", code], capture_output=True).returncode == 0


everything = {"orbit": True, "mxip": True, "NGB": True, "EBB": True, "CVB": True}
check(running() == everything, "everything runs")
check(not reach("orbit-pay-app-1", "http://api.northgate.example:8080/"), "Orbit Pay cannot reach a bank")
check(not reach("bank-northgate-bank-1", "http://notices.orbitpay.example:8080/"), "a bank cannot reach Orbit Pay")
check(reach("mxip-console-1", "http://api.eastbridge.example:8080/"), "MXIP can reach a bank")

print("\nOne bank stops: the other banks still pay, and its own payments wait")
app("banks/stop.sh", "eastbridge")
check(running() == {**everything, "EBB": False}, "only Eastbridge is missing on the screen")
run, _ = start("ok")
check(run and paid(run), "Northgate still pays")
check(start("m1")[1] == "Eastbridge Bank is not running. Start it, then try again.", "the screen says plainly which app is missing")
nxt = http("POST", "/api/do/orbit/api/next", {})[1]
tokens = http("GET", "/api/state")[1]["orbit"]["tokens"]
token = next(t["value"] for t in tokens if t["name"] == "Current token")
body = json.dumps({"op_payment_ref": nxt["ref"], "amount": "250000", "currency": "IQD", "creditor": {"ngb_account": "EBB0011223344"}, "purpose": "TRANSFER"})
waiting = http("POST", "/api/do/orbit/api/run", {"send": {"method": "POST", "path": "/payments/v1/", "auth": "bearer", "token": token, "body": body,
               "headers": [{"k": "Content-Type", "v": "application/json"}, {"k": "Idempotency-Key", "v": nxt["key"]}, {"k": "X-Correlation-ID", "v": nxt["ref"]}]}})[1]["run"]
s = until(waiting, 40, lambda s: any(x[3] == "The payment waits" for x in s["steps"]))
check(any(x[3] == "The payment waits" for x in s.get("steps", [])), "a payment to the stopped bank is accepted, and waits")
app("banks/start.sh", "eastbridge")
check(paid(waiting, 120), "the bank is back, and the waiting payment arrives, once")

print("\nOrbit Pay stops: MXIP and the banks carry on")
app("orbit-pay/stop.sh")
check(running() == {**everything, "orbit": False}, "only Orbit Pay is missing on the screen")
app("orbit-pay/start.sh")
run, why = start("ok")
check(run and paid(run), f"Orbit Pay is back and pays {why or ''}")

print("\nMXIP stops: Orbit Pay and the banks carry on")
app("mxip/stop.sh")
check(running() == {**everything, "mxip": False}, "only MXIP is missing on the screen")
app("mxip/start.sh")
end = time.time() + 240
while time.time() < end and not http("GET", "/api/state")[1]["setup"]["ready"]:
    time.sleep(3)
run, why = start("ok")
check(run and paid(run, 150), f"MXIP is back, remembers its clients, and pays {why or ''}")

print("\nThe screen stops: the apps carry on")
app("screen/stop.sh")
check(http("GET", "/api/health", base="http://localhost:8703")[0] == 200 and http("GET", "/api/health", base="http://localhost:8701")[0] == 200, "the apps answer without the screen")
app("screen/start.sh")
check(running() == everything, "everything runs again")
print(f"\n{len(failed)} failed" if failed else "\nEvery app stops and starts alone.")
sys.exit(bool(failed))
