#!/usr/bin/env python3
"""The presenter's screen. Not part of the architecture: it only presses the buttons and reads each tier's own record.

It asks every tier "what did you do for this payment?", puts the answers in time order, and lets the presenter show them
one at a time. A real payment takes about a second, which is too fast to follow, so the payment runs at full speed and the
screen then replays the recorded steps at the audience's pace.
"""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("PORT", "8080"))
APP = os.environ.get("APP_URL", "http://client-app:8080")
MID = os.environ.get("MIDDLE_URL", "http://step-viewer:8080")
BANK = os.environ.get("BANK_URL", "http://bank:8081")
DESK = os.environ.get("DESK_URL", "http://registration-desk:8080")
LEDGER_DOOR = os.environ.get("LEDGER_DOOR_URL", "http://ledger-door:8474/proxies/ledger")
SETTLE_MS = 2000        # a step is shown once it is this old, so a slower record can still take its place before it
KARIM, NOOR, CLOSED = "NGB0012345678", "NGB0023456789", "NGB0034567890"

SCENARIOS = {
    "normal": {"title": "A normal payment", "short": "Money goes from the app to the bank, and the good news comes back.",
               "seconds": 5, "pay": {"account": KARIM, "amount": "250000"}, "expect": ("COMPLETED", 1),
               "end": "The money moved once, and everyone agrees on it."},
    "refused": {"title": "The bank says no", "short": "The receiving account is closed, so nothing is paid.",
                "seconds": 5, "pay": {"account": CLOSED, "amount": "90000"}, "expect": ("FAILED", 0),
                "end": "No money moved, and the customer has hers back."},
    "double": {"title": "Pressed twice", "short": "The same payment is sent two times, but paid only once.",
               "seconds": 5, "pay": {"account": NOOR, "amount": "125000", "double": True}, "expect": ("COMPLETED", 1),
               "end": "Two presses, one payment."},
    "offline": {"title": "The bank is closed", "short": "The bank goes offline. The payment waits and then goes through by itself.",
                "seconds": 40, "pay": {"account": KARIM, "amount": "60000"}, "expect": ("COMPLETED", 1),
                "end": "The bank was away, and the payment still arrived, exactly once."},
    "late": {"title": "The bank answers too late", "short": "The money moves, but the answer gets lost. Nobody guesses.",
             "seconds": 70, "pay": {"account": NOOR, "amount": "310000"}, "expect": ("COMPLETED", 1),
             "end": "The answer was lost, but the money moved only once and the truth was found."},
    "stranger": {"title": "A stranger knocks", "short": "A request without a pass is stopped at the front gate.",
                 "seconds": 5, "pay": {"account": KARIM, "amount": "999000", "stranger": True}, "expect": ("REFUSED", 0),
                 "end": "It got as far as the gate and no further."},
}


def S(group, title, short, http, status="REFUSED", moved=0, seconds=5, end="", pay=None, needs=None):
    return {"group": group, "title": title, "short": short, "http": http, "status": status, "moved": moved, "seconds": seconds,
            "end": end, "pay": pay or {}, "needs": needs}


GROUPS = {"good": "Everything works", "token": "Getting a token", "gate": "At the front gate", "form": "At the services behind the gate",
          "bank": "At the bank"}
