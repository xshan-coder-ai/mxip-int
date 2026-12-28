#!/usr/bin/env python3
"""Orbit Pay: a fictional payment company's client app for MXIP. One process, standard library only, hosted on its own.

It knows MXIP by two addresses (gateway and token service) and MXIP knows it by one (the webhook). Everything it needs
comes from its own settings (.env.example); it reads nothing from the MXIP stack.

What it guarantees:
  * the client secret, the webhook key and whole tokens never leave this process (the browser sees masked text)
  * a payment and its request key are on disk before the first byte is sent, so a repeat can never pay twice
  * a webhook changes a payment only if its signature is genuine, its event is new and its sequence is higher
  * nothing under /api works without signing in; POSTs also need this app's own Origin

The signature check is MXIP's own reference receiver, mocks/orbitpay/orbitpay_mock.py, copied unchanged into the image.
TLS towards browsers and MXIP's webhooks is the job of the host's reverse proxy (README.md).
"""
import base64
import collections
import hmac
import http.client
import importlib.util
import json
import os
import re
import secrets
import socket
import sqlite3
import ssl
import sys
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ULID = re.compile(r"[0-7][0-9A-HJKMNP-TV-Z]{25}")
PERMIT = re.compile(r"[A-Za-z0-9-]{4,64}")
UUID = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
WRITE, READ, PERMITS = "payments:write", "payments:read", "permits:read"
CASES = ("none", "cancelled", "read", "twice", "reuse")     # "refuse" and "slow" are only special amounts
NOBODY = "01ARZ3NDEKTSV4RRFFQ69G5FAV"                       # well formed, never a payment: a harmless question
PAYEES = {"NGB0012345678": "Karim Hassan", "NGB0023456789": "Noor Traders", "NGB0045678901": "Dilan Yusuf",
          "NGB0034567890": "Old Bazaar Shop"}
STATUSES = ("PENDING", "COMPLETED", "FAILED", "REVERSING", "REVERSED")
SESSION_SECONDS, SIGN_INS_PER_MINUTE, MOST_BODY = 8 * 3600, 10, 64_000


class Unreachable(Exception):
    """No usable answer: the request may or may not have arrived."""


class Problem(Exception):
    def __init__(self, status, text):
        super().__init__(text)
        self.status = status


# ------------------------------------------------------------------ settings
class Settings:
    def __init__(self, env):
        self.problems = []

        def text(name, default=None):
            """NAME, or the content of the file named by NAME_FILE (a mounted secret)."""
            path = env.get(name + "_FILE", "").strip()
            if path:
                try:
                    with open(path, encoding="utf-8") as f:
                        return f.read().strip()
                except OSError as e:
                    self.problems.append(f"{name}_FILE cannot be read: {e.strerror}")
                    return ""
            v = env.get(name, "").strip()
            if not v and default is None:
                self.problems.append(f"{name} is not set")
            return v or default or ""

        self.gateway, self.token_url = text("GATEWAY_URL").rstrip("/"), text("TOKEN_URL")
        self.client_id, self.client_secret = text("CLIENT_ID"), text("CLIENT_SECRET")
        self.webhook_keys, self.password = text("WEBHOOK_KEYS"), text("APP_PASSWORD")
        self.public_url = text("PUBLIC_URL").rstrip("/").lower()
        self.scopes = text("SCOPES", "").split()            # empty: this MXIP does not enforce permissions
        self.permit_account = text("PERMIT_ACCOUNT", "NGB0012345678")
        self.ca_file, self.tls_name = text("CA_CERT", ""), text("TLS_NAME", "")
        self.cert_file, self.key_file = text("CLIENT_CERT", ""), text("CLIENT_KEY", "")
        self.data, self.port = text("DATA_DIR", "/data"), text("PORT", "8080")
        self.receipts = text("WEBHOOK_RECEIPTS", "off") == "on"

        for name, url in (("GATEWAY_URL", self.gateway), ("TOKEN_URL", self.token_url)):
            if url and urllib.parse.urlsplit(url).scheme != "https":
                self.problems.append(f"{name} must begin with https://")
        p = urllib.parse.urlsplit(self.public_url)
        if self.public_url and (not p.hostname or p.path or p.scheme not in ("https", "http")
                                or (p.scheme == "http" and p.hostname not in ("localhost", "127.0.0.1"))):
            self.problems.append("PUBLIC_URL must be https://host[:port] (http only for localhost), without a path")
        if self.password and len(self.password) < 12:
            self.problems.append("APP_PASSWORD needs at least 12 characters")
        if self.webhook_keys and not all(re.fullmatch(r"([0-9a-fA-F]{2}){16,}", k.strip()) for k in self.webhook_keys.split(",")):
            self.problems.append("WEBHOOK_KEYS must be hex keys of at least 32 digits, separated by commas")
        if bool(self.cert_file) != bool(self.key_file):
            self.problems.append("CLIENT_CERT and CLIENT_KEY go together")
        if not self.port.isdigit():
            self.problems.append("PORT must be a number")

    def tls(self):
        ctx = ssl.create_default_context(cafile=self.ca_file or None)      # always checks the chain and the name
        if self.cert_file:
            ctx.load_cert_chain(self.cert_file, self.key_file)
        return ctx


