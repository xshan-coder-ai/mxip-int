#!/usr/bin/env python3
"""App 1: Orbit Pay, a fictional payment company's server, standard library only. It runs and stops on its own.

It knows one address, MXIP's gateway, and does not know that a bank exists. What it does:
    1. keeps its client id and secret, and signs in at the gateway with them (OAuth 2.0 client credentials)
    2. keeps the tokens it was given, also ended and cancelled ones, so that they can be tried
    3. sends any request it is told to send, exactly as told, with the chosen token attached
    4. asks for the final answer with the same token, and renews an ended token when it is allowed to

Every call is real. A "run" is the record of one request: what was sent, what came back, and when.
Demo only: it has no login and its tokens can be read on the demo's screen, so it listens on this computer only.
"""
import base64
import binascii
import http.client
import json
import os
import re
import ssl
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "8080"))
GATE = os.environ.get("GATE_URL", "https://gateway.mxip.example:8243")
TOKEN_URL = os.environ.get("TOKEN_URL", "https://gateway.mxip.example:9443/oauth2/token")
DATA = os.environ.get("DATA_DIR", "/data")
NOBODY = "/payments/v1/01ARZ3NDEKTSV4RRFFQ69G5FAV"      # a well-formed tracking number that does not exist: a harmless question
WRITE, READ, MADE_UP = "payments:write", "payments:read", "payments:refund"
GRANTS = {"cc": "grant_type=client_credentials", "pw": "grant_type=password&username=layla&password=guess", "odd": "grant_type=please", "no": ""}
ASK_FOR = float(os.environ.get("ASK_FOR_SECONDS", "600"))   # how long it keeps asking for a final answer
MOST_RUNS, MOST_PAYMENTS, MOST_BODY = 60, 40, 60_000


class Unreachable(Exception):
    pass


def now_ms():
    return int(time.time() * 1000)


# ------------------------------------------------------------------ calls to the gateway
class Gate:
    """The gateway's certificate is kept from the first call on. A different one is refused later (demo certificate)."""

    def __init__(self, folder):
        self.pin, self.lock = os.path.join(folder, "gateway-{}.pem"), threading.Lock()

    def context(self, host, port):
        pin = self.pin.format(port)
        with self.lock:
            if not os.path.exists(pin):
                pem = ssl.get_server_certificate((host, port), timeout=10)
                with open(pin, "w", encoding="ascii") as f:
                    f.write(pem)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False                     # it says "localhost"; only this one certificate is trusted
        ctx.load_verify_locations(pin)
        ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        return ctx

    def call(self, method, url, headers, body=None):
        """Sends exactly these headers. Returns (status, headers, text)."""
        u = urllib.parse.urlsplit(url)
        try:
            if u.scheme == "https":
                c = http.client.HTTPSConnection(u.hostname, u.port, timeout=25, context=self.context(u.hostname, u.port))
            else:
                c = http.client.HTTPConnection(u.hostname, u.port, timeout=25)
            try:
                c.putrequest(method, u.path + (f"?{u.query}" if u.query else ""), skip_accept_encoding=True)
                for k, v in headers:
                    c.putheader(k, v.encode("utf-8"))
                if body is not None:
                    c.putheader("Content-Length", str(len(body)))
                c.endheaders(body)
                r = c.getresponse()
                return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read().decode("utf-8", "replace")
            finally:
                c.close()
        except (OSError, http.client.HTTPException, ValueError) as e:
            raise Unreachable(f"{type(e).__name__}: {e}") from e


def basic(cid, secret):
    return "Basic " + base64.b64encode(f"{cid}:{secret}".encode()).decode()


def claims(token):
    """What is written inside a token. Not a check: only the gateway can check it."""
    try:
        part = token.split(".")[1]
        c = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        return c if isinstance(c, dict) else {}
    except (IndexError, ValueError, binascii.Error):
        return {}


def read_json(text):
    try:
        b = json.loads(text)
        return b if isinstance(b, dict) else {}
    except ValueError:
        return {}


