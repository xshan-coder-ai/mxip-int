#!/usr/bin/env python3
"""Tier 1: the client app. "Orbit Pay", a fictional wallet app, standard library only.

It knows one address: the front gate of the middle tier (WSO2 API Manager). It does not know that a bank exists.
What it does for one payment:
    1. holds the amount in the customer's wallet
    2. gets a pass (OAuth 2.0 access token) from the gate, with its own id and secret
    3. sends the payment as JSON with a request key, and gets a tracking number back at once
    4. later receives the signed result (webhook), checks the signature, and updates the wallet

The app's id and secret stay in this server. They never reach the browser.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("PORT", "8080"))
GATE = os.environ.get("GATE_URL", "https://apim:8243/payments/v1")
TOKEN_URL = os.environ.get("TOKEN_URL", "https://apim:9443/oauth2/token")
PARTNER = os.environ.get("PARTNER_DIR", "/partner")            # id, secret and the gate's certificate
WEBHOOK_KEY = bytes.fromhex(os.environ.get("DEMO_WEBHOOK_KEY", ""))
MAX_AGE = 300                                                  # seconds: an old signature is refused
OPENING = Decimal("25000000")
CUSTOMER = "Layla"
PEOPLE = {   # what the app shows the customer: name -> account
    "NGB0012345678": "Karim Hassan", "NGB0023456789": "Noor Traders", "NGB0034567890": "Old Bazaar Shop"}
STATUS_WORDS = {"SENDING": "Sending", "PENDING": "On its way", "COMPLETED": "Paid", "FAILED": "Not paid, money returned",
                "REFUSED": "Not accepted, money returned", "UNSURE": "Checking", "TOKEN": "Has a token"}


class Unreachable(Exception):
    pass


class Gate:
    """The only outside world this app knows."""

    def context(self):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False        # the demo gate's certificate says "localhost"; only this one certificate is trusted
        ctx.load_verify_locations(os.path.join(PARTNER, "gateway-cert.pem"))
        return ctx

    def http(self, method, url, body=None, headers=None):
        req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=20, context=self.context() if url.startswith("https") else None) as r:
                return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read().decode("utf-8", "replace")
        except (OSError, ValueError) as e:
            raise Unreachable(str(e)) from e

    def token(self):
        try:
            with open(os.path.join(PARTNER, "client-credentials.json"), encoding="utf-8") as f:
                c = json.load(f)
        except (OSError, ValueError) as e:
            raise Unreachable("the middle tier has not issued this app's id and secret yet") from e
        pair = base64.b64encode(f"{c['client_id']}:{c['client_secret']}".encode()).decode()
        status, _, text = self.http("POST", TOKEN_URL, b"grant_type=client_credentials&scope=payments:write+payments:read",
                                    {"Authorization": "Basic " + pair, "Content-Type": "application/x-www-form-urlencoded"})
        if status != 200:
            raise Unreachable(f"the gate did not issue a pass (HTTP {status})")
        return json.loads(text)


def step(sid, order, title, plain, why, proof, tone="ok", tier="client", actor="Orbit Pay app"):
    return {"id": "app-" + sid, "tier": tier, "at": int(time.time() * 1000), "order": order, "actor": actor,
            "title": title, "plain": plain, "why": why, "proof": proof, "tone": tone}


def iqd(d):
    return f"{d:,} IQD"


def pretty(text):
    try:
        return json.dumps(json.loads(text), indent=2, ensure_ascii=False)
    except ValueError:
        return text


class App:
    def __init__(self, gate=None):
        self.gate, self.lock = gate or Gate(), threading.RLock()
        self.reset()

    def reset(self):
        with self.lock:
            self.balance, self.payments, self.seen, self.early = OPENING, {}, set(), {}

    # -------------------------------------------------------------- sending
    def pay(self, account, amount, double=False, stranger=False):
        try:
            value = Decimal(str(amount).replace(",", "").strip())
        except InvalidOperation:
            return None, "Enter the amount as a number."
        if account not in PEOPLE:
            return None, "Choose who to pay."
        if not value.is_finite() or value <= 0 or value != value.to_integral_value() or value > OPENING * 100:
            return None, "Enter a whole number of dinars above zero."
        with self.lock:
            if value > self.balance and not stranger:
                return None, "There is not enough money in the wallet."
            ref = f"OP-{time.strftime('%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
            p = {"ref": ref, "to": PEOPLE[account], "account": account, "amount": value.quantize(Decimal(1)), "status": "SENDING",
                 "txn": None, "receipt": None, "steps": [], "key": str(uuid.uuid4()), "at": int(time.time() * 1000),
                 "held": not stranger, "note": ""}
            self.payments[ref] = p
            if p["held"]:
                self.balance -= value
        threading.Thread(target=self._stranger if stranger else self._send, args=(p,) if stranger else (p, double),
                         daemon=True).start()
        return ref, None

    def _request(self, p):
        body = json.dumps({"op_payment_ref": p["ref"], "amount": str(p["amount"]), "currency": "IQD",
                           "creditor": {"ngb_account": p["account"]}, "purpose": "TRANSFER"})
        return body, {"Content-Type": "application/json", "Idempotency-Key": p["key"], "X-Correlation-ID": p["ref"]}

    def _send(self, p, double):
        add = p["steps"].append
        add(step("press", 0, f"{CUSTOMER} presses “Pay”" + (" twice" if double else ""),
                 f"She sends {iqd(p['amount'])} to {p['to']}. The app sets that amount aside in her wallet.",
                 "The money is on hold, not gone. If the payment fails, it comes straight back.",
                 [{"label": "What the app saved", "body": json.dumps({"reference": p["ref"], "request_key": p["key"],
                                                                      "amount": str(p["amount"]), "to": p["account"]}, indent=2)}]))
        try:
            token = self.gate.token()
            shown = token["access_token"]
            add(step("pass", 1, "The app gets a pass",
                     "It shows its own id and secret at the front gate and receives a pass that works for a limited time.",
                     "The customer's password is never shared, and a lost pass soon stops working.",
                     [{"label": "The pass (shortened)", "body": json.dumps(
                         {"access_token": shown[:18] + "…", "token_type": token.get("token_type"),
                          "expires_in_seconds": token.get("expires_in")}, indent=2, ensure_ascii=False)}]))
            body, headers = self._request(p)
            headers["Authorization"] = "Bearer " + shown
            status, got, text = self.gate.http("POST", GATE + "/", body.encode(), headers)
            sent = {"label": "What the app sent (JSON)", "body": f"POST /payments/v1/\nAuthorization: Bearer {shown[:12]}…\n"
                    f"Idempotency-Key: {p['key']}\n\n{pretty(body)}"}
            answer = {"label": "What came back", "body": f"HTTP {status}\n\n{pretty(text)}"}
            if status != 202:
                self._finish(p, "REFUSED", None)
                return add(step("receipt", 20, "The payment is not accepted",
                                f"The middle tier answered with HTTP {status}. The money is back in the wallet.",
                                "The app shows a clear message instead of leaving the customer to wonder.", [sent, answer], "bad"))
            txn = json.loads(text)["mx_txn_id"]
            add(step("receipt", 20, "The app gets a tracking number at once",
                     f"The answer is “we have it”, with number {txn}. {CUSTOMER} sees “On its way”.",
                     "It does not say “paid”, because the bank has not answered yet. The app never promises too early.",
                     [sent, answer]))
            with self.lock:
                p["txn"], early = txn, self.early.pop(txn, None)
                if p["status"] == "SENDING":
                    p["status"] = "PENDING"
            if double:
                s2, h2, t2 = self.gate.http("POST", GATE + "/", body.encode(), headers)
                same = s2 == 202 and json.loads(t2).get("mx_txn_id") == txn
                add(step("again", 21, "The second press changes nothing" if same else "The second press was treated differently",
                         f"The same request arrives again with the same request key, and gets the same tracking number, {txn}."
                         if same else f"The answer was HTTP {s2}.",
                         "Double clicks and shaky networks are normal. The key makes sure one payment stays one payment.",
                         [{"label": "The answer to the second request", "body": f"HTTP {s2}\n"
                           + (f"X-MX-Replay: {replay(h2)}\n" if replay(h2) else "") + "\n" + pretty(t2)}], "ok" if same else "bad"))
            if early:
                self._apply(p, *early)
        except (Unreachable, KeyError, ValueError) as e:
            # Not known whether the middle tier has it: keep the money on hold and say so.
            sent_already = len(p["steps"]) > 1
            if not sent_already:
                self._finish(p, "REFUSED", None)
            else:
                p["status"] = "UNSURE"
            p["note"] = str(e) if isinstance(e, Unreachable) else "unexpected answer"
            add(step("receipt", 20, "The app cannot reach the front gate",
                     "The payment is kept on hold until its status is known." if sent_already else
                     "Nothing was sent. The money is back in the wallet.",
                     "The app says what it knows and nothing more.", [{"label": "Technical reason", "body": p["note"]}], "bad"))

    def _stranger(self, p):
        """The same request from a program with no pass."""
        body, headers = self._request(p)
        p["steps"].append(step("press", 0, "A stranger tries to send a payment",
                               "Some program on the internet copies the app's request, but it has no pass.",
                               "The gate's address is public, so anyone can knock.",
                               [{"label": "What the stranger sent", "body": f"POST /payments/v1/\n(no Authorization header)\n\n{pretty(body)}"}],
                               actor="Unknown program"))
        try:
            status, _, text = self.gate.http("POST", GATE + "/", body.encode(), headers)
        except Unreachable as e:
            status, text = 0, str(e)
        ok = status == 401
        p["steps"].append(step("gate", 10, "The front gate says no" if ok else "Unexpected answer from the gate",
                               "No pass, no entry. The request stops right here." if ok else f"The answer was HTTP {status}.",
                               "The services behind the gate are never troubled by strangers.",
                               [{"label": "What the gate answered", "body": f"HTTP {status}\n\n{pretty(text)}"}],
                               "bad", tier="middle", actor="WSO2 API Manager"))
        p["status"] = "REFUSED"

    # -------------------------------------------------------------- the result
    def webhook(self, headers, raw):
        """Returns the HTTP status for the middle tier. 401: not genuine."""
        ts, sig = headers.get("X-MX-Timestamp") or "", headers.get("X-MX-Signature") or ""
        if not genuine(ts, sig, raw):
            return 401
        try:
            msg = json.loads(raw)
            txn, status = msg["mx_txn_id"], msg["status"]
        except (ValueError, KeyError, TypeError):
            return 400
        with self.lock:
            if msg.get("event_id") in self.seen:
                return 200                                  # delivered twice: say thank you, do nothing
            self.seen.add(msg.get("event_id"))
            p = next((x for x in self.payments.values() if x["txn"] == txn), None)
            if p:
                self._apply(p, msg, sig)
            else:
                self.early[txn] = (msg, sig)                 # the result was faster than the tracking number
        return 200

    def _apply(self, p, msg, sig):
        if p.get("console"):
            return self.console.sealed(p, msg, sig)
        status = msg["status"]
        if status not in ("COMPLETED", "FAILED"):
            return
        self._finish(p, status, msg.get("ngb_ref"))
        paid = status == "COMPLETED"
        p["steps"].append(step("result", 50, f"{CUSTOMER} sees “{'Paid' if paid else 'Not paid'}”",
                               (f"The result arrives. The app checks the seal, finds it genuine, and shows the bank's receipt "
                                f"{msg.get('ngb_ref')}." if paid else
                                f"The result arrives with a genuine seal. The app returns {iqd(p['amount'])} to her wallet."),
                               "She hears it only once it is certain.",
                               [{"label": "The sealed message", "body": pretty(json.dumps(msg))},
                                {"label": "The seal (HMAC-SHA256), checked by the app", "body": f"X-MX-Signature: {sig[:26]}…\ngenuine: yes"}],
                               "ok" if paid else "bad"))

    def _finish(self, p, status, receipt):
        with self.lock:
            if p["status"] in ("COMPLETED", "FAILED", "REFUSED"):
                return
            p["status"], p["receipt"] = status, receipt
            if status in ("FAILED", "REFUSED") and p["held"]:
                self.balance += p["amount"]
                p["held"] = False

    def check(self, ref):
        """The customer asks "where is my payment?": the app asks the middle tier, not the bank."""
        p = self.payments.get(ref)
        if not p or not p["txn"]:
            return None
        try:
            status, _, text = self.gate.http("GET", f"{GATE}/{p['txn']}", None,
                                             {"Authorization": "Bearer " + self.gate.token()["access_token"]})
            now = json.loads(text)
        except (Unreachable, ValueError):
            return {"message": "The middle tier did not answer. Try again in a moment."}
        if status != 200:
            return {"message": f"The middle tier answered with HTTP {status}."}
        with self.lock:
            if now["status"] in ("COMPLETED", "FAILED") and p["status"] == "PENDING":
                self._finish(p, now["status"], now.get("ngb_ref"))
        return {"message": f"The middle tier says: {STATUS_WORDS.get(now['status'], now['status']).lower()}."}

    # -------------------------------------------------------------- reading
    def state(self):
        with self.lock:
            hold = sum((p["amount"] for p in self.payments.values()
                        if p["held"] and p["status"] in ("SENDING", "PENDING", "UNSURE")), Decimal(0))
            rows = [{k: p[k] for k in ("ref", "to", "status", "txn", "receipt", "at", "note")}
                    | {"amount": f"{p['amount']:,}", "words": STATUS_WORDS[p["status"]]}
                    for p in reversed(self.payments.values()) if not p.get("console") and not any(s["actor"] == "Unknown program" for s in p["steps"])]
            return {"customer": CUSTOMER, "balance": f"{self.balance:,}", "on_hold": f"{hold:,}" if hold else None,
                    "people": [{"account": a, "name": n} for a, n in PEOPLE.items()], "payments": rows[:10]}

    def journey(self, ref):
        p = self.payments.get(ref)
        return {"ref": ref, "txn": p["txn"], "status": p["status"], "words": STATUS_WORDS[p["status"]],
                "http": p.get("http"), "steps": list(p["steps"])} if p else None


def replay(headers):
    return next((v for k, v in headers.items() if k.lower() == "x-mx-replay"), None)


def genuine(ts, sig, raw):
    if not WEBHOOK_KEY or not ts.isdigit() or abs(time.time() - int(ts)) > MAX_AGE:
        return False
    want = hmac.new(WEBHOOK_KEY, ts.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(want, s.strip()[3:]) for s in sig.split(",") if s.strip().startswith("v1="))


# ------------------------------------------------------------------ web
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    app = None

    def send(self, status, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if ctype != "font/woff2":
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():   # WSO2 MI sends chunked bodies
            parts = []
            while size := int(self.rfile.readline().split(b";")[0].strip() or b"0", 16):
                parts.append(self.rfile.read(size))
                self.rfile.readline()
            while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                pass
            return b"".join(parts)
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def do_GET(self):
        files = {"/": ("index.html", "text/html; charset=utf-8"), "/font.woff2": ("font.woff2", "font/woff2")}
        if self.path in files:
            name, ctype = files[self.path]
            with open(os.path.join(HERE, "web", name), "rb") as f:
                return self.send(200, f.read(), ctype)
        if self.path == "/api/state":
            return self.send(200, self.app.state())
        if self.path == "/api/health":
            return self.send(200, {"up": True, "has_credentials": os.path.exists(os.path.join(PARTNER, "client-credentials.json"))})
        m = re.match(r"^/api/journey/([A-Z0-9-]{4,40})$", self.path)
        j = self.app.journey(m[1]) if m else None
        return self.send(200, j) if j else self.send(404, {"error": "not found"})

    def do_POST(self):
        raw = self.body()
        if self.path == "/orbit-pay/webhooks":                 # from the middle tier; the signature is the only key that opens it
            status = self.app.webhook(self.headers, raw)
            return self.send(status, {"received": status == 200})
        origin = self.headers.get("Origin")
        if origin and origin.split("://")[-1] != self.headers.get("Host"):
            return self.send(403, {"error": "cross-site request refused"})
        if self.path == "/api/pay":
            try:
                b = json.loads(raw)
                ref, problem = self.app.pay(b.get("account"), b.get("amount"), bool(b.get("double")), bool(b.get("stranger")))
            except (ValueError, AttributeError):
                ref, problem = None, "The request could not be read."
            return self.send(202, {"ref": ref}) if ref else self.send(422, {"error": problem})
        if self.path == "/api/console/run":                     # a newly registered client: see console.py
            try:
                b = json.loads(raw)
                if not all(isinstance(b["client"][k], str) and b["client"][k] for k in ("name", "id", "secret")):
                    raise ValueError
                return self.send(202, {"ref": self.app.console.start(b)})
            except (ValueError, KeyError, TypeError):
                return self.send(422, {"error": "The client's id or secret is missing."})
        if self.path == "/api/reset":
            self.app.reset()
            return self.send(200, {"ok": True})
        m = re.match(r"^/api/payments/([A-Z0-9-]{4,40})/check$", self.path)
        out = self.app.check(m[1]) if m else None
        return self.send(200, out) if out else self.send(404, {"error": "not found"})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    if len(WEBHOOK_KEY) < 32:
        raise SystemExit("DEMO_WEBHOOK_KEY is missing: start the demo with start.sh, it creates the key")
    sys.path.insert(0, HERE)
    sys.modules["app"] = sys.modules["__main__"]
    from console import Console
    Handler.app = App()
    Handler.app.console = Console(Handler.app)
    print(f"client app on :{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