def load_verify(keys):
    """verify() from MXIP's reference receiver. It reads its keys from the environment when it is loaded."""
    for path in (os.path.join(HERE, "orbitpay_mock.py"),                                    # in the image
                 os.path.join(HERE, "..", "..", "mocks", "orbitpay", "orbitpay_mock.py")):  # in the repository
        if os.path.isfile(path):
            before = os.environ.get("WEBHOOK_KEYS")
            os.environ["WEBHOOK_KEYS"] = keys
            try:
                spec = importlib.util.spec_from_file_location("orbitpay_mock", path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
            finally:
                if before is None:
                    del os.environ["WEBHOOK_KEYS"]
                else:
                    os.environ["WEBHOOK_KEYS"] = before
            return module.verify
    raise FileNotFoundError("orbitpay_mock.py")


# ------------------------------------------------------------------ calls to MXIP
class NamedConnection(http.client.HTTPSConnection):
    """TLS_NAME: the name the certificate must carry when it is not the host we connect to (a tunnel, the lab)."""

    def __init__(self, host, port, name, context, timeout):
        super().__init__(host, port, timeout=timeout, context=context)
        self._name, self._ctx = name or host, context

    def connect(self):
        sock = socket.create_connection((self.host, self.port), self.timeout)
        try:
            self.sock = self._ctx.wrap_socket(sock, server_hostname=self._name)
        except BaseException:
            sock.close()
            raise


class Gateway:
    def __init__(self, s):
        self.name, self.ctx = s.tls_name, s.tls()

    def call(self, method, url, headers, body=None, timeout=25):
        """(status, lower-case headers, text). Never follows a redirect, never repeats by itself."""
        u = urllib.parse.urlsplit(url)
        c = NamedConnection(u.hostname, u.port or 443, self.name, self.ctx, timeout)
        try:
            c.request(method, u.path + (f"?{u.query}" if u.query else ""), body=body, headers=headers)
            r = c.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read(1_000_000).decode("utf-8", "replace")
        except (OSError, http.client.HTTPException) as e:
            raise Unreachable(f"{type(e).__name__}: {e}") from e
        finally:
            c.close()


def read_json(text):
    try:
        b = json.loads(text)
        return b if isinstance(b, dict) else {}
    except ValueError:
        return {}


def mask(token):
    return f"{token[:10]}…{token[-4:]}" if len(token) > 24 else "(short token)" if token else "(none)"


def pretty(text):
    b = read_json(text)
    return json.dumps(b, indent=2, ensure_ascii=False) if b else text[:1500]


# ------------------------------------------------------------------ storage
class Store:
    SCHEMA = """
    CREATE TABLE IF NOT EXISTS run (
      id TEXT PRIMARY KEY, key TEXT NOT NULL, ref TEXT NOT NULL, account TEXT NOT NULL, amount TEXT NOT NULL,
      currency TEXT NOT NULL, body TEXT NOT NULL, status TEXT NOT NULL, txn TEXT, receipt TEXT,
      sequence INTEGER NOT NULL DEFAULT 0, created INTEGER NOT NULL, events TEXT NOT NULL DEFAULT '[]');
    CREATE INDEX IF NOT EXISTS run_key ON run (key);
    CREATE INDEX IF NOT EXISTS run_txn ON run (txn);
    CREATE TABLE IF NOT EXISTS news (event_id TEXT PRIMARY KEY, ref TEXT, txn TEXT, status TEXT, sequence INTEGER, at INTEGER);
    CREATE TABLE IF NOT EXISTS counter (n INTEGER NOT NULL);"""

    def __init__(self, folder):
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "orbit-pay.db")
        self.lock, self.db = threading.RLock(), sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        os.chmod(path, 0o600)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA synchronous = FULL")        # a saved request key survives a power cut
        self.db.executescript(self.SCHEMA)
        if not self.all("SELECT n FROM counter"):           # a lost volume must not reuse old references
            self.do("INSERT INTO counter VALUES (?)", 100_000 + secrets.randbelow(800_000))

    def do(self, sql, *args):
        with self.lock:
            return self.db.execute(sql, args).rowcount

    def all(self, sql, *args):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def one(self, sql, *args):
        return next(iter(self.all(sql, *args)), None)

    def tell(self, rid, kind, **facts):
        with self.lock:
            events = json.loads(self.one("SELECT events FROM run WHERE id = ?", rid)["events"])
            events.append({"at": int(time.time() * 1000), "kind": kind, **facts})
            self.do("UPDATE run SET events = ? WHERE id = ?", json.dumps(events[-40:]), rid)