class App:
    def __init__(self, gate=None, folder=DATA):
        os.makedirs(folder, exist_ok=True)
        self.file, self.gate, self.lock, self.runs = os.path.join(folder, "orbit.json"), gate or Gate(folder), threading.RLock(), {}
        try:
            with open(self.file, encoding="utf-8") as f:
                self.d = json.load(f)
        except (OSError, ValueError):
            self.d = {"clients": [], "tokens": [], "payments": [], "n": 100_000 + int(time.time() // 10) % 800_000}
        for p in self.d["payments"]:                       # a payment that was waiting when the app stopped
            if p["status"] == "PENDING":
                threading.Thread(target=self._follow, args=(None, p, self._value(p["token"])), daemon=True).start()

    def save(self):
        with self.lock:
            with open(self.file + ".part", "w", encoding="utf-8") as f:
                json.dump(self.d, f)
            os.chmod(self.file + ".part", 0o600)
            os.replace(self.file + ".part", self.file)

    def _value(self, tid):
        return next((t["value"] for t in self.d["tokens"] if t["tid"] == tid), "")

    # -------------------------------------------------------------- ids, secrets and tokens
    def keep_client(self, b):
        """MXIP registered a client and gave out its id and secret."""
        c = {k: str(b[k]).strip() for k in ("name", "id", "secret")}
        if not all(c.values()):
            raise ValueError
        with self.lock:
            old = next((x for x in self.d["clients"] if x["name"] == c["name"]), None)
            if old and old["id"] != c["id"]:               # registered anew: tokens of the old id are worthless
                self.d["tokens"] = [t for t in self.d["tokens"] if t["cid"] != old["id"]]
            self.d["clients"] = [x for x in self.d["clients"] if x["name"] != c["name"]] + [c]
            self.save()

    def _name(self, cid, scope):
        c = next((x for x in self.d["clients"] if x["id"] == cid), None)
        if c and c["name"] != "Orbit Pay":
            return c["name"] + "’s token"
        return "Current token" if WRITE in scope else "Read-only token"

    def ask_token(self, run, a):
        """One sign-in at the gateway, told as two events. Returns the token's record or None."""
        cid, secret, grant = str(a.get("id") or ""), str(a.get("secret") or ""), a.get("grant", "cc")
        scope = " ".join(([WRITE] if a.get("write", True) else []) + [READ] + ([MADE_UP] if a.get("refund") else []))
        form = "&".join(x for x in (GRANTS[grant], "scope=" + scope.replace(" ", "+")) if x)
        self.tell(run, "ask", text=f"POST /oauth2/token\nAuthorization: Basic ({cid} : secret)\n\n" + form.replace("password=guess", "password=…").replace("&", "\n&"))
        status, _, text = self.gate.call("POST", TOKEN_URL, [("Authorization", basic(cid, secret)),
                                         ("Content-Type", "application/x-www-form-urlencoded"), ("X-Correlation-ID", run["id"] if run else "setup")], form.encode())
        b = read_json(text)
        value = b.get("access_token")
        if status != 200 or not value:
            self.tell(run, "no-token", status=status, error=str(b.get("error") or ""), text=text[:600])
            return None
        got = str(b.get("scope") or claims(value).get("scope") or "")
        t = {"tid": uuid.uuid4().hex[:8], "name": self._name(cid, got), "cid": cid, "scope": got, "value": value,
             "ends": int(claims(value).get("exp") or time.time() + int(b.get("expires_in") or 0)), "cancelled": False}
        if a.get("keep_as"):
            t["name"] = a["keep_as"]
        with self.lock:
            self.d["tokens"] = ([t] + [x for x in self.d["tokens"] if x["name"] != t["name"] and x["value"] != value])[:12]
            self.save()
        self.tell(run, "token", status=status, scope=got, tid=t["tid"],
                  text=json.dumps({**b, "access_token": value[:14] + "…"}, indent=2, ensure_ascii=False))
        return t

    def cancel(self, value):
        """Asks the gateway to cancel a token, and waits until it no longer accepts it."""
        t = next((x for x in self.d["tokens"] if x["value"] == value), None)
        c = t and next((x for x in self.d["clients"] if x["id"] == t["cid"]), None)
        if not c:
            raise ValueError
        self.gate.call("POST", TOKEN_URL.replace("/token", "/revoke"), [("Authorization", basic(c["id"], c["secret"])),
                       ("Content-Type", "application/x-www-form-urlencoded")], b"token=" + value.encode())
        with self.lock:
            t["cancelled"], t["name"] = True, "Cancelled token" if c["name"] == "Orbit Pay" else t["name"]
            self.d["tokens"] = [x for x in self.d["tokens"] if x is t or x["name"] != t["name"]]
            self.save()
        return {"refused_after": self.until_refused(value)}

    def until_refused(self, value, seconds=60):
        """Asks a harmless question until the gateway stops accepting this token. Seconds waited, or None."""
        t0 = time.time()
        while time.time() - t0 < seconds:
            if self.probe(value) in (401, 403, 429):
                return round(time.time() - t0, 1)
            time.sleep(1)
        return None

    def until_accepted(self, value, seconds=60):
        t0 = time.time()
        while time.time() - t0 < seconds:
            if self.probe(value) == 404:
                return round(time.time() - t0, 1)
            time.sleep(1)
        return None

    def probe(self, value):
        return self.gate.call("GET", GATE + NOBODY, [("Authorization", "Bearer " + value)])[0]

    def use_up(self, value):
        """Asks many harmless questions quickly, until the gateway says "too many"."""
        end, sent = time.time() + 40, 0
        while time.time() < end:
            sent += 1
            if self.probe(value) == 429:
                return {"sent": sent, "limit_reached": True}
        return {"sent": sent, "limit_reached": False}

    # -------------------------------------------------------------- one run
    def tell(self, run, kind, **kw):
        if run is not None:
            with self.lock:
                run["events"].append({"at": now_ms(), "kind": kind, **kw})

    def start(self, b):
        """b: ask (sign in first), send (method, path, auth, token, headers, body, renew, again). At least one of them."""
        ask, send = b.get("ask"), b.get("send")
        if not isinstance(ask, dict) and not isinstance(send, dict):
            raise ValueError
        if isinstance(ask, dict) and ask.get("grant", "cc") not in GRANTS:
            raise ValueError
        if isinstance(send, dict):
            send = clean(send)
        run = {"id": "R" + uuid.uuid4().hex[:12].upper(), "at": now_ms(), "events": [], "done": False, "txn": None, "sent": None}
        with self.lock:
            self.runs[run["id"]] = run
            for old in sorted(self.runs.values(), key=lambda r: r["at"])[:-MOST_RUNS]:
                if old["done"]:
                    del self.runs[old["id"]]
        threading.Thread(target=self._run, args=(run, ask, send), daemon=True).start()
        return {"run": run["id"]}

    def _run(self, run, ask, send):
        try:
            t = self.ask_token(run, ask) if isinstance(ask, dict) else None
            if send and (t or not isinstance(ask, dict)):
                if t and send["token"] == "$new":
                    send["token"] = t["value"]
                self._send(run, send)
        except Unreachable as e:
            print(f"run {run['id']}: {e}", flush=True)
            self.tell(run, "unreachable", text=str(e))
        except Exception as e:                             # a run must always end, whatever came back
            print(f"run {run['id']}: {type(e).__name__}: {e}", flush=True)
            self.tell(run, "unreachable", text="Orbit Pay could not use the answer.")
        finally:
            run["done"] = True

    def _send(self, run, s, renewed=False):
        run["sent"] = {k: s[k] for k in ("method", "path", "auth", "headers", "body")}
        headers = list(s["headers"])
        token, shown = s["token"], "(no Authorization line)"
        if s["auth"] == "bearer" and token:
            headers.append(("Authorization", "Bearer " + token))
            shown = f"Authorization: Bearer {token[:12]}…{token[-4:]}" if len(token) > 24 else "Authorization: Bearer " + token
        elif s["auth"] == "basic":
            c = next((x for x in self.d["clients"] if x["name"] == "Orbit Pay"), {"id": "", "secret": ""})
            headers.append(("Authorization", basic(c["id"], c["secret"])))
            shown = "Authorization: Basic (id : secret)"
        post = s["method"] == "POST"
        self.tell(run, "send", method=s["method"], renewed=renewed, attached=s["auth"] == "bearer" and bool(token), text=f"{s['method']} {s['path']}\n{shown}"
                  + "".join(f"\n{k}: {v}" for k, v in s["headers"] if k.lower() != "content-type") + (f"\n\n{s['body']}" if post else ""))
        status, h, text = self.gate.call(s["method"], GATE + urllib.parse.quote(s["path"], safe="/%?&=:@+,;~!$'()*-._"), headers, s["body"].encode() if post else None)
        b = read_json(text)
        facts = self.facts(s, token)
        self.tell(run, "answer", method=s["method"], status=status, code=str(b.get("code") or ""), problem=str(b.get("type") or "").rsplit("/", 1)[-1],
                  detail=str(b.get("detail") or b.get("description") or b.get("message") or "")[:300], replay=h.get("x-mx-replay") == "true", token=facts, text=text[:1500])
        if status == 401 and facts["ended"] and s["renew"] and not renewed:
            t = next(x for x in self.d["tokens"] if x["value"] == token)
            c = next((x for x in self.d["clients"] if x["id"] == t["cid"]), None)
            new = c and self.ask_token(run, {"id": c["id"], "secret": c["secret"], "write": WRITE in t["scope"]})
            if new:
                return self._send(run, {**s, "token": new["value"]}, True)
        if status == 503 and s["again"]:
            end = time.time() + 60                          # a harmless question shows when the services are back
            time.sleep(max(1, min(10, int(h.get("retry-after") or 2))))
            while self.probe(token) == 503 and time.time() < end:
                time.sleep(1)
            s = {**s, "again": False}
            return self._send(run, s, renewed)              # the same request, with the same key
        if post and status == 202 and b.get("mx_txn_id"):
            run["txn"] = b["mx_txn_id"]
            if h.get("x-mx-replay") == "true":
                return None
            sent = read_json(s["body"])
            tid = next((x["tid"] for x in self.d["tokens"] if x["value"] == token), "")
            p = {"ref": str(sent.get("op_payment_ref")), "txn": b["mx_txn_id"], "amount": str(sent.get("amount")), "currency": str(sent.get("currency")),
                 "cid": facts["cid"], "token": tid, "status": "PENDING", "receipt": None, "at": now_ms()}
            with self.lock:
                self.d["payments"] = ([p] + self.d["payments"])[:MOST_PAYMENTS]
                self.save()
            self._follow(run, p, token)
        return None

    def facts(self, s, token):
        """What Orbit Pay itself knows about the token it used."""
        t = next((x for x in self.d["tokens"] if x["value"] == token), None) if s["auth"] == "bearer" else None
        c = t and next((x for x in self.d["clients"] if x["id"] == t["cid"]), None)
        return {"known": bool(t), "looks_real": bool(claims(token)), "ended": bool(t and t["ends"] <= time.time()), "cancelled": bool(t and t["cancelled"]),
                "client": c["name"] if c else None, "cid": t["cid"] if t else None, "scope": t["scope"] if t else "", "ends": t["ends"] if t else None}

    def _follow(self, run, p, token):
        """Asks for the final answer with the same token, less and less often."""
        end, wait = time.time() + ASK_FOR, 0.7
        while time.time() < end:
            time.sleep(wait)
            wait = min(3.0, wait * 1.25)
            try:
                status, _, text = self.gate.call("GET", f"{GATE}/payments/v1/{p['txn']}", [("Authorization", "Bearer " + token)])
            except Unreachable:
                continue                                    # MXIP is away: keep the payment, ask again
            now = read_json(text)
            if status == 401 and token:
                t = next((x for x in self.d["tokens"] if x["value"] == token), None)
                c = t and next((x for x in self.d["clients"] if x["id"] == t["cid"]), None)
                if c and t["ends"] <= time.time():          # the token ended while the payment waited
                    new = self.ask_token(None, {"id": c["id"], "secret": c["secret"], "write": WRITE in t["scope"]})
                    token = new["value"] if new else token
                    continue
            self.tell(run, "poll", status=status, state=now.get("status"), text=text[:1000],
                      sent=f"GET /payments/v1/{p['txn']}\nAuthorization: Bearer (the same token)")
            if now.get("status") in ("COMPLETED", "FAILED"):
                with self.lock:
                    p["status"], p["receipt"] = now["status"], now.get("ngb_ref")
                    self.save()
                return
        self.tell(run, "gave-up")

    # -------------------------------------------------------------- reading
    def state(self):
        with self.lock:
            t = time.time()
            names = {c["id"]: c["name"] for c in self.d["clients"]}
            return {"clients": self.d["clients"], "n": self.d["n"], "gateway": GATE,
                    "tokens": [{**{k: x[k] for k in ("tid", "name", "value", "scope", "ends")}, "client": names.get(x["cid"]), "cid": x["cid"],
                                "state": "cancelled" if x["cancelled"] else "ended" if x["ends"] <= t else "ok"} for x in self.d["tokens"]],
                    "payments": [{**{k: p[k] for k in ("ref", "txn", "amount", "currency", "status", "receipt", "at")}, "client": names.get(p["cid"])}
                                 for p in self.d["payments"]]}

    def next_reference(self):
        with self.lock:
            self.d["n"] += 1
            self.save()
            return {"ref": f"PAY-{self.d['n']}", "key": str(uuid.uuid4())}


def clean(s):
    """Any request may be sent, but only to the gateway, and only as one well-formed HTTP request."""
    method, path, body = s["method"], str(s["path"]).strip(), str(s.get("body") or "")
    if method not in ("GET", "POST") or not path.startswith("/") or path.startswith("//") or re.search(r"[\s\x00-\x1f\x7f]", path) or len(path) > 500:
        raise ValueError
    if len(body) > MOST_BODY or s.get("auth") not in ("bearer", "basic", "none"):
        raise ValueError
    headers = []
    for h in s.get("headers") or []:
        k, v = str(h["k"]).strip(), str(h["v"]).strip()
        if not re.fullmatch(r"[A-Za-z0-9-]{1,60}", k) or re.search(r"[\x00-\x1f\x7f]", v) or len(v) > 500 or k.lower() in ("host", "content-length", "transfer-encoding", "connection", "authorization"):
            raise ValueError
        headers.append((k, v))
    token = str(s.get("token") or "").strip()
    if re.search(r"[\s\x00-\x1f\x7f]", token) or len(token) > 8000:
        raise ValueError
    return {"method": method, "path": path, "auth": s["auth"], "token": token, "headers": headers, "body": body,
            "renew": s.get("renew") is True, "again": s.get("again") is True}


# ------------------------------------------------------------------ web
class Handler(BaseHTTPRequestHandler):
    app = None

    def send(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():   # WSO2 MI sends chunked bodies
            while size := int(self.rfile.readline().split(b";")[0].strip() or b"0", 16):
                self.rfile.read(size)
                self.rfile.readline()
            while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                pass
            return b""
        return self.rfile.read(min(200_000, int(self.headers.get("Content-Length") or 0)))

    def do_GET(self):
        if self.path == "/api/state":
            return self.send(200, self.app.state())
        if self.path in ("/", "/api/health"):
            return self.send(200, {"app": "Orbit Pay", "up": True})
        m = re.fullmatch(r"/api/run/(R[0-9A-F]{12})", self.path)
        run = m and self.app.runs.get(m[1])
        return self.send(200, run) if run else self.send(404, {"error": "not found"})

    def do_POST(self):
        raw = self.body()
        if self.path == "/notices":                # MXIP's signed notice that a result is ready. Orbit Pay does not rely on it:
            return self.send(200, {"ok": True})    # it asks the gateway itself, with its token
        origin = self.headers.get("Origin")
        if origin and origin.split("://")[-1] != self.headers.get("Host"):
            return self.send(403, {"error": "cross-site request refused"})
        a = self.app
        try:
            b = json.loads(raw or b"{}")
            work = {"/api/run": lambda: a.start(b), "/api/client": lambda: a.keep_client(b) or {"ok": True},
                    "/api/token": lambda: {"tid": (a.ask_token(None, b) or {}).get("tid")}, "/api/cancel": lambda: a.cancel(b["token"]),
                    "/api/until-refused": lambda: {"after": a.until_refused(b["token"])}, "/api/until-accepted": lambda: {"after": a.until_accepted(b["token"])},
                    "/api/use-up": lambda: a.use_up(b["token"]), "/api/next": a.next_reference}.get(self.path)
            return self.send(200, work()) if work else self.send(404, {"error": "not found"})
        except (ValueError, KeyError, TypeError, AttributeError):
            return self.send(422, {"error": "Orbit Pay could not use this request."})
        except Unreachable as e:
            print(f"{self.path}: {e}", flush=True)
            return self.send(502, {"error": "MXIP’s gateway does not answer."})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    Handler.app = App()
    print(f"Orbit Pay on :{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
