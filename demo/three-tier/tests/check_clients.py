#!/usr/bin/env python3
"""Registers clients on the running demo (./start.sh) and plays every situation of "Register and use a client", through the
same addresses the screen uses. Fails if one does not end as the handbook says.   Usage: check_clients.py [situation ...]"""
import json
import os
import sys
import time

from check_demo import STAGE, bad, check, http as plain
import urllib.error
import urllib.request

RUN = time.strftime("%H%M%S")
# the steps that must be seen, where they decide the story; the verdict checks the rest
MUST = {
    "ok": ["app-token", "app-token-given", "app-send", "mid-gate", "mid-check", "mid-ledger", "app-receipt", "mid-queue", "mid-send",
           "mid-outcome", "app-final", "app-sealed"],
    "slow": ["app-wait", "app-final"], "twice": ["app-again"], "renewed-token": ["app-gate-no-first", "app-again-given", "app-final"],
    "token-only": ["app-token-given"], "asks-too-much": [],
    **{k: ["app-token-refused"] for k in ("wrong-secret", "unknown-client", "wrong-grant", "unknown-grant", "no-grant")},
    **{k: ["app-send", "app-gate-no"] for k in ("no-token", "secret-as-token", "changed-token", "expired-token", "revoked-token",
                                                "no-permission", "suspended", "quota")},
    "no-key": ["mid-gate", "app-middle-no"], "bad-form": [], "amount-rule": ["mid-gate", "mid-ledger", "app-middle-no"],
    "key-reuse": ["app-middle-no", "app-final"], "not-mine": ["app-middle-no"], "ledger-down": ["app-middle-no-first", "app-retry", "app-final"],
    **{k: ["mid-outcome", "app-final"] for k in ("closed-account", "unknown-account", "over-limit")},
    "bank-closed": ["mid-retry", "mid-send-again", "app-final"], "too-late": ["mid-unknown", "mid-resolved", "app-final"],
}
NEVER = {"no-token": "mid-gate", "wrong-secret": "mid-gate", "changed-token": "mid-gate", "expired-token": "mid-gate", "no-permission": "mid-gate"}


def http(method, url, body=None):
    if body is None:
        return plain(method, url)
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def register(name, **kw):
    details = {"name": f"{name} {RUN}", "contact": "Sara Ali", "email": "sara@blueshop.example", "may": "pay", "limit": "none", **kw}
    status, r = http("POST", STAGE + "/api/clients", details)
    if status != 201:
        sys.exit(f"could not register {name}: {status} {r}")
    j = http("GET", f"{STAGE}/api/journey/{r['ref']}")[1]
    print(f"  {details['name']}: " + "; ".join(s["title"] for s in j["steps"]))
    if os.environ.get("DUMP"):
        print("JOURNEY " + json.dumps(j))
    check(j["verdict"]["ok"] and r["secret"] not in json.dumps(j), f"{name} is registered, the gate knows it, and its secret is in no step")
    return {"id": r["client"]["client_id"], "secret": r["secret"]}


def play(sid, client, want=None, must=None):
    print(f"\n{sid}", flush=True)
    status, r = http("POST", f"{STAGE}/api/client-run/{sid}", {**client, "account": "NGB0012345678", "amount": "2500"})
    if status != 202:
        return check(False, f"{sid}: did not start: {r}")
    end, j = time.time() + 170, {}
    while time.time() < end and not j.get("done"):
        time.sleep(1)
        j = http("GET", f"{STAGE}/api/journey/{r['ref']}")[1]
    for i, s in enumerate(j.get("steps", []), 1):
        print(f"    {i:>2}  {s['tier']:<7} {s['actor']:<22} {s['title']}  [{s['id']}]")
    if os.environ.get("DUMP"):
        print("JOURNEY " + json.dumps(j))
    if not j.get("done"):
        return check(False, f"{sid}: not finished after 170 s (status {j.get('status')})")
    for c in j["verdict"]["checks"]:
        check(c["ok"], c["text"])
    names = [s["id"] for s in j["steps"]]
    missing = [x for x in (MUST[sid] if must is None else must) if x not in names]
    check(not missing, f"{sid}: the deciding steps are shown" + (f"; missing {missing}" if missing else ""))
    if sid in NEVER:
        check(NEVER[sid] not in names, f"{sid}: it never came through the gate")
    check(client["secret"] not in json.dumps(j), f"{sid}: the secret is in no step")
    if want:
        check(want in j["verdict"]["text"], f"{sid}: “{j['verdict']['text']}”")
    if not j["verdict"]["ok"]:
        print("    last record: " + json.dumps(j["steps"][-1]["proof"])[:600])


def main():
    print("the registration form")
    good = {"name": f"Form Test {RUN}", "contact": "Sara Ali", "email": "sara@blueshop.example", "may": "pay", "limit": "none"}
    for field, value in (("name", "x"), ("name", "<b>x</b>"), ("contact", ""), ("email", "sara"), ("may", "everything"), ("limit", None)):
        status, r = http("POST", STAGE + "/api/clients", {**good, field: value})
        check(status == 422 and field in r["errors"], f"{field} = {value!r} is refused, with a hint at that field")
    payer = register("Blue Shop")
    status, r = http("POST", STAGE + "/api/clients", {**good, "name": f"blue shop {RUN}"})
    check(status == 409, "the same name twice is refused")

    situations = sys.argv[1:] or [s["id"] for s in http("GET", STAGE + "/api/client-scenarios")[1]["scenarios"]]
    check(set(MUST) == {s["id"] for s in http("GET", STAGE + "/api/client-scenarios")[1]["scenarios"]}, "this check knows every situation on the screen")
    for sid in situations:
        play(sid, register("Trial Shop", limit="trial") if sid == "quota" else payer)
    if len(sys.argv) > 1:
        return

    print("\nwhat the desk decides holds at the gate")
    reader = register("Read Only", may="read")
    play("ok", reader, "may only read", ["app-gate-no"])
    http("POST", f"{STAGE}/api/clients/{payer['id']}/off")
    time.sleep(8)
    play("ok", payer, "switched off", ["app-gate-no"])
    http("POST", f"{STAGE}/api/clients/{payer['id']}/on")
    time.sleep(8)
    status, r = http("POST", f"{STAGE}/api/clients/{payer['id']}/new-secret")
    check(status == 200 and r.get("secret") not in (None, payer["secret"]), f"a new secret is issued ({status} {'' if status == 200 else r})")
    if status == 200:
        old, payer = payer, {**payer, "secret": r["secret"]}
        play("ok", payer)
        print("  (the old secret, now)")
        status, r = http("POST", f"{STAGE}/api/client-run/token-only", old)
        time.sleep(4)
        ids = [s["id"] for s in http("GET", f"{STAGE}/api/journey/{r['ref']}")[1]["steps"]]
        check("app-token-refused" in ids, "the old secret no longer works")
    http("POST", f"{STAGE}/api/clients/{payer['id']}/remove")
    play("ok", payer, "belong to nobody", ["app-token-refused"])


if __name__ == "__main__":
    main()
    print(f"\n{len(bad)} problem(s): " + "; ".join(bad) if bad else "\nEvery client situation ended as the handbook says.")
    sys.exit(bool(bad))
