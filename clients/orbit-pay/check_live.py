#!/usr/bin/env python3
"""Plays the situations of the Pay page against a running Orbit Pay and a running MXIP, only through Orbit Pay's own web
address. Exit 0 only if every one ends as it should. Lab use: it makes real (lab) payments.

    ORBIT_URL=http://localhost:8096 APP_PASSWORD=... python3 clients/orbit-pay/check_live.py

BANK=northgate leaves out the late answer, which only the bank simulator gives by amount.
"""
import http.cookiejar
import json
import os
import sys
import time
import urllib.error
import urllib.request

URL = os.environ.get("ORBIT_URL", "http://localhost:8096").rstrip("/")
jar = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def call(path, body=None, ok=(200,)):
    req = urllib.request.Request(URL + "/api/" + path, None if body is None else json.dumps(body).encode(), {"Origin": URL, "Content-Type": "application/json"})
    try:
        with jar.open(req, timeout=100) as r:
            status, b = r.status, json.load(r)
    except urllib.error.HTTPError as e:
        status, b = e.code, json.load(e)
    if status not in ok:
        raise AssertionError(f"{path}: HTTP {status} {b}")
    return b


def pay(amount="250000", case="none", **more):
    d = call("draft", {})
    b = {"op_payment_ref": d["ref"], "amount": amount, "currency": "IQD", "creditor": {"ngb_account": more.pop("account", "NGB0012345678")}, "purpose": "TRANSFER", **more}
    return call("pay", {"body": json.dumps(b, indent=2), "key": d["key"], "case": case})["run"]


def until(rid, want, seconds):
    end = time.time() + seconds
    while True:
        r = next(x for x in call("state")["runs"] if x["id"] == rid)
        if r["status"] == want and not r["sending"]:
            return r
        if time.time() > end or (r["status"] in ("COMPLETED", "FAILED", "REFUSED") and not r["sending"]):
            raise AssertionError(f"wanted {want}, got {r['status']}: {json.dumps(r['events'])[:1500]}")
        time.sleep(1)


def final(rid, want, seconds=90):
    """The end of a payment, told by MXIP itself: its webhook reached this app and its signature was genuine."""
    r = until(rid, want, seconds)
    last = r["events"][-1]
    assert last["kind"] == "final" and last["by"] == "webhook", last
    assert bool(r["receipt"]) == (want == "COMPLETED"), r["receipt"]
    return r


def refused(rid, status, reason=None):
    e = until(rid, "REFUSED", 90)["events"][-1]
    assert e["status"] == status and (reason is None or e["reason"] == reason), e


def paid():
    r = final(pay(), "COMPLETED")
    assert '"COMPLETED"' in call("ask", {"run": r["id"]})["raw"]


def twice():
    r = final(pay(case="twice"), "COMPLETED")
    assert "replay" in [e["kind"] for e in r["events"]], r["events"]
    assert sum(x["txn"] == r["txn"] for x in call("state")["runs"]) == 1


def cancelled():
    refused(pay(case="cancelled"), 401)
    assert call("state")["token"]["state"] == "cancelled"
    call("token", {})
    final(pay(), "COMPLETED")


def made_up():
    call("token/typed", {"token": "let-me-in"})
    refused(pay(), 401)
    call("token/typed", {"token": ""})
    refused(pay(), 401)
    call("token", {})


def permit():
    q = call("quote", {"permit": f"ORBIT-{int(time.time())}-OK"})
    r = final(pay(q["amount"], account=q["account"], purpose="PERMIT_FEE", quote_id=q["quote_id"]), "COMPLETED")
    assert r["to"] == "Civic Permits Registry", r["to"]


CASES = [("a payment that works", paid), ("the bank refuses", lambda: final(pay(account="NGB0034567890"), "FAILED")), ("Pay pressed twice", twice),
         ("a request key used again", lambda: refused(pay("111000", "reuse"), 422, "idempotency-key-reused")), ("a cancelled token, then a new one", cancelled),
         ("a made-up token, and none", made_up), ("half a dinar", lambda: refused(pay("250.5"), 422, "too-many-decimals")),
         ("a message without an amount", lambda: refused(pay(None), 400)), ("a permit fee", permit), ("a bank that answers too late", lambda: final(pay("250777"), "COMPLETED", 300))]


if os.environ.get("BANK") == "northgate":          # its staff page decides who is slow, not the amount
    CASES.pop()


def main():
    call("state", ok=(401,))
    call("sign-in", {"password": "not the password"}, ok=(401,))
    call("sign-in", {"password": os.environ["APP_PASSWORD"]})
    bad = 0
    for name, fn in CASES:
        t0 = time.time()
        try:
            fn()
            print(f"PASS  {name} ({time.time() - t0:.0f} s)", flush=True)
        except (AssertionError, KeyError, StopIteration) as e:
            bad += 1
            print(f"FAIL  {name}: {type(e).__name__}: {e}", flush=True)
    print(f"Orbit Pay live check: {len(CASES) - bad} of {len(CASES)} passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