# A newly registered client. http: the answer to its last request; needs: what kind of client it takes.
CLIENT_SCENARIOS = {
    "ok": S("good", "Pay with a token", "Id and secret, token, request, bank, answer.", 202, "COMPLETED", 1, end="The client was paid for, and all tiers agree."),
    "slow": S("good", "The bank takes 5 seconds", "The client waits and asks again until the bank has answered.", 202, "COMPLETED", 1, 15,
              "Waiting is normal. The client was told the truth all along."),
    "twice": S("good", "The request is sent twice", "The network was shaky. It is paid once.", 202, "COMPLETED", 1, end="Two requests, one payment."),
    "renewed-token": S("good", "The token expires and is renewed", "Refused, new token, same payment, paid.", 202, "COMPLETED", 1, 20,
                       "A new token was all it took."),
    "token-only": S("token", "Just get a token", "See what is written inside it.", 200, "TOKEN", end="The client holds a token."),
    "wrong-secret": S("token", "Wrong secret", "The id is right, the secret is not.", 401, end="Without the right secret there is no token."),
    "unknown-client": S("token", "Unknown client id", "Nobody registered this id.", 401, end="Unknown clients get no token."),
    "wrong-grant": S("token", "A way that is not allowed", "It offers a user's password instead of its own secret.", 400, end="This client may use its own id and secret only."),
    "unknown-grant": S("token", "A way that does not exist", "The gate has never heard of it.", 400, end="The gate accepts only what it knows."),
    "no-grant": S("token", "An incomplete question", "It forgets to say how it wants to get a token.", 400, end="An incomplete question gets no token."),
    "asks-too-much": S("token", "A made-up permission", "It asks for a permission that does not exist.", 403, end="The token names the made-up permission, but it opens nothing."),
    "no-token": S("gate", "No token", "The client forgets to attach it.", 401, end="No token, no entry."),
    "secret-as-token": S("gate", "The secret instead of a token", "The gate wants a token here, not the secret.", 401, end="The secret opens only the token desk."),
    "changed-token": S("gate", "A changed token", "One letter is different.", 401, end="A changed token is worthless."),
    "expired-token": S("gate", "An expired token", "Its time is over.", 401, seconds=15, end="An old token does not work."),
    "revoked-token": S("gate", "A cancelled token", "The client cancelled it, and somebody still tries it.", 401, seconds=15, end="A cancelled token does not work."),
    "no-permission": S("gate", "The token may only read", "It is a good token, but not for paying.", 403, end="Knowing who you are is one thing. What you may do is another."),
    "suspended": S("gate", "The client is switched off", "The desk switches it off, and on again afterwards.", 401, seconds=20, end="A switched-off client is stopped, even with a good token."),
    "quota": S("gate", "Too many requests", "The limit is 20 a minute.", 429, seconds=20, needs="trial",
               end="The limit held. It opens again within a minute."),
    "no-key": S("gate", "No request key", "Without it, a repeat could pay twice.", 400, end="No key, no payment."),
    "bad-form": S("gate", "The amount is missing", "The form is not complete.", 400, end="An incomplete form goes nowhere."),
    "amount-rule": S("form", "Half a dinar", "The form is complete, but the amount breaks a rule.", 422, end="It was refused, written down, and never reached the bank."),
    "key-reuse": S("form", "One key for two payments", "The second one has another amount.", 422, "COMPLETED", 1, end="The first payment went through. The second was refused."),
    "not-mine": S("form", "Somebody else's payment", "It asks for a payment of Orbit Pay.", 404, end="Every client sees only its own payments."),
    "ledger-down": S("form", "The ledger is away", "It is gone for 8 seconds. The client tries again.", 202, "COMPLETED", 1, 20, "The client tried again with the same key, and was paid for once."),
    "closed-account": S("bank", "The account is closed", "The bank says no, with a reason.", 202, "FAILED", 0, pay={"account": CLOSED}, end="The reason travelled all the way back. No money moved."),
    "unknown-account": S("bank", "The account does not exist", "The bank does not know it.", 202, "FAILED", 0, pay={"account": "NGB0099999999"}, end="The bank did not know the account. No money moved."),
    "over-limit": S("bank", "Too much money", "More than the bank moves in one transfer.", 202, "FAILED", 0, pay={"amount": "10000001"}, end="The bank's limit held. No money moved."),
    "bank-closed": S("bank", "The bank is closed", "The payment waits and goes through by itself.", 202, "COMPLETED", 1, 40, "The bank was away, and the payment still arrived, once."),
    "too-late": S("bank", "The bank answers too late", "The money moves, but the answer gets lost.", 202, "COMPLETED", 1, 70, "The answer was lost, but the truth was found. The money moved once."),
}
PAST_GATE = {k for k, v in CLIENT_SCENARIOS.items() if v["group"] in ("form", "bank") or k in ("ok", "slow", "twice", "renewed-token")}


