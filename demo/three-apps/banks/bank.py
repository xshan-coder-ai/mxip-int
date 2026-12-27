#!/usr/bin/env python3
"""App 3: a small, fictional core bank. Standard library only.

The same program runs once for each bank: Northgate, Eastbridge and Cedar Valley. Each has its own name, code, accounts, books,
partner secret and tokens, knows nothing about the others, and runs and stops on its own.

It knows one partner, the MXIP middleware, and nothing about the client app. What it does for a partner:
    POST /oauth2/token                   OAuth 2.0 client credentials: the partner's id and secret, for a 15-minute token
    POST /CoreBank/TransferService       SOAP 1.2, with that token: SubmitTransfer, GetTransferStatus
        (contract: the one integration/mi's NgbSubmitSeq and NgbInquirySeq speak)

Checks, in this order:
    1. a valid bank token                   -> otherwise 401, and the message is not looked at
    2. the partner may pay from the account -> 403 ngb:TransferNotPermitted
    3. the same end-to-end reference twice  -> not moved again; the first receipt is returned
    4. unknown account                      -> ngb:InvalidCreditorAccount
    5. closed account                       -> ngb:AccountClosed
    6. above the limit per transfer         -> ngb:AmountLimitExceeded
    7. settlement account too low           -> ngb:InsufficientFunds
    8. otherwise one debit and one credit are written together, or not at all

Two listeners:
    BANK_PORT    (8080)  the partner's door. "Closed" really closes this port.
    CONSOLE_PORT (8081)  the bank's own controls and records, used by the demo's screen. On this computer only.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

DB = os.environ.get("BANK_DB", "/data/bank.db")
BANK_PORT = int(os.environ.get("BANK_PORT", "8080"))
CONSOLE_PORT = int(os.environ.get("CONSOLE_PORT", "8081"))
SLOW_SECONDS = float(os.environ.get("SLOW_SECONDS", "35"))     # much longer than MI waits (10 to 11 s, P-019)
LIMIT = Decimal(os.environ.get("TRANSFER_LIMIT_IQD", "10000000"))
SETTLEMENT = "OPSETTLE01"
FULL = "500000000"                                              # the settlement account's opening balance
PARTNER = os.environ.get("PARTNER_ID", "mxip-middleware")
CODE = os.environ.get("BANK_CODE", "NGB")
NAME = os.environ.get("BANK_NAME", "Northgate Bank")
FIRST_SECRET = os.environ.get("PARTNER_SECRET", f"example-{CODE.lower()}-secret")   # demo only: agreed with MXIP before the first start
TOKEN_SECONDS = int(os.environ.get("TOKEN_SECONDS", "900"))
MODES = {"ok": "Normally", "slow": "Slowly", "late": "Move the money, but lose the answer", "closed": "Closed for a while"}
SOAP12 = "application/soap+xml; charset=UTF-8"
NGB = "urn:example:ngb:corebank:v1"
ENV = ('<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope" xmlns:ngb="' + NGB + '">'
       "<soap:Body>{}</soap:Body></soap:Envelope>")
CUSTOMERS = {   # bank code -> account, holder, opening balance in IQD, status
    "NGB": [("NGB0012345678", "Karim Hassan", "1250000", "OPEN"), ("NGB0023456789", "Noor Traders", "8400000", "OPEN"),
            ("NGB0045678901", "Dilan Yusuf", "3065000", "OPEN"), ("NGB0034567890", "Old Bazaar Shop", "0", "CLOSED")],
    "EBB": [("EBB0011223344", "Huda Salim", "2100000", "OPEN"), ("EBB0022334455", "Tamar Foods", "6750000", "OPEN"),
            ("EBB0044556677", "Omar Jalal", "480000", "OPEN"), ("EBB0033445566", "Silk Road Tailor", "0", "CLOSED")],
    "CVB": [("CVB0077889900", "Rawa Jamil", "930000", "OPEN"), ("CVB0088990011", "Green Valley Farm", "12300000", "OPEN"),
            ("CVB0066778899", "Lana Aziz", "1720000", "OPEN"), ("CVB0099001122", "Riverside Kiosk", "0", "CLOSED")],
}
ACCOUNTS = [(SETTLEMENT, "Orbit Pay settlement", FULL, "OPEN"), *CUSTOMERS.get(CODE, [])]
REASONS = {
    "ngb:InvalidCreditorAccount": "No such account",
    "ngb:AccountClosed": "The receiving account is closed",
    "ngb:AmountLimitExceeded": "Above the limit for one transfer",
    "ngb:InsufficientFunds": "The settlement account does not hold enough",
    "ngb:TransferNotPermitted": "MXIP may not pay from this account",
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS account (id TEXT PRIMARY KEY, holder TEXT NOT NULL, fils INTEGER NOT NULL CHECK (fils >= 0),
                                    status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS transfer (e2e_id TEXT PRIMARY KEY, ngb_ref TEXT NOT NULL UNIQUE, creditor TEXT NOT NULL,
                                     fils INTEGER NOT NULL, at_ms INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS entry (id INTEGER PRIMARY KEY, ngb_ref TEXT NOT NULL, account TEXT NOT NULL,
                                  side TEXT NOT NULL CHECK (side IN ('DEBIT','CREDIT')), fils INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS message (id INTEGER PRIMARY KEY, at_ms INTEGER NOT NULL, done_ms INTEGER, kind TEXT NOT NULL,
                                    e2e_id TEXT, creditor TEXT, amount TEXT, result TEXT NOT NULL, ngb_ref TEXT,
                                    slow INTEGER NOT NULL, request TEXT NOT NULL, reply TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS setting (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS token (hash TEXT PRIMARY KEY, ends_ms INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS sign_in (id INTEGER PRIMARY KEY, at_ms INTEGER NOT NULL, caller TEXT NOT NULL, result TEXT NOT NULL);
"""


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def now_ms():
    return int(time.time() * 1000)