# ------------------------------------------------------------------ the app
class App:
    def __init__(self, settings, gateway=None, verify=None):
        self.s, self.gate = settings, gateway or Gateway(settings)
        self.verify = verify or load_verify(settings.webhook_keys)
        self.store, self.lock = Store(settings.data), threading.RLock()
        self.getting = threading.Lock()                      # one sign-in at a time; reading the state never waits for it
        self.sending = set()                                 # run ids with a request on its way
        self.receipts = []                                   # every webhook call, for the invariant checker (CI only)
        self.token = {"value": "", "ends": 0, "scopes": [], "state": "none", "why": ""}

    # -------------------------------------------------------------- tokens
    def sign_in(self, scopes=None):
        """Client credentials. Returns a token record; raises Problem with a plain reason."""
        form = {"grant_type": "client_credentials"}
        if self.s.scopes:
            form["scope"] = " ".join(scopes if scopes is not None else self.s.scopes)
        try:
            status, _, text = self.gate.call("POST", self.s.token_url, {**self._basic(),
                "Content-Type": "application/x-www-form-urlencoded"}, urllib.parse.urlencode(form).encode())
        except Unreachable as e:
            print(f"token service: {e}", flush=True)
            raise Problem(502, "MXIP’s token service does not answer.") from e
        b = read_json(text)
        if status != 200 or not b.get("access_token"):
            raise Problem(502, "MXIP did not accept our id and secret." if b.get("error") == "invalid_client"
                          else f"MXIP did not give us a token (HTTP {status}).")
        return {"value": b["access_token"], "ends": time.time() + int(b.get("expires_in") or 0),
                "scopes": str(b.get("scope") or "").split(), "state": "ok", "why": ""}

    def _basic(self):
        pair = f"{self.s.client_id}:{self.s.client_secret}".encode()
        return {"Authorization": "Basic " + base64.b64encode(pair).decode()}

    def new_token(self, scopes=None):
        if scopes is not None and not set(scopes) <= set(self.s.scopes):
            raise Problem(422, "Unknown permission.")
        try:
            t = self.sign_in(scopes)
        except Problem as e:
            with self.lock:
                self.token = {"value": "", "ends": 0, "scopes": [], "state": "none", "why": str(e)}
            raise
        with self.lock:
            self.token = t

    def current(self):
        """The token to send now. Gets one only when there is none yet or ours ran out by itself."""
        with self.getting:
            t = self.token
            if t["state"] == "none" or (t["state"] == "ok" and t["ends"] - 30 < time.time()):
                self.new_token(t["scopes"] if self.s.scopes and t["scopes"] else None)
            return self.token["value"]

    def use_typed(self, value):
        value = str(value).strip()
        if len(value) > 8000 or re.search(r"[^\x21-\x7e]", value):
            raise Problem(422, "A token is one line without spaces.")
        with self.lock:
            self.token = {"value": value, "ends": 0, "scopes": [], "state": "typed" if value else "removed", "why": ""}

    def cancel_token(self):
        """Cancels our token at MXIP and waits until the gateway refuses it."""
        value = self.current()
        self.gate.call("POST", self.s.token_url.rsplit("/", 1)[0] + "/revoke", {**self._basic(),
                       "Content-Type": "application/x-www-form-urlencoded"}, urllib.parse.urlencode({"token": value}).encode())
        end = time.time() + 60
        while time.time() < end:
            if self.gate.call("GET", f"{self.s.gateway}/payments/v1/{NOBODY}", {"Authorization": "Bearer " + value})[0] == 401:
                break
            time.sleep(1)
        with self.lock:
            if self.token["value"] == value:
                self.token = {**self.token, "state": "cancelled"}

    # -------------------------------------------------------------- paying
    def draft(self):
        with self.store.lock:
            self.store.do("UPDATE counter SET n = n + 1")
            return {"ref": f"PAY-{self.store.one('SELECT n FROM counter')['n']}", "key": str(uuid.uuid4())}

    def pay(self, b):
        """Saves the request and its key, then sends it in the background. The body goes out exactly as it came in."""
        body, key, case = str(b["body"]), str(b["key"]).strip(), b.get("case", "none")
        if len(body) > MOST_BODY or len(key) > 100 or re.search(r"[^\x20-\x7e]", key) or case not in CASES:
            raise Problem(422, "This request cannot be sent.")
        if case == "read" and READ not in self.s.scopes:
            raise Problem(422, "This MXIP does not check permissions.")
        with self.store.lock:
            if case == "reuse":
                last = self.store.one("SELECT key FROM run WHERE txn IS NOT NULL AND body <> ? ORDER BY created DESC", body)
                if not last:
                    raise Problem(422, "Make one payment first, so there is a key to reuse.")
                key = last["key"]
            run = self.store.one("SELECT * FROM run WHERE key = ? AND body = ? AND status = 'NEW'", key, body)
            if run and run["id"] in self.sending:
                raise Problem(409, "This payment is already on its way.")
            if not run:
                o = read_json(body)
                to = o.get("creditor") if isinstance(o.get("creditor"), dict) else {}
                run = {"id": uuid.uuid4().hex}
                self.store.do("INSERT INTO run (id, key, ref, account, amount, currency, body, status, created) VALUES (?,?,?,?,?,?,?,'NEW',?)",
                              run["id"], key, str(o.get("op_payment_ref") or "")[:80], str(to.get("ngb_account") or "")[:40],
                              str(o.get("amount") or "")[:40], str(o.get("currency") or "")[:10], body, int(time.time() * 1000))
            self.sending.add(run["id"])
        threading.Thread(target=self._send, args=(run["id"], key, body, case), daemon=True).start()
        return {"run": run["id"], "key": key}

    def again(self, rid):
        """An unanswered payment, sent again with its own key and its own words."""
        r = self.store.one("SELECT * FROM run WHERE id = ? AND status = 'NEW'", str(rid))
        if not r:
            raise Problem(409, "This payment already has an answer.")
        return self.pay({"body": r["body"], "key": r["key"]})

    def _send(self, rid, key, body, case):
        # An earlier attempt with this key may have arrived. Then only MXIP's own answer to the key (202 or 422) settles
        # it: a refusal at the door says nothing about the first attempt, and calling it "refused" would invite paying twice.
        before = any(e["kind"] == "sent" for e in json.loads(self.store.one("SELECT events FROM run WHERE id = ?", rid)["events"]))
        try:
            if case == "cancelled":
                self.cancel_token()
            token = self.sign_in([READ])["value"] if case == "read" else self.current()
            status = self._post(rid, key, body, token, before)
            if case == "twice" and status == 202:
                self._post(rid, key, body, token, True)
        except Problem as e:
            self.store.tell(rid, "no-token", raw=str(e), open=before)
            if not before:
                self.store.do("UPDATE run SET status = 'REFUSED' WHERE id = ? AND status = 'NEW'", rid)
        except Unreachable as e:
            print(f"run {rid}: {e}", flush=True)
            self.store.tell(rid, "unsure", status=0, raw="No answer from MXIP.")
        except Exception as e:                               # a run always ends; the key is kept
            print(f"run {rid}: {type(e).__name__}: {e}", flush=True)
            self.store.tell(rid, "unsure", status=0, raw="Orbit Pay could not use the answer.")
        finally:
            with self.store.lock:
                self.sending.discard(rid)

    def _post(self, rid, key, body, token, before):
        headers = {"Content-Type": "application/json", "Idempotency-Key": key, "X-Correlation-ID": rid}
        shown = f"POST /payments/v1/\nAuthorization: {'Bearer ' + mask(token) if token else '(none)'}\nIdempotency-Key: {key}\n\n{body}"
        if token:
            headers["Authorization"] = "Bearer " + token
        self.store.tell(rid, "sent", raw=shown)
        status, h, text = self.gate.call("POST", self.s.gateway + "/payments/v1/", headers, body.encode())
        b = read_json(text)
        reason = str(b.get("type") or "").rstrip("/").rsplit("/", 1)[-1] or str(b.get("code") or "")
        raw = f"{status} {http.client.responses.get(status, '')}".strip()
        replay = h.get("x-mx-replay") == "true"
        raw += ("\nX-MX-Replay: true" if replay else "") + "\n\n" + pretty(text)
        if status == 202 and ULID.fullmatch(str(b.get("mx_txn_id") or "")):
            with self.store.lock:
                other = self.store.one("SELECT id FROM run WHERE txn = ? AND id <> ?", b["mx_txn_id"], rid)
                if other:                                    # an old key and body: the payment we already have
                    self.store.do("UPDATE run SET status = 'REPLAY' WHERE id = ?", rid)
                else:                                        # its webhook may have been faster than this answer
                    self.store.do("UPDATE run SET txn = ?, status = CASE WHEN status = 'NEW' THEN 'PENDING' ELSE status END WHERE id = ?",
                                  b["mx_txn_id"], rid)
                self.store.tell(rid, "replay" if replay else "accepted", status=status, raw=raw)
        elif status in (500, 502, 503, 504) or (status == 409 and reason == "in-flight") or status == 429 or status == 202:
            self.store.tell(rid, "unsure", status=status, reason=reason, raw=raw)
        else:
            still_open = before and status != 422
            self.store.tell(rid, "refused", status=status, reason=reason, raw=raw, open=still_open,
                            detail=str(b.get("detail") or b.get("description") or b.get("message") or "")[:300])
            if not still_open:
                self.store.do("UPDATE run SET status = 'REFUSED' WHERE id = ? AND status = 'NEW'", rid)
        return status

    def quote(self, permit):
        permit = str(permit).strip()
        if not PERMIT.fullmatch(permit):
            raise Problem(422, "A permit number has 4 to 64 letters, digits or dashes.")
        try:
            status, _, text = self.gate.call("GET", f"{self.s.gateway}/permits/v1/{permit}/fee", {"Authorization": "Bearer " + self.current()})
        except Unreachable as e:
            print(f"quote: {e}", flush=True)
            raise Problem(502, "MXIP does not answer.") from e
        b = read_json(text)
        if status == 200 and all(b.get(k) for k in ("quote_id", "amount", "currency", "expires_at")):
            return {**{k: str(b[k]) for k in ("quote_id", "amount", "currency", "expires_at")}, "account": self.s.permit_account}
        raise Problem(502 if status >= 500 else 409, {
            401: "MXIP did not accept our token.", 403: "Our token may not look up permit fees.", 404: "The registry does not know this permit.",
            409: "Somebody is already paying this fee.", 503: "The permit registry is closed or busy. Try again later."}.get(status, f"No fee (HTTP {status})."))

    def ask(self, rid):
        """Where is it now? The answer also repairs a webhook that never arrived."""
        r = self.store.one("SELECT * FROM run WHERE id = ? AND txn IS NOT NULL", str(rid))
        if not r:
            raise Problem(404, "This payment has no tracking number yet.")
        try:
            status, _, text = self.gate.call("GET", f"{self.s.gateway}/payments/v1/{r['txn']}", {"Authorization": "Bearer " + self.current()})
        except Unreachable as e:
            raise Problem(502, "MXIP does not answer.") from e
        b = read_json(text)
        if status == 200 and b.get("status") in STATUSES and b.get("mx_txn_id") == r["txn"]:
            with self.store.lock:                            # no sequence here: a webhook that arrived meanwhile wins
                changed = self.store.do("UPDATE run SET status = ?, receipt = coalesce(?, receipt) WHERE id = ? AND sequence = ? AND status <> ?",
                                        b["status"], b.get("ngb_ref"), r["id"], r["sequence"], b["status"])
                if changed and b["status"] != "PENDING":
                    self.store.tell(r["id"], "final", state=b["status"], receipt=b.get("ngb_ref"), by="asking", raw=f"{status} OK\n\n{pretty(text)}")
        return {"raw": f"GET /payments/v1/{r['txn']}\n{status} {http.client.responses.get(status, '')}\n\n{pretty(text)}"}

    # -------------------------------------------------------------- news from MXIP
    def webhook(self, headers, raw):
        try:
            ok, reason = self.verify(headers.get("X-MX-Timestamp"), headers.get("X-MX-Signature"), raw)
        except (TypeError, ValueError):                      # a header that is not plain text
            ok, reason = False, "bad-signature"
        b = read_json(raw.decode("utf-8", "replace")) if ok else {}
        event, seq, state = str(b.get("event_id") or ""), b.get("sequence"), b.get("status")
        if ok and not (event and isinstance(seq, int) and state in STATUSES and ULID.fullmatch(str(b.get("mx_txn_id") or ""))):
            ok, reason = False, "invalid-content"
        if ok:
            with self.store.lock:
                self.store.db.execute("BEGIN IMMEDIATE")
                try:
                    reason = self._apply(b, event, seq, state, raw)
                    self.store.db.execute("COMMIT")
                except BaseException:
                    self.store.db.execute("ROLLBACK")
                    raise
        if self.s.receipts:
            with self.lock:
                self.receipts.append({"received_ms": int(time.time() * 1000), "status": 200 if ok else 401, "signature_ok": ok, "reason": reason,
                                      "event_id": headers.get("X-MX-Event-Id") or event, "sequence": seq, "mx_txn_id": b.get("mx_txn_id"), "payment_status": state,
                                      "body_event_id_matches_header": event == headers.get("X-MX-Event-Id") if ok else None})
        if not ok:
            print(f"webhook refused: {reason}", flush=True)
        return ok

    def _apply(self, b, event, seq, state, raw):
        txn, ref = b["mx_txn_id"], str(b.get("op_payment_ref") or "")
        if not self.store.do("INSERT OR IGNORE INTO news VALUES (?,?,?,?,?,?)", event, ref, txn, state, seq, int(time.time() * 1000)):
            return "duplicate"
        run = self.store.one("SELECT * FROM run WHERE txn = ?", txn) or \
            self.store.one("SELECT * FROM run WHERE ref = ? AND txn IS NULL AND status = 'NEW'", ref)
        if not run:
            return "unknown-payment"
        if seq <= run["sequence"]:
            return "older"
        self.store.do("UPDATE run SET txn = ?, status = ?, sequence = ?, receipt = coalesce(?, receipt) WHERE id = ?",
                      txn, state, seq, b.get("ngb_ref"), run["id"])
        self.store.tell(run["id"], "final", state=state, receipt=b.get("ngb_ref"), by="webhook",
                        raw="POST /orbit-pay/webhooks\nX-MX-Signature: (genuine)\n\n" + pretty(raw.decode("utf-8", "replace")))
        return "ok"

    # -------------------------------------------------------------- what the page sees
    def state(self):
        with self.lock:
            t = dict(self.token)
        if t["state"] == "ok" and t["ends"] <= time.time():
            t["state"] = "ended"
        runs = self.store.all("SELECT id, key, ref, account, amount, currency, body, status, txn, receipt, created, events FROM run ORDER BY created DESC LIMIT 60")
        for r in runs:
            fee = read_json(r["body"]).get("purpose") == "PERMIT_FEE"
            r["events"], r["sending"] = json.loads(r["events"]), r["id"] in self.sending
            r["to"] = "Civic Permits Registry" if fee else PAYEES.get(r["account"])
        return {"token": {"state": t["state"], "ends": int(t["ends"] * 1000), "scopes": t["scopes"], "why": t["why"], "shown": mask(t["value"])},
                "scopes": self.s.scopes, "client_id": self.s.client_id, "gateway": self.s.gateway, "payees": PAYEES, "runs": runs,
                "webhook": self.s.public_url + "/orbit-pay/webhooks", "now": int(time.time() * 1000),
                "news": self.store.all("SELECT ref, status, at FROM news ORDER BY at DESC LIMIT 8")}


