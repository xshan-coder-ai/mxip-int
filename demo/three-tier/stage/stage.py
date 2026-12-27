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
        self.runs, self.lock = {}, threading.Lock()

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

    def journey(self, ref):
        """All tiers' steps for one payment, in time order, and whether it ended the way it should."""
        with self.lock:
            run = self.runs.get(ref)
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
        final = app["status"] in ("COMPLETED", "FAILED", "REFUSED")
        settled = answered == 200 and (mid.get("delivered") or not mid["found"])   # silence is never read as "no record"
        if final and settled and len(shown) == len(steps):
            out["done"] = True
            out["verdict"] = self.verdict(run, app, mid, bank)
            if run:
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
        if path == "/api/health":
            return self.send(200, self.stage.health())
        m = re.match(r"^/api/journey/([A-Z0-9-]{4,40})$", path)
        j = self.stage.journey(m[1]) if m else None
        return self.send(200, j) if j else self.send(404, {"error": "not found"})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        origin = self.headers.get("Origin")
        if origin and origin.split("://")[-1] != self.headers.get("Host"):
            return self.send(403, {"error": "cross-site request refused"})
        if self.path == "/api/reset":
            return self.send(200, {"ok": True}) if self.stage.reset() else self.send(
                409, {"error": "Could not reset. A payment may still be running, or a tier is not answering."})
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