def call(method, url, body=None, timeout=6):
    data = json.dumps(body).encode() if body is not None else (b"" if method == "POST" else None)
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except ValueError:
            return e.code, {}
    except (OSError, ValueError):
        return 0, {}


class Stage:
    def __init__(self, call=call, offline_seconds=12):
        self.call, self.offline_seconds = call, offline_seconds
        self.runs, self.fixed, self.lock = {}, {}, threading.Lock()

    def health(self):
        out = []
        for key, name, url in (("client", "Client app", APP), ("middle", "WSO2 and services", MID), ("bank", "Bank", BANK)):
            status, h = self.call("GET", url + "/api/health")
            up = status == 200 and h.get("has_credentials", True) and h.get("open", True)
            why = "" if up else ("not answering yet" if status != 200 else "waiting for its id and secret"
                                 if key == "client" else "closed")
            out.append({"tier": key, "name": name, "up": up, "why": why})
        return out

    def run(self, sid):
        """Starts one situation. Returns (reference, None) or (None, reason in plain words)."""
        s = SCENARIOS[sid]
        with self.lock:
            busy = next((r for r in self.runs.values() if not r["done"] and time.time() - r["started"] < 180), None)
            if busy:
                return None, "Another payment is still running. Wait until it finishes."
            hold = {"sid": sid, "started": time.time(), "done": False}
            self.runs["starting"] = hold
        try:
            status, before = self.call("GET", BANK + "/api/health")
            if status != 200:
                return None, "The bank tier is not answering. Start it with start.sh."
            if sid != "offline" and not before.get("open"):
                self.call("POST", BANK + "/api/open")
            if sid == "offline":
                self.call("POST", BANK + "/api/close")
            if sid == "late":
                self.call("POST", BANK + "/api/slow-next")
            status, r = self.call("POST", APP + "/api/pay", s["pay"])
            if status != 202:
                if sid == "offline":
                    self.call("POST", BANK + "/api/open")
                return None, r.get("error") or "The client app is not answering. Start it with start.sh."
            if sid == "offline":
                threading.Timer(self.offline_seconds, lambda: self.call("POST", BANK + "/api/open")).start()
            with self.lock:
                self.runs[r["ref"]] = {**hold, "messages_before": before.get("messages", 0)}
            return r["ref"], None
        finally:
            with self.lock:
                self.runs.pop("starting", None)

    # -------------------------------------------------------------- newly registered clients
    def register(self, details):
        """The registration desk's answer, with its steps kept so the screen can show them like any other story."""
        status, r = self.call("POST", DESK + "/clients", details, 90)
        if status != 201:
            return status or 503, {"errors": r.get("errors") or {"name": "The registration desk is not answering. Start it with start.sh."}}
        ref = "REG-" + r["client"]["client_id"][:8].upper().replace("_", "X")
        checks = [{"text": "The client has an id and a secret", "ok": bool(r["client"]["client_id"] and r["secret"])},
                  {"text": "A first test token was accepted at the front gate", "ok": r["ready"]}]
        with self.lock:
            self.fixed[ref] = {"ref": ref, "txn": None, "status": "REGISTERED", "words": "Registered", "sid": None, "done": True, "steps": r["steps"],
                               "verdict": {"ok": r["ready"], "text": f"{r['client']['name']} is registered and can start." if r["ready"] else
                                           "The client is registered, but the front gate does not know it yet.", "checks": checks}}
        return 201, {"ref": ref, "client": r["client"], "secret": r["secret"]}

    def clients(self):
        status, r = self.call("GET", DESK + "/clients")
        return r if status == 200 else None

    def desk(self, client_id, action, body=None):
        return self.call("POST", f"{DESK}/clients/{client_id}/{action}", body or {}, 60)

    def run_client(self, sid, b):
        """Starts one situation for a client: {id, secret, account, amount}. The id may be anything somebody typed."""
        s = CLIENT_SCENARIOS[sid]
        cid, secret = str(b.get("id") or "").strip(), str(b.get("secret") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", cid) or not 8 <= len(secret) <= 200:
            return None, "Enter the client's id and secret."
        pay = {"account": str(b.get("account") or KARIM), "amount": str(b.get("amount") or "250000").replace(",", "").strip(), **s["pay"]}
        if not re.fullmatch(r"[1-9][0-9]{0,11}", pay["amount"]) or not re.fullmatch(r"[A-Z0-9]{6,34}", pay["account"]):
            return None, "Enter a whole number of dinars above zero, and choose an account."
        listed = self.clients()
        if listed is None:
            return None, "The registration desk is not answering. Start it with start.sh."
        c = next((x for x in listed if x["client_id"] == cid), None)
        if s["needs"] == "trial" and (not c or c["limit"] != "trial"):
            return None, "This one needs a client with the limit “20 requests a minute”. Register one with that limit."
        with self.lock:
            if any(not r["done"] and time.time() - r["started"] < 180 for r in self.runs.values()):
                return None, "Another payment is still running. Wait until it finishes."
            hold = {"sid": sid, "client": c, "started": time.time(), "done": False}
            self.runs["starting"] = hold
        undo = []
        try:
            status, before = self.call("GET", BANK + "/api/health")
            if status != 200:
                return None, "The bank tier is not answering. Start it with start.sh."
            if not before.get("open"):
                self.call("POST", BANK + "/api/open")
            if sid in ("expired-token", "renewed-token") and c:
                if self.desk(cid, "token-life", {"seconds": 6})[0] != 200:
                    return None, "The desk could not shorten this client's tokens. Try again in a moment."
                undo.append((4, lambda: self.desk(cid, "token-life", {"seconds": 3600})))
            if sid == "suspended":
                if not c:
                    return None, "Only a registered client can be switched off."
                self.desk(cid, "off")
                if c["state"] == "on":
                    hold["after"] = lambda: self.desk(cid, "on")
            if sid == "ledger-down":
                self.call("POST", LEDGER_DOOR, {"enabled": False})
                undo.append((8, lambda: self.call("POST", LEDGER_DOOR, {"enabled": True})))
            if sid == "bank-closed":
                self.call("POST", BANK + "/api/close")
                undo.append((self.offline_seconds, lambda: self.call("POST", BANK + "/api/open")))
            if sid == "slow":
                self.call("POST", BANK + "/api/slow-next", {"seconds": 5})
            if sid == "too-late":
                self.call("POST", BANK + "/api/slow-next")
            status, r = self.call("POST", APP + "/api/console/run", {
                "scenario": sid, "client": {"name": c["name"] if c else "Unknown client", "id": cid, "secret": secret}, **pay})
            if status != 202:
                return None, r.get("error") or "The client tier is not answering. Start it with start.sh."
            with self.lock:
                self.runs[r["ref"]] = {**hold, "messages_before": before.get("messages", 0)}
            return r["ref"], None
        finally:
            for seconds, fn in undo:                       # always, also when the start failed
                threading.Timer(seconds, fn).start()
            with self.lock:
                self.runs.pop("starting", None)

    def client_verdict(self, run, app, mid, bank):
        """What had to happen for this client and this situation, against what the tiers recorded."""
        s, c = CLIENT_SCENARIOS[run["sid"]], run["client"]
        want, status, times, end = s["http"], s["status"], s["moved"], s["end"]
        if not c and s["group"] != "token":
            want, status, times, end = 401, "REFUSED", 0, "This id and secret belong to nobody, so there is no token."
        elif c and run["sid"] in PAST_GATE and (c["state"] == "off" or c["may"] != "pay"):
            want, status, times = 401 if c["state"] == "off" else 403, "REFUSED", 0
            end = "This client is switched off, so the gate stopped it." if c["state"] == "off" else "This client may only read, so the gate stopped it."
        want = want if isinstance(want, tuple) else (want,)
        moved = bank.get("times_money_moved", 0)
        checks = [{"text": f"The answer to the client's last request was HTTP {app.get('http')}", "ok": app.get("http") in want},
                  {"text": f"It ended as “{ {'REFUSED': 'refused', 'TOKEN': 'has a token', 'FAILED': 'not paid', 'COMPLETED': 'paid'}.get(app['status'], app['status'].lower())}”",
                   "ok": app["status"] == status},
                  {"text": "Money moved " + {0: "0 times", 1: "once"}.get(moved, f"{moved} times") + " in the bank's books", "ok": moved == times}]
        if run["sid"] == "not-mine":
            pass                                           # Orbit Pay may be paying at the same time
        elif status in ("REFUSED", "TOKEN"):
            _, h = self.call("GET", BANK + "/api/health")
            checks.append({"text": "The bank received no message", "ok": h.get("messages") == run["messages_before"]})
        else:
            checks.append({"text": "The ledger agrees: " + str(mid.get("state_words")), "ok": mid.get("state") == status})
        ok = all(x["ok"] for x in checks)
        return {"ok": ok, "text": end if ok else "This did not end the way it should. The steps show where it differs.", "checks": checks}

    def journey(self, ref):
        """All tiers' steps for one payment, in time order, and whether it ended the way it should."""
        with self.lock:
            run = self.runs.get(ref)
            if ref in self.fixed:
                return self.fixed[ref]
        status, app = self.call("GET", f"{APP}/api/journey/{ref}")
        if status != 200:
            return None
        answered, mid = self.call("GET", f"{MID}/api/journey/{ref}")
        bank = {}
        if mid.get("found"):
            answered, bank = self.call("GET", f"{BANK}/api/journey/{mid['e2e_id']}")
        steps = sorted(app["steps"] + mid.get("steps", []) + bank.get("steps", []), key=lambda s: (s["at"], s["order"]))
        horizon = time.time() * 1000 - SETTLE_MS
        shown = [s for s in steps if s["at"] <= horizon]
        out = {"ref": ref, "txn": app.get("txn"), "status": app["status"], "words": app["words"], "steps": shown,
               "done": False, "verdict": None, "sid": run["sid"] if run else None}
        final = app["status"] in ("COMPLETED", "FAILED", "REFUSED", "TOKEN", "UNSURE")
        settled = answered == 200 and (mid.get("delivered") or not mid["found"] or mid["state"] == "REJECTED")   # silence is never read as "no record"
        if final and settled and len(shown) == len(steps):
            out["done"] = True
            out["verdict"] = (self.client_verdict if run and "client" in run else self.verdict)(run, app, mid, bank)
            if run and not run["done"]:
                if run.get("after"):
                    run["after"]()
                with self.lock:
                    run["done"] = True
        return out

    def verdict(self, run, app, mid, bank):
        """Checked against the bank's books, not assumed."""
        moved = bank.get("times_money_moved", 0)
        checks = [{"text": f"The app shows “{app['words']}”", "ok": True},
                  {"text": "Money moved " + {0: "0 times", 1: "once"}.get(moved, f"{moved} times") + " in the bank's books",
                   "ok": moved == (1 if app["status"] == "COMPLETED" else 0)}]
        ok, end = checks[1]["ok"], "The payment has finished."
        if run:
            s = SCENARIOS[run["sid"]]
            want, times = s["expect"]
            checks[0]["ok"] = app["status"] == want
            checks[1]["ok"] = moved == times
            if run["sid"] == "stranger":
                checks[0]["text"] = "The front gate refused it"
                _, h = self.call("GET", BANK + "/api/health")
                checks.append({"text": "The ledger has no record of it", "ok": not mid.get("found", False)})
                checks.append({"text": "The bank received no message", "ok": h.get("messages") == run["messages_before"]})
            else:
                checks.append({"text": "The ledger agrees: " + str(mid.get("state_words")), "ok": mid.get("state") == want})
            ok = all(c["ok"] for c in checks)
            end = s["end"] if ok else "This did not end the way it should. The steps show where it differs."
        return {"ok": ok, "text": end, "checks": checks}

    def reset(self):
        """Fresh wallet and fresh bank books for the next audience. The ledger keeps its history: it never deletes."""
        with self.lock:
            if any(not r["done"] and time.time() - r["started"] < 180 for r in self.runs.values()):
                return False
            self.runs.clear()
            self.fixed.clear()
        return all(self.call("POST", u + "/api/reset")[0] == 200 for u in (APP, BANK))


class Handler(BaseHTTPRequestHandler):
    stage = None

    def send(self, status, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if ctype != "font/woff2":
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        files = {"/": ("index.html", "text/html; charset=utf-8"), "/font.woff2": ("font.woff2", "font/woff2")}
        path = self.path.split("?")[0]
        if path in files:
            name, ctype = files[path]
            with open(os.path.join(HERE, "web", name), "rb") as f:
                return self.send(200, f.read(), ctype)
        if path == "/api/scenarios":
            return self.send(200, [{"id": k, **{f: v[f] for f in ("title", "short", "seconds")}} for k, v in SCENARIOS.items()])
        if path == "/api/client-scenarios":
            return self.send(200, {"groups": GROUPS, "scenarios": [{"id": k, **{f: v[f] for f in ("group", "title", "short", "seconds", "needs")}}
                                                                    for k, v in CLIENT_SCENARIOS.items()]})
        if path == "/api/clients":
            listed = self.stage.clients()
            return self.send(200, listed) if listed is not None else self.send(503, {"error": "The registration desk is not answering yet."})
        if path == "/api/health":
            return self.send(200, self.stage.health())
        m = re.match(r"^/api/journey/([A-Z0-9-]{4,40})$", path)
        j = self.stage.journey(m[1]) if m else None
        return self.send(200, j) if j else self.send(404, {"error": "not found"})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        origin = self.headers.get("Origin")
        if origin and origin.split("://")[-1] != self.headers.get("Host"):
            return self.send(403, {"error": "cross-site request refused"})
        if self.path == "/api/reset":
            return self.send(200, {"ok": True}) if self.stage.reset() else self.send(
                409, {"error": "Could not reset. A payment may still be running, or a tier is not answering."})
        try:
            b = json.loads(raw or b"{}")
            if not isinstance(b, dict):
                raise ValueError
        except ValueError:
            return self.send(422, {"error": "The request could not be read."})
        if self.path == "/api/clients":
            return self.send(*self.stage.register(b))
        m = re.match(r"^/api/clients/([A-Za-z0-9_-]{8,80})/(off|on|remove|new-secret)$", self.path)
        if m:
            status, r = self.stage.desk(m[1], m[2])
            return self.send(200, r) if status == 200 else self.send(status or 503, {"error": next(iter((r.get("errors") or {}).values()), "The registration desk is not answering.")})
        m = re.match(r"^/api/client-run/([a-z-]+)$", self.path)
        if m and m[1] in CLIENT_SCENARIOS:
            ref, problem = self.stage.run_client(m[1], b)
            return self.send(202, {"ref": ref}) if ref else self.send(409, {"error": problem})
        m = re.match(r"^/api/run/([a-z]+)$", self.path)
        if not m or m[1] not in SCENARIOS:
            return self.send(404, {"error": "not found"})
        ref, problem = self.stage.run(m[1])
        return self.send(202, {"ref": ref}) if ref else self.send(409, {"error": problem})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    Handler.stage = Stage()
    print(f"presenter's screen on :{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