# ------------------------------------------------------------------ web
FILES = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"),
         "/style.css": ("style.css", "text/css; charset=utf-8"), "/figtree.woff2": ("figtree.woff2", "font/woff2"),
         "/plexmono.woff2": ("plexmono.woff2", "font/woff2")}


class Handler(BaseHTTPRequestHandler):
    app, server_version, sys_version, protocol_version = None, "OrbitPay", "", "HTTP/1.1"
    sessions, tries, guard = {}, collections.deque(), threading.Lock()
    timeout = 60

    def reply(self, status, data, kind="application/json", extra=()):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(data))), ("X-Content-Type-Options", "nosniff"),
                     ("Referrer-Policy", "no-referrer"), ("Cache-Control", "no-store"),
                     ("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"), *extra):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def signed_in(self):
        m = re.search(r"(?:^|;\s*)orbit_session=([A-Za-z0-9_-]{43})(?:;|$)", self.headers.get("Cookie") or "")
        with self.guard:
            return bool(m) and self.sessions.get(m[1], 0) > time.time()

    def read_body(self):
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():       # WSO2 MI sends chunked bodies
            out = b""
            while size := int(self.rfile.readline(100).split(b";")[0].strip() or b"0", 16):
                if size < 0 or len(out) + size > MOST_BODY * 2:
                    raise ValueError
                out += self.rfile.read(size)
                self.rfile.readline(100)
            while self.rfile.readline(1000) not in (b"\r\n", b"\n", b""):
                pass
            return out
        size = int(self.headers.get("Content-Length") or 0)
        if not 0 <= size <= MOST_BODY * 2:
            raise ValueError
        return self.rfile.read(size)

    def do_GET(self):
        if self.path in FILES:                                                       # the page holds no data by itself
            name, kind = FILES[self.path]
            with open(os.path.join(HERE, "web", name), "rb") as f:
                return self.reply(200, f.read(), kind)
        if self.path == "/health":
            return self.reply(200, {"up": True})
        if self.path == "/__admin/webhooks" and self.app.s.receipts:
            with self.app.lock:
                return self.reply(200, {"attempts": list(self.app.receipts)})
        if self.path == "/api/state":
            return self.reply(200, self.app.state()) if self.signed_in() else self.reply(401, {"error": "Please sign in."})
        return self.reply(404, {"error": "Not found."})

    def do_POST(self):
        try:
            raw = self.read_body()
        except ValueError:
            self.close_connection = True
            return self.reply(413, {"error": "Too long."})
        if self.path == "/orbit-pay/webhooks":
            ok = self.app.webhook(self.headers, raw)
            return self.reply(200 if ok else 401, {"received": ok})
        if (self.headers.get("Origin") or "").lower() != self.app.s.public_url:
            return self.reply(403, {"error": "This page is not allowed to do that."})
        a = self.app
        try:
            b = json.loads(raw or b"{}")
            if not isinstance(b, dict):
                raise ValueError
            if self.path == "/api/sign-in":
                return self.sign_in(b)
            if not self.signed_in():
                return self.reply(401, {"error": "Please sign in."})
            work = {"/api/draft": a.draft, "/api/pay": lambda: a.pay(b), "/api/again": lambda: a.again(b["run"]), "/api/ask": lambda: a.ask(b["run"]),
                    "/api/quote": lambda: a.quote(b["permit"]), "/api/token": lambda: a.new_token(b.get("scopes")),
                    "/api/token/typed": lambda: a.use_typed(b["token"]), "/api/sign-out": self.sign_out}.get(self.path)
            return self.reply(200, work() or {"ok": True}) if work else self.reply(404, {"error": "Not found."})
        except Problem as e:
            return self.reply(e.status, {"error": str(e)})
        except (ValueError, KeyError, TypeError):
            return self.reply(422, {"error": "This request could not be used."})

    def sign_in(self, b):
        now = time.time()
        with self.guard:
            while self.tries and self.tries[0] < now - 60:
                self.tries.popleft()
            if len(self.tries) >= SIGN_INS_PER_MINUTE:
                return self.reply(429, {"error": "Too many tries. Wait a minute."})
            if not hmac.compare_digest(str(b.get("password") or "").encode(), self.app.s.password.encode()):
                self.tries.append(now)
                return self.reply(401, {"error": "That is not the password."})
            for k in [k for k, end in self.sessions.items() if end <= now]:
                del self.sessions[k]
            sid = secrets.token_urlsafe(32)
            self.sessions[sid] = now + SESSION_SECONDS
        secure = "; Secure" if self.app.s.public_url.startswith("https:") else ""
        return self.reply(200, {"ok": True}, extra=[("Set-Cookie", f"orbit_session={sid}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_SECONDS}{secure}")])

    def sign_out(self):
        with self.guard:
            self.sessions.pop((self.headers.get("Cookie") or "").split("orbit_session=")[-1].split(";")[0], None)

    def log_message(self, *a):
        pass


def main():
    s = Settings(os.environ)
    verify = None
    if not s.problems:
        try:
            verify, _ = load_verify(s.webhook_keys), s.tls()
        except (OSError, ValueError) as e:
            s.problems.append(f"a file could not be used: {e}")
    if s.problems:
        print("Orbit Pay cannot start:\n" + "\n".join("  - " + p for p in s.problems), file=sys.stderr)
        return 2
    Handler.app = App(s, verify=verify)
    print(f"Orbit Pay on :{s.port} for {s.public_url}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", int(s.port)), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
