#!/usr/bin/env python3
"""Plays the bank's situations on the three running apps: pays in Orbit Pay, presses the buttons on the bank's staff page,
and looks at both ends. Started by scripts/e2e/northgate.sh --check. Exit 0 only if every one ends as it should.
"""
import http.cookiejar
import json
import os
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request

E = os.environ
CERTS = E["CERTS"]


class App:
    def __init__(self, url, password):
        self.url = url.rstrip("/")
        self.web = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.password = password
        self.sign_in()

    def sign_in(self):
        self("sign-in", {"password": self.password})

    def __call__(self, path, body=None):
        r = urllib.request.Request(f"{self.url}/api/{path}", None if body is None else json.dumps(body).encode(), {"Origin": self.url, "Content-Type": "application/json"})
        try:
            with self.web.open(r, timeout=60) as x:
                return json.load(x)
        except urllib.error.HTTPError as e:
            raise AssertionError(f"{path}: HTTP {e.code} {e.read()[:300]}") from e


client, bank = App(E["ORBIT_URL"], E["APP_PASSWORD"]), App(E["BANK_URL"], E["STAFF_PASSWORD"])


def pay(amount="250000", to="NGB0012345678"):
    d = client("draft", {})
    b = {"op_payment_ref": d["ref"], "amount": amount, "currency": "IQD", "creditor": {"ngb_account": to}, "purpose": "TRANSFER"}
    return client("pay", {"body": json.dumps(b), "key": d["key"], "case": "none"})["run"]


def run(rid):
    return next(x for x in client("state")["runs"] if x["id"] == rid)


def until(what, seconds, why):
    end = time.time() + seconds
    while not (got := what()):
        if time.time() > end:
            raise AssertionError(f"not within {seconds} s: {why()}")
        time.sleep(1)
    return got


def ends(rid, want, seconds=60):
    r = until(lambda: (r := run(rid))["status"] in ("COMPLETED", "FAILED", "REFUSED") and r, seconds, lambda: json.dumps(run(rid))[:900])
    assert r["status"] == want, (want, r["status"], json.dumps(r["events"])[:900])
    return r


def seen(n=0):
    """The transfers that the bank got after the n-th, oldest first."""
    return [t for t in reversed(bank("state")["transfers"]) if t["id"] > n]


def newest():
    t = bank("state")["transfers"]
    return t[0]["id"] if t else 0


def money(st=None):
    return {a["id"]: int(a["balance"].replace(",", "").split(".")[0]) for a in (st or bank("state"))["accounts"]}


def moved(before, amount, to="NGB0012345678"):
    st = bank("state")
    after = money(st)
    assert st["balanced"] and after[to] - before[to] == amount and before["OPSETTLE01"] - after["OPSETTLE01"] == amount, (before, after)


def waits(rid, n, seconds=12):
    """MXIP has the payment, but it goes nowhere: the bank books nothing after its n-th message."""
    until(lambda: run(rid)["status"] == "PENDING", 10, lambda: run(rid))
    end = time.time() + seconds
    while time.time() < end:
        assert run(rid)["status"] == "PENDING", run(rid)
        assert not [t for t in seen(n) if t["result"] == "POSTED"]
        time.sleep(1)


def paid():
    b, n = money(), newest()
    r = ends(pay(), "COMPLETED")
    moved(b, 250000)
    assert [t["result"] for t in seen(n)] == ["POSTED"] and seen(n)[0]["ngb_ref"] == r["receipt"], (seen(n), r["receipt"])


def refusals():
    for amount, to, why in (("250000", "NGB0034567890", "AccountClosed"), ("10000001", "NGB0012345678", "AmountLimitExceeded"),
                            ("250000", "NGB0000000000", "InvalidCreditorAccount")):
        b, n = money(), newest()
        ends(pay(amount, to), "FAILED")
        assert [t["result"] for t in seen(n)] == [why], (why, seen(n))
        assert money() == b


def no_right_to_pay():
    bank("may-pay", {"on": False})
    try:
        ends(pay(), "FAILED")
    finally:
        bank("may-pay", {"on": True})


def token_ended():
    b = money()
    bank("end-token", {})
    ends(pay(), "COMPLETED")
    moved(b, 250000)


def suspended():
    b, n = money(), newest()
    bank("partner", {"on": False})
    try:
        rid = pay()
        waits(rid, n)
    finally:
        bank("partner", {"on": True})
    ends(rid, "COMPLETED", 90)
    moved(b, 250000)