def money(fils):
    return f"{Decimal(fils) / 1000:,.3f}".rstrip("0").rstrip(".")


def fault(code):
    """A SOAP fault. An empty code is a message the bank could not use: no business reason is given."""
    who = "Sender" if code else "Receiver"
    sub = f"<soap:Subcode><soap:Value>{code}</soap:Value></soap:Subcode>" if code else ""
    return ENV.format(f"<soap:Fault><soap:Code><soap:Value>soap:{who}</soap:Value>{sub}</soap:Code><soap:Reason>"
                      f'<soap:Text xml:lang="en">{REASONS.get(code, "The message could not be read")}</soap:Text>'
                      "</soap:Reason></soap:Fault>")


class Bank:
    """The books. One lock: a demo bank handles one booking at a time, which keeps the rules easy to follow."""

    def __init__(self, path=DB):
        if os.path.dirname(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.slow_next = 0                 # seconds the next answer is held back
        self.mode = "ok"
        self.db.executescript(SCHEMA)
        if not self.db.execute("SELECT 1 FROM account").fetchone():
            self.db.executemany("INSERT INTO account VALUES (?,?,?,?)",
                                [(a, h, int(Decimal(b) * 1000), s) for a, h, b, s in ACCOUNTS])
        for name, value in (("secret", digest(FIRST_SECRET)), ("active", "yes"), ("may_pay", "yes")):
            self.db.execute("INSERT OR IGNORE INTO setting VALUES (?,?)", (name, value))

    # -------------------------------------------------------------- who may call
    def setting(self, name, value=None):
        with self.lock:
            if value is not None:
                self.db.execute("UPDATE setting SET value=? WHERE name=?", (value, name))
            return self.db.execute("SELECT value FROM setting WHERE name=?", (name,)).fetchone()["value"]

    def sign_in(self, authorization, form):
        """OAuth 2.0 client credentials. Returns (http status, body)."""
        caller, secret = "", ""
        try:
            kind, _, pair = (authorization or "").partition(" ")
            if kind.lower() == "basic":
                caller, _, secret = (urllib.parse.unquote_plus(x) if x != ":" else x
                                     for x in base64.b64decode(pair, validate=True).decode().partition(":"))
        except ValueError:
            pass
        ask = urllib.parse.parse_qs(form)
        with self.lock:
            right = caller == PARTNER and hmac.compare_digest(digest(secret), self.setting("secret"))
            if not right or self.setting("active") != "yes":
                self._signed(caller or "unknown", "wrong id or secret" if not right else "partner suspended")
                return 401, {"error": "invalid_client"}
            if ask.get("grant_type") != ["client_credentials"]:
                self._signed(caller, "wrong sign-in type")
                return 400, {"error": "unsupported_grant_type"}
            if ask.get("scope", ["transfers:create"]) != ["transfers:create"]:
                self._signed(caller, "unknown permission")
                return 400, {"error": "invalid_scope"}
            token = secrets.token_urlsafe(32)
            self.db.execute("DELETE FROM token WHERE ends_ms < ?", (now_ms() - 86_400_000,))
            self.db.execute("INSERT INTO token VALUES (?,?)", (digest(token), now_ms() + TOKEN_SECONDS * 1000))
            self._signed(caller, "token issued")
        return 200, {"access_token": token, "token_type": "Bearer", "expires_in": TOKEN_SECONDS, "scope": "transfers:create"}

    def _signed(self, caller, result):
        self.db.execute("INSERT INTO sign_in (at_ms, caller, result) VALUES (?,?,?)", (now_ms(), caller[:60], result))

    def end_tokens(self):
        with self.lock:
            self.db.execute("UPDATE token SET ends_ms = min(ends_ms, ?)", (now_ms() - 1,))

    def token_problem(self, authorization):
        """None when the caller holds a valid bank token, otherwise the reason."""
        kind, _, token = (authorization or "").partition(" ")
        if kind.lower() != "bearer" or not token.strip():
            return "NO_TOKEN"
        with self.lock:
            row = self.db.execute("SELECT ends_ms FROM token WHERE hash=?", (digest(token.strip()),)).fetchone()
        return "UNKNOWN_TOKEN" if not row else "TOKEN_ENDED" if row["ends_ms"] <= now_ms() else None

    def token_state(self):
        with self.lock:
            row = self.db.execute("SELECT max(ends_ms) e FROM token").fetchone()
        return "none" if row["e"] is None else "valid" if row["e"] > now_ms() else "ended"

    def new_secret(self):
        """The old secret and every token given for it stop working at once."""
        fresh = "bank-" + secrets.token_hex(8)
        self.setting("secret", digest(fresh))
        self.end_tokens()
        return fresh

    # -------------------------------------------------------------- the two messages
    def handle(self, xml, authorization):
        """Returns (http status, reply xml, seconds to wait before replying)."""
        at = now_ms()
        kind, e2e, creditor, amount, currency = parse(xml)
        if why := self.token_problem(authorization):
            self._log(at, kind or "UNREADABLE", e2e, creditor, amount, why, None, 0, xml, "")
            return 401, "", 0
        if not kind or not e2e:
            self._log(at, kind or "UNREADABLE", e2e, None, None, "UNREADABLE", None, 0, xml, fault(None))
            return 400, fault(None), 0
        if kind == "GetTransferStatus":
            with self.lock:
                row = self.db.execute("SELECT ngb_ref FROM transfer WHERE e2e_id=?", (e2e,)).fetchone()
            ref, status = (row["ngb_ref"], "POSTED") if row else (None, "NOT_FOUND")
            reply = ENV.format(f"<ngb:GetTransferStatusResponse><ngb:EndToEndId>{escape(e2e)}</ngb:EndToEndId>"
                               f"<ngb:Status>{status}</ngb:Status>" + (f"<ngb:NgbRef>{ref}</ngb:NgbRef>" if ref else "")
                               + "</ngb:GetTransferStatusResponse>")
            self._log(at, kind, e2e, None, None, status, ref, 0, xml, reply)
            return 200, reply, 0
        with self.lock:
            slow, self.slow_next, self.mode = self.slow_next, 0, "ok"
            if self.setting("may_pay") != "yes":
                code, ref, result = "ngb:TransferNotPermitted", None, "TransferNotPermitted"
            else:
                code, ref, result = self._book(e2e, creditor, amount, currency, at)
        if code is not None:
            status, reply = 403 if code == "ngb:TransferNotPermitted" else 500, fault(code)
        else:
            status = 200
            reply = ENV.format(f"<ngb:SubmitTransferResponse><ngb:EndToEndId>{escape(e2e)}</ngb:EndToEndId>"
                               f"<ngb:NgbRef>{ref}</ngb:NgbRef><ngb:Status>POSTED</ngb:Status>"
                               "</ngb:SubmitTransferResponse>")
        self._log(at, kind, e2e, creditor, amount, result, ref, int(slow > 0), xml, reply)
        return status, reply, slow

    def _book(self, e2e, creditor, amount, currency, at):
        """(fault code or None, receipt, result word). Call with the lock held."""
        first = self.db.execute("SELECT ngb_ref FROM transfer WHERE e2e_id=?", (e2e,)).fetchone()
        if first:
            return None, first["ngb_ref"], "ALREADY_DONE"
        try:
            value = Decimal(amount or "")
            fils = int(value * 1000)
            if currency != "IQD" or value <= 0 or fils != value * 1000:
                return "", None, "UNREADABLE"
        except (InvalidOperation, ValueError, OverflowError):
            return "", None, "UNREADABLE"
        acc = self.db.execute("SELECT * FROM account WHERE id=?", (creditor,)).fetchone()
        own = self.db.execute("SELECT * FROM account WHERE id=?", (SETTLEMENT,)).fetchone()
        code = ("ngb:InvalidCreditorAccount" if not acc or creditor == SETTLEMENT else
                "ngb:AccountClosed" if acc["status"] != "OPEN" else
                "ngb:AmountLimitExceeded" if value > LIMIT else
                "ngb:InsufficientFunds" if own["fils"] < fils else None)
        if code:
            return code, None, code.split(":")[1]
        ref = f"{CODE}-" + uuid.uuid4().hex[:12].upper()
        self.db.execute("BEGIN")
        try:
            self.db.execute("UPDATE account SET fils = fils - ? WHERE id=?", (fils, SETTLEMENT))
            self.db.execute("UPDATE account SET fils = fils + ? WHERE id=?", (fils, creditor))
            self.db.execute("INSERT INTO transfer VALUES (?,?,?,?,?)", (e2e, ref, creditor, fils, at))
            self.db.executemany("INSERT INTO entry (ngb_ref, account, side, fils) VALUES (?,?,?,?)",
                                [(ref, SETTLEMENT, "DEBIT", fils), (ref, creditor, "CREDIT", fils)])
            self.db.execute("COMMIT")
        except sqlite3.Error:
            self.db.execute("ROLLBACK")
            raise
        return None, ref, "POSTED"

    def _log(self, at, kind, e2e, creditor, amount, result, ref, slow, request, reply):
        with self.lock:
            self.db.execute("INSERT INTO message (at_ms, done_ms, kind, e2e_id, creditor, amount, result, ngb_ref, slow, "
                            "request, reply) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (at, now_ms(), kind, e2e, creditor, amount, result, ref, slow, request, reply))

    # -------------------------------------------------------------- what the bank's screen shows
    def _rows(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args)]

    def state(self):
        accounts = [{"id": a["id"], "holder": a["holder"], "balance": money(a["fils"]), "open": a["status"] == "OPEN"}
                    for a in self._rows("SELECT * FROM account ORDER BY rowid")]
        moves = self._rows("SELECT t.e2e_id, t.ngb_ref, t.creditor, a.holder, t.fils, t.at_ms FROM transfer t "
                           "JOIN account a ON a.id=t.creditor ORDER BY t.rowid DESC LIMIT 5")
        for m in moves:
            m["amount"] = money(m.pop("fils"))
        total = self._rows("SELECT coalesce(sum(CASE side WHEN 'DEBIT' THEN -fils ELSE fils END),0) n FROM entry")[0]["n"]
        return {"name": NAME, "code": CODE, "accounts": accounts, "moves": moves, "balanced": total == 0, "mode": self.mode,
                "partner": self.setting("active") == "yes", "may_pay": self.setting("may_pay") == "yes",
                "token": self.token_state(), "sign_ins": self._rows("SELECT at_ms, caller, result FROM sign_in ORDER BY id DESC LIMIT 5")}

    def journey(self, e2e):
        """Everything the bank did for one reference, oldest first, and how often money really moved for it."""
        out = [{"at": m["at_ms"], "done": m["done_ms"], "kind": m["kind"], "result": m["result"], "ngb_ref": m["ngb_ref"],
                "slow": bool(m["slow"]), "reason": REASONS.get("ngb:" + m["result"]), "request": m["request"],
                "reply": m["reply"], "entries": self._entries(m["ngb_ref"])}
               for m in self._rows("SELECT * FROM message WHERE e2e_id=? ORDER BY id", (e2e,))]
        moved = self._rows("SELECT count(*) n FROM transfer WHERE e2e_id=?", (e2e,))[0]["n"]
        return {"messages": out, "times_money_moved": moved}

    def settlement(self, low):
        """Demo control: nearly empties or refills the settlement account."""
        with self.lock:
            self.db.execute("UPDATE account SET fils=? WHERE id=?", (int(Decimal("100000" if low else FULL) * 1000), SETTLEMENT))

    def open_account(self, account, is_open):
        with self.lock:
            return self.db.execute("UPDATE account SET status=? WHERE id=? AND id<>?",
                                   ("OPEN" if is_open else "CLOSED", account, SETTLEMENT)).rowcount

    def _entries(self, ref):
        rows = self._rows("SELECT e.side, e.account, a.holder, e.fils FROM entry e "
                          "JOIN account a ON a.id=e.account WHERE ngb_ref=? ORDER BY e.id", (ref,)) if ref else []
        return "\n".join(f"{r['side']:<6}  {r['account']:<14} {r['holder']:<32} {money(r['fils']):>14} IQD" for r in rows)


def parse(xml):
    """(kind, end-to-end id, creditor, amount, currency). A document type declaration is refused (entity attacks)."""
    if "<!DOCTYPE" in xml:
        return None, None, None, None, None
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return None, None, None, None, None
    ns = "{" + NGB + "}"
    for kind in ("SubmitTransfer", "GetTransferStatus"):
        req = root.find(f".//{ns}{kind}Request")
        if req is not None:
            amount = req.find(ns + "Amount")
            text = lambda n: (req.findtext(ns + n) or "").strip()
            return (kind, text("EndToEndId"), text("CreditorAccount"),
                    (amount.text or "").strip() if amount is not None else None,
                    amount.get("currency") if amount is not None else None)
    return None, None, None, None, None


# ------------------------------------------------------------------ web
class Base(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    bank = None

    def send(self, status, body, ctype="application/json"):
        data = (body if isinstance(body, str) else json.dumps(body)).encode()
        self.send_response(status)
        if status == 401:
            self.send_header("WWW-Authenticate", 'Bearer realm="bank", error="invalid_token"')
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")        # no kept-alive connection outlives "Close the bank"
        self.close_connection = True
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
            return b"".join(parts).decode("utf-8", "replace")
        return self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8", "replace")

    def log_message(self, *a):
        pass


class SoapHandler(Base):
    def do_POST(self):
        sent = self.body()
        if self.path == "/oauth2/token":
            return self.send(*self.bank.sign_in(self.headers.get("Authorization"), sent))
        if self.path != "/CoreBank/TransferService":
            return self.send(404, "", "text/plain")
        status, reply, wait = self.bank.handle(sent, self.headers.get("Authorization"))
        time.sleep(wait)
        try:
            self.send(status, reply, SOAP12)
        except (BrokenPipeError, ConnectionResetError):
            pass                                        # the caller stopped waiting; what was booked stays booked


class SoapDoor:
    """The SOAP port. Closing it means nobody can connect: that is a bank that is really offline."""

    def __init__(self, handler, port=BANK_PORT):
        self.handler, self.port, self.server, self.lock = handler, port, None, threading.Lock()
        self.bank, self.timer = handler.bank, None

    @property
    def open(self):
        return self.server is not None

    def set(self, want_open, seconds=12.0):
        """Closing is for a while only: the door opens again by itself."""
        if self.timer:
            self.timer.cancel()
        if not want_open:
            self.timer = threading.Timer(min(120.0, max(1.0, seconds)), lambda: self.set(True))
            self.timer.daemon = True
            self.timer.start()
        elif self.bank and self.bank.mode == "closed":
            self.bank.mode = "ok"
        with self.lock:
            if want_open and not self.server:
                self.server = ThreadingHTTPServer(("0.0.0.0", self.port), self.handler)
                self.server.daemon_threads = True
                threading.Thread(target=self.server.serve_forever, daemon=True).start()
            elif not want_open and self.server:
                self.server.shutdown()
                self.server.server_close()
                self.server = None


class ConsoleHandler(Base):
    door = None

    def do_GET(self):
        if self.path == "/api/state":
            return self.send(200, {**self.bank.state(), "open": self.door.open})
        if self.path in ("/", "/api/health"):
            return self.send(200, {"app": NAME, "up": True, "open": self.door.open})
        m = re.match(r"^/api/journey/([A-Za-z0-9]{4,40})$", self.path)
        return self.send(200, self.bank.journey(m[1])) if m else self.send(404, {"error": "not found"})

    def do_POST(self):
        sent = self.body()
        if not same_origin(self):
            return self.send(403, {"error": "cross-site request refused"})
        try:
            b = json.loads(sent or "{}")
            out = self.act(self.path, b if isinstance(b, dict) else {})
        except (ValueError, KeyError, TypeError):
            return self.send(422, {"error": "The bank could not use this."})
        return self.send(200, out) if out is not None else self.send(404, {"error": "not found"})

    def act(self, path, b):
        yes = lambda k: "yes" if b[k] is True else "no"
        if path == "/api/mode":
            if b["mode"] not in MODES:
                raise ValueError
            self.bank.mode = b["mode"]
            self.bank.slow_next = {"slow": 5.0, "late": SLOW_SECONDS}.get(b["mode"], 0)
            self.door.set(b["mode"] != "closed", float(b.get("seconds", 12)))
        elif path == "/api/partner":
            self.bank.setting("active", yes("active"))
            if b["active"] is not True:
                self.bank.end_tokens()
        elif path == "/api/may-pay":
            self.bank.setting("may_pay", yes("may"))
        elif path == "/api/end-token":
            self.bank.end_tokens()
        elif path == "/api/new-secret":
            return {"secret": self.bank.new_secret()}
        elif path == "/api/settlement":
            self.bank.settlement(b["low"] is True)
        elif path == "/api/account":
            if not self.bank.open_account(str(b["id"]), b["open"] is True):
                raise ValueError
        else:
            return None
        return {"ok": True}


def same_origin(h):
    """A page on another site must not press the demo buttons. No Origin header: a script or the stage, allowed."""
    origin = h.headers.get("Origin")
    return not origin or origin.split("://")[-1] == h.headers.get("Host")


def build(db=DB, bank_port=BANK_PORT, console_port=CONSOLE_PORT):
    bank = Bank(db)
    soap = type("Soap", (SoapHandler,), {"bank": bank})
    door = SoapDoor(soap, bank_port)
    console = type("Console", (ConsoleHandler,), {"bank": bank, "door": door})
    return bank, door, ThreadingHTTPServer(("0.0.0.0", console_port), console)


if __name__ == "__main__":
    _, the_door, web = build()
    the_door.set(True)
    print(f"{NAME}: partner door on :{BANK_PORT}, controls on :{CONSOLE_PORT}", flush=True)
    web.serve_forever()
