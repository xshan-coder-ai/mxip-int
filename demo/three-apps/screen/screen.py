#!/usr/bin/env python3
"""The one screen over the apps: Orbit Pay, MXIP and the banks. Standard library only.

It holds no payment, no account and no client. It does three things:
    /api/state        what each app says about itself now; an app that is not running is simply missing
    /api/story/RUN    the path of one request, put together from the apps' own records (story.py)
    /api/case/ID      prepares one of the 48 cases with the apps' own controls (cases.py)
and it passes the buttons of each panel on to that panel's app (/api/do/orbit|mxip|NGB|EBB|CVB/...).
Demo only: no login, on this computer only.
"""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cases
import story

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("PORT", "8080"))
BANKS = {"NGB": ("Northgate Bank", "northgate", 8703), "EBB": ("Eastbridge Bank", "eastbridge", 8704), "CVB": ("Cedar Valley Bank", "cedar", 8705)}
APPS = {"Orbit Pay": os.environ.get("ORBIT_URL", "http://localhost:8701"), "MXIP": os.environ.get("MXIP_URL", "http://localhost:8702"),
        **{code: os.environ.get(f"{code}_URL", f"http://localhost:{port}") for code, (_, _, port) in BANKS.items()}}
SHORT = {"orbit": "Orbit Pay", "mxip": "MXIP", **{code: code for code in BANKS}}
NAMES = {"Orbit Pay": "Orbit Pay", "MXIP": "MXIP", **{code: b[0] for code, b in BANKS.items()}}
FILES = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript"), "/runtime.js": ("runtime.js", "text/javascript"),
         "/figtree.woff2": ("figtree.woff2", "font/woff2"), "/plexmono.woff2": ("plexmono.woff2", "font/woff2"), "/FONT-LICENSES.txt": ("FONT-LICENSES.txt", "text/plain")}
pool = ThreadPoolExecutor(16)
busy = threading.Lock()


def call(app, method, path, body=None, seconds=6):
    """(status, answer). Status 0: the app is not running."""
    req = urllib.request.Request(APPS[app] + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=seconds) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except ValueError:
            return e.code, {}
    except (OSError, ValueError):
        return 0, {}


director = cases.Director(call, time.sleep, NAMES)


def state():
    got = dict(zip(SHORT, pool.map(lambda a: call(SHORT[a], "GET", "/api/state", None, 4), SHORT)))
    got = {a: out if status == 200 else None for a, (status, out) in got.items()}
    return {"orbit": got["orbit"], "mxip": got["mxip"], "banks": {code: got[code] for code in BANKS}, "setup": director.setup,
            "bankList": [{"code": code, "name": name, "start": slug} for code, (name, slug, _) in BANKS.items()]}


def bank_of(account):
    """The same rule as MXIP's: the beginning of the account number, otherwise the first bank."""
    return next((code for code in BANKS if str(account).startswith(code)), "NGB")


def told(run_id):
    """Orbit Pay first, then MXIP, then the bank: each later record can only know more than the one before."""
    status, run = call("Orbit Pay", "GET", "/api/run/" + run_id)
    if status != 200:
        return None
    mxip = bank = code = None
    if run["txn"]:
        status, mxip = call("MXIP", "GET", "/api/payment/" + run["txn"])
        mxip = mxip if status == 200 else None
        if mxip:
            code = bank_of(mxip["creditor"])
            status, bank = call(code, "GET", "/api/journey/" + mxip["e2e_id"])
            bank = bank if status == 200 else None
    return story.tell(run, mxip, bank, NAMES.get(code)) | {"moved": bank["times_money_moved"] if bank else None, "bank": code}


def keep_set_up():
    """Sets the demo up as soon as Orbit Pay and MXIP are running, and again if one of them starts from scratch."""
    while True:
        try:
            with busy:
                orbit, mxip = call("Orbit Pay", "GET", "/api/state"), call("MXIP", "GET", "/api/state")
                if orbit[0] == 200 and mxip[0] == 200:
                    ids = {c["name"]: c["client_id"] for c in mxip[1]["clients"]}
                    mine = {c["name"]: c["id"] for c in orbit[1]["clients"]}
                    if not director.setup["ready"] or any(ids.get(n) != mine.get(n) or not mine.get(n) for n in cases.CLIENTS):
                        director.set_up()
                elif not director.setup["ready"]:
                    director.setup["text"] = "Waiting for " + " and ".join(n for n, s in (("Orbit Pay", orbit[0]), ("MXIP", mxip[0])) if s != 200) + "."
        except cases.Stuck as e:
            print(f"set up: {e}", flush=True)
            director.setup = {"ready": False, "text": f"Not ready yet: {e}"}
        except Exception as e:                                             # keep trying, whatever an app answered
            print(f"set up: {type(e).__name__}: {e}", flush=True)
        time.sleep(4)


class Handler(BaseHTTPRequestHandler):
    def send(self, status, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "max-age=86400" if ctype == "font/woff2" else "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in FILES:
            name, ctype = FILES[path]
            with open(os.path.join(HERE, "web", name), "rb") as f:
                return self.send(200, f.read(), ctype)
        if path == "/api/health":
            return self.send(200, {"up": True})
        if path == "/api/state":
            return self.send(200, state())
        if path == "/api/cases":
            return self.send(200, [{k: c[k] for k in ("id", "group", "name", "expect")} for c in cases.CASES])
        m = re.fullmatch(r"/api/story/(R[0-9A-F]{12})", path)
        out = told(m[1]) if m else None
        return self.send(200, out) if out else self.send(404, {"error": "This request is not known any more."})

    def do_POST(self):
        raw = self.rfile.read(min(300_000, int(self.headers.get("Content-Length") or 0)))
        origin = self.headers.get("Origin")
        if origin and origin.split("://")[-1] != self.headers.get("Host"):
            return self.send(403, {"error": "cross-site request refused"})
        try:
            b = json.loads(raw or b"{}")
        except ValueError:
            return self.send(422, {"error": "The request could not be read."})
        m = re.fullmatch(r"/api/case/([a-z][a-z0-9]{0,3})", self.path)
        if m and (m[1] in cases.BY_ID):
            try:
                with busy:
                    return self.send(200, director.prepare(m[1]))
            except cases.Stuck as e:
                return self.send(409, {"error": str(e)})
        m = re.fullmatch(r"/api/do/(orbit|mxip|NGB|EBB|CVB)(/api/[A-Za-z0-9/_-]{1,120})", self.path)
        if m:
            status, out = call(SHORT[m[1]], "POST", m[2], b, 90)
            return self.send(status or 503, out if status else {"error": f"{NAMES[SHORT[m[1]]]} is not running."})
        return self.send(404, {"error": "not found"})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    threading.Thread(target=keep_set_up, daemon=True).start()
    print(f"screen on :{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