def hand_over(secret):
    subprocess.run(E["HAND_OVER"].split(), input=secret + "\n", text=True, check=True, stdout=subprocess.DEVNULL)


def new_secret():
    b, n = money(), newest()
    fresh = bank("new-secret", {})["secret"]
    rid = pay()
    waits(rid, n)
    hand_over(fresh)
    ends(rid, "COMPLETED", 90)
    moved(b, 250000)


def slow():
    bank("mode", {"mode": "slow"})
    t0 = time.time()
    ends(pay(), "COMPLETED")
    assert time.time() - t0 >= 5


def lost_answer():
    b, n = money(), newest()
    bank("mode", {"mode": "late"})
    ends(pay(), "COMPLETED", 180)
    moved(b, 250000)
    assert [t["result"] for t in seen(n)].count("POSTED") == 1


def closed():
    b, n = money(), newest()
    bank("mode", {"mode": "closed"})
    rid = pay()
    waits(rid, n)
    ends(rid, "COMPLETED", 150)
    moved(b, 250000)


def use_certificate(name):
    for k in ("pem", "key"):
        shutil.copyfile(f"{CERTS}/{name}.{k}", f"{CERTS}/bank.{k}")
    subprocess.run(E["RESTART_BANK"].split(), check=True, stdout=subprocess.DEVNULL)

    def up():
        try:
            bank.sign_in()
            return True
        except (OSError, AssertionError):
            return False
    until(up, 60, lambda: "the bank did not come back")


def wrong_certificate(name):
    """MXIP must refuse this bank twice: while it holds a token (no transfer goes out) and when it needs a new one (its secret
    does not go out). The first payment stays open afterwards: a connection that broke is no proof that nothing was sent, so
    MXIP asks the bank and never pays again by itself. After its finality window it is FAILED (scripts/e2e/finality-cases.sh)."""
    ends(pay(), "COMPLETED")
    for f in ("pem", "key"):
        shutil.copyfile(f"{CERTS}/bank.{f}", f"{CERTS}/good.{f}")
    b, n = money(), newest()
    try:
        use_certificate(name)
        assert bank("state")["token"] == "valid"
        first = pay()
        waits(first, n, 15)
        hand_over(bank("new-secret", {})["secret"])
        knocks = bank("state")["sign_ins"]
        second = pay()
        waits(second, n, 15)
        assert bank("state")["sign_ins"] == knocks, "MXIP sent its secret to a bank it cannot trust"
        assert not seen(n) and money() == b
    finally:
        use_certificate("good")
    ends(second, "COMPLETED", 120)
    waits(first, newest(), 5)
    moved(b, 250000)


def the_door():
    """What anybody else finds at MXIP's entrance."""
    ctx = ssl.create_default_context(cafile=E["BANK_CA"])
    for path, data, want in (("/", None, 404), ("/api/state", None, 404), ("/health", None, 404), ("/api/sign-in", b"{}", 404),
                             ("/oauth2/token", b"grant_type=client_credentials", 401), ("/CoreBank/TransferService", b"<x/>", 401)):
        try:
            with urllib.request.urlopen(urllib.request.Request(E["BANK_PARTNER_URL"] + path, data), context=ctx, timeout=10) as r:
                got = r.status
        except urllib.error.HTTPError as e:
            got = e.code
        assert got == want, (path, got)


CASES = [("a payment moves money at the bank", paid), ("strangers at the door", the_door), ("closed account, above the limit, unknown account", refusals), ("MXIP has no right to pay", no_right_to_pay),
         ("the bank ended MXIP's token", token_ended), ("MXIP is suspended, then let in", suspended), ("a new secret, handed over", new_secret),
         ("a slow answer", slow), ("a lost answer", lost_answer), ("the bank is closed for a minute", closed),
         ("a certificate made for another name", lambda: wrong_certificate("other-name")), ("a certificate MXIP does not know", lambda: wrong_certificate("unknown"))]


def main():
    bad = 0
    for name, fn in CASES:
        t0 = time.time()
        try:
            fn()
            print(f"PASS  {name} ({time.time() - t0:.0f} s)", flush=True)
        except (AssertionError, KeyError, StopIteration, subprocess.CalledProcessError) as e:
            bad += 1
            print(f"FAIL  {name}: {type(e).__name__}: {e}", flush=True)
    print(f"Northgate live check: {len(CASES) - bad} of {len(CASES)} passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
