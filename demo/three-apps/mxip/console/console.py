#!/usr/bin/env python3
"""App 2, MXIP: its own small service beside WSO2, for the demo's screen. It covers four things:

    clients     registered in WSO2 API Manager (desk.py)
    bank link   MXIP's id and secret at each bank, in the files that the integrator (MI) reads
    ledger      takes the ledger away for a few seconds, to show what happens then
    records     what MI's log and the ledger's journal say about one payment (records.py)

Demo only: it has no login, so it listens on this computer only.
"""
import base64
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psycopg

import desk
import records

BANK_ID = os.environ.get("BANK_CLIENT_ID", "mxip-middleware")                    # MXIP's id, the same at every bank
BANKS = dict(b.split("=", 1) for b in os.environ.get("BANKS", "NGB=http://api.northgate.example:8080").split())
BANK_FOLDER = os.environ.get("BANK_CLIENT_FOLDER", "/bank-client")
LEDGER_DOOR = os.environ.get("LEDGER_DOOR_URL", "http://ledger-door:8474/proxies/ledger")
lock = threading.RLock()
ledger_timer = None


# ------------------------------------------------------------------ the link to the bank
def bank_client(bank):
    try:
        with open(f"{BANK_FOLDER}/{bank}.properties", encoding="utf-8") as f:
            return dict(line.strip().split("=", 1) for line in f if "=" in line)
    except OSError:
        return {}


def save_bank_client(bank, secret):
    """MI reads this file again on every use. A new epoch makes it ask for a new token even if the secret is the same."""
    if not re.fullmatch(r"[A-Za-z0-9._~-]{8,100}", secret):
        raise desk.Refused(422, "A secret has 8 to 100 letters, digits, dots or dashes.")
    path = f"{BANK_FOLDER}/{bank}.properties"
    with lock:
        with open(path + ".part", "w", encoding="utf-8") as f:
            f.write(f"client_id={BANK_ID}\nclient_secret={secret}\nepoch={time.time_ns()}\n")
        os.chmod(path + ".part", 0o644)
        os.replace(path + ".part", path)


def test_bank_link(bank):
    """Signs in to the bank with the saved id and secret. MI keeps its own token; this one is not used."""
    c = bank_client(bank)
    pair = base64.b64encode(f"{c.get('client_id')}:{c.get('client_secret')}".encode()).decode()
    req = urllib.request.Request(BANKS[bank] + "/oauth2/token", data=b"grant_type=client_credentials&scope=transfers:create",
                                 headers={"Authorization": "Basic " + pair, "Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=5):
            return "accepted"
    except urllib.error.HTTPError as e:
        return "refused" if e.code in (400, 401) else "unreachable"
    except OSError:
        return "unreachable"


def bank_links():
    """What MXIP itself knows about each bank: the last sign-in since the secret was saved."""
    out, last = {}, records.last_bank_auths()
    for bank in BANKS:
        c, seen = bank_client(bank), last.get(bank)
        fresh = not seen or seen["at"] < int(c.get("epoch") or 0) // 1_000_000
        out[bank] = {"secret": c.get("client_secret", ""), "state": "ready" if fresh else {"NEW": "token", "REUSED": "token", "REFUSED": "refused"}.get(seen["result"], "unreachable")}
    return out


# ------------------------------------------------------------------ the ledger's door
def ledger_away(seconds=None):
    """seconds: take the ledger away for that long. None: is it away now?"""
    def door(body=None):
        req = urllib.request.Request(LEDGER_DOOR, data=json.dumps(body).encode() if body else None,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())["enabled"]
    global ledger_timer
    if seconds is None:
        return not door()
    with lock:
        if ledger_timer:
            ledger_timer.cancel()
        door({"enabled": seconds <= 0})
        if seconds > 0:
            ledger_timer = threading.Timer(min(60, seconds), lambda: door({"enabled": True}))
            ledger_timer.daemon = True
            ledger_timer.start()
    return seconds > 0


# ------------------------------------------------------------------ web
class Handler(BaseHTTPRequestHandler):
    def send(self, status, body):
        data = json.dumps(body, default=str).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def answer(self, work):
        try:
            out = work()
            self.send(200 if out is not None else 404, out if out is not None else {"error": "not found"})
        except desk.Refused as e:
            self.send(e.status, {"error": str(e)})
        except psycopg.Error:
            self.send(503, {"error": "The ledger's database is not answering."})
        except (ValueError, KeyError, TypeError, AttributeError):
            self.send(422, {"error": "MXIP could not use this."})
        except (RuntimeError, OSError, StopIteration) as e:
            print(f"console: {self.path}: {type(e).__name__}: {e}", flush=True)
            self.send(502, {"error": "A part of MXIP did not answer. Try again in a moment."})

    def do_GET(self):
        self.answer(self.read)

    def read(self):
        if self.path in ("/", "/api/health"):
            return {"app": "MXIP", "up": records.readable()}
        if self.path == "/api/state":
            return {"clients": [desk.public(c) for c in desk.load()], "banks": bank_links(), "ledger_away": ledger_away()}
        m = re.fullmatch(r"/api/payment/([0-9A-Z]{26})", self.path)
        return records.payment(m[1]) if m else None

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        origin = self.headers.get("Origin")
        if origin and origin.split("://")[-1] != self.headers.get("Host"):
            return self.send(403, {"error": "cross-site request refused"})
        self.answer(lambda: self.act(json.loads(raw or b"{}")))

    def act(self, b):
        if self.path == "/api/clients":
            return desk.register(b)
        m = re.fullmatch(r"/api/clients/([A-Za-z0-9_-]{8,80})/(off|on|remove|new-secret|token-life)", self.path)
        if m:
            return desk.change(m[1], m[2], b)
        m = re.fullmatch(r"/api/bank-link/([A-Z0-9]{2,8})(/test|/fresh)?", self.path)
        if m and m[1] in BANKS:
            if m[2] == "/fresh":                             # the integrator signs in again with the next payment
                save_bank_client(m[1], bank_client(m[1])["client_secret"])
                return {"ok": True}
            if not m[2]:
                save_bank_client(m[1], b["secret"].strip())
            return {"result": test_bank_link(m[1])}
        if self.path == "/api/ledger":
            return {"away": ledger_away(float(b["seconds"]))}
        return None

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    for code in BANKS:                                       # demo only: agreed with every bank before the first start
        if not bank_client(code).get("client_secret"):
            save_bank_client(code, f"example-{code.lower()}-secret")
    print("MXIP console on :8080", flush=True)
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
