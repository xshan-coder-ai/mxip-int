#!/usr/bin/env python3
"""Tier 3: the bank. A small, fictional core bank (Northgate Bank, "NGB"), standard library only.

It knows nothing about the client app. It understands two SOAP 1.2 messages, sent by the middle tier:
    SubmitTransfer      move money from the client company's settlement account to one creditor account
    GetTransferStatus   "did you move the money for this reference?"
(contract: the same one integration/mi's NgbDispatchSeq and NgbInquirySeq already speak)

Rules it applies, in this order:
    1. the same end-to-end reference twice  -> not moved again; the first receipt is returned
    2. unknown account                      -> ngb:InvalidCreditorAccount
    3. closed account                       -> ngb:AccountClosed
    4. above the limit per transfer         -> ngb:AmountLimitExceeded
    5. settlement account too low           -> ngb:InsufficientFunds
    6. otherwise one debit and one credit are written together, or not at all

Two listeners:
    BANK_PORT    (8080)  the SOAP service. "Close the bank" really closes this port.
    CONSOLE_PORT (8081)  the bank's own screen and the demo controls.
"""
import json
import os
import re
import sqlite3
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get("BANK_DB", "/data/bank.db")
BANK_PORT = int(os.environ.get("BANK_PORT", "8080"))
CONSOLE_PORT = int(os.environ.get("CONSOLE_PORT", "8081"))
SLOW_SECONDS = float(os.environ.get("SLOW_SECONDS", "35"))     # much longer than MI waits (10 to 11 s, P-019)
LIMIT = Decimal(os.environ.get("TRANSFER_LIMIT_IQD", "10000000"))
SETTLEMENT = "OPSETTLE01"
SOAP12 = "application/soap+xml; charset=UTF-8"
NGB = "urn:example:ngb:corebank:v1"
ENV = ('<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope" xmlns:ngb="' + NGB + '">'
       "<soap:Body>{}</soap:Body></soap:Envelope>")
ACCOUNTS = [   # account, holder, opening balance in IQD, status
    (SETTLEMENT, "Orbit Pay (settlement account)", "500000000", "OPEN"),
    ("NGB0012345678", "Karim Hassan", "1250000", "OPEN"),
    ("NGB0023456789", "Noor Traders", "8400000", "OPEN"),
    ("NGB0034567890", "Old Bazaar Shop", "0", "CLOSED"),
]
REASONS = {
    "ngb:InvalidCreditorAccount": "No such account",
    "ngb:AccountClosed": "The receiving account is closed",
    "ngb:AmountLimitExceeded": "Above the limit for one transfer",
    "ngb:InsufficientFunds": "The settlement account does not hold enough",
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
"""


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
        self.db.executescript(SCHEMA)
        if not self.db.execute("SELECT 1 FROM account").fetchone():
            self.reset()

    def reset(self):
        with self.lock:
            self.slow_next = 0
            self.db.execute("BEGIN")
            for t in ("account", "transfer", "entry", "message"):
                self.db.execute(f"DELETE FROM {t}")
            self.db.executemany("INSERT INTO account VALUES (?,?,?,?)",
                                [(a, h, int(Decimal(b) * 1000), s) for a, h, b, s in ACCOUNTS])
            self.db.execute("COMMIT")

    # -------------------------------------------------------------- the two messages
    def handle(self, xml):
        """Returns (http status, reply xml, seconds to wait before replying)."""
        at = now_ms()
        kind, e2e, creditor, amount, currency = parse(xml)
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
            slow, self.slow_next = self.slow_next, 0
            code, ref, result = self._book(e2e, creditor, amount, currency, at)
        if code is not None:
            status, reply = 500, fault(code)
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
        ref = "NGB-" + uuid.uuid4().hex[:12].upper()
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
        accounts = self._rows("SELECT * FROM account ORDER BY rowid")
        for a in accounts:
            a["balance"] = money(a.pop("fils"))
        entries = self._rows("SELECT e.*, a.holder, t.at_ms, t.e2e_id FROM entry e JOIN account a ON a.id=e.account "
                             "JOIN transfer t USING (ngb_ref) ORDER BY e.id DESC LIMIT 24")
        for e in entries:
            e["amount"] = money(e.pop("fils"))
        messages = self._rows("SELECT * FROM message ORDER BY id DESC LIMIT 12")
        total = self._rows("SELECT coalesce(sum(CASE side WHEN 'DEBIT' THEN -fils ELSE fils END),0) n FROM entry")[0]["n"]
        return {"accounts": accounts, "entries": entries, "messages": messages, "balanced": total == 0,
                "slow_next": self.slow_next > 0, "slow_seconds": self.slow_next}

    def message_count(self):
        return self._rows("SELECT count(*) n FROM message")[0]["n"]

    def journey(self, e2e):
        """The bank's part of one payment's story, plus how often money really moved for it."""
        steps = []
        for m in self._rows("SELECT * FROM message WHERE e2e_id=? ORDER BY id", (e2e,)):
            steps += message_steps(m, self._entries(m["ngb_ref"]))
        moved = self._rows("SELECT count(*) n FROM transfer WHERE e2e_id=?", (e2e,))[0]["n"]
        return {"steps": steps, "times_money_moved": moved}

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


def message_steps(m, entries):
    """One message as steps for the audience: plain words first, the real message as proof."""
    sid, at = f"bank-{m['id']}", m["at_ms"]
    request = {"label": "The message the bank received (SOAP)", "body": m["request"]}
    reply = {"label": "The bank's answer (SOAP)", "body": m["reply"]}
    if m["kind"] == "GetTransferStatus":
        yes = m["result"] == "POSTED"
        return [step(sid, at, 0, "The bank looks in its books and answers",
                     "“Yes, I moved that money.” It gives the same receipt number again." if yes else
                     "“I have no transfer with that reference.”",
                     "Asking is safe. Sending the money a second time would not be.", "Core bank",
                     [request, reply], "ok" if yes else "wait")]
    out = [step(sid + "-in", at, 0, "The request reaches the bank",
                f"The bank reads the message: {fmt(m['amount'])} IQD to account {m['creditor']}. "
                "It speaks an older language (SOAP), and the middle tier has already translated.",
                "The bank never sees the client app. It only talks to the middle tier.", "Core bank", [request])]
    if m["result"] == "POSTED":
        out.append(step(sid + "-post", m["done_ms"], 1, "The bank moves the money",
                        "It takes the amount from one account and adds it to the other, in one action, and writes "
                        f"receipt {m['ngb_ref']}." + (" But its answer is slow to leave." if m["slow"] else ""),
                        "Both lines are written together or not at all, so money is never lost halfway.", "Core bank",
                        [{"label": "The bank's books", "body": entries}, reply], "wait" if m["slow"] else "ok"))
    elif m["result"] == "ALREADY_DONE":
        out.append(step(sid + "-post", m["done_ms"], 1, "The bank recognises the reference",
                        "It already moved this money, so it only repeats the first receipt.",
                        "The same reference can never move money twice.", "Core bank", [reply]))
    else:
        out.append(step(sid + "-post", m["done_ms"], 1, "The bank says no",
                        f"Reason: {REASONS.get('ngb:' + m['result'], 'the message could not be read').lower()}. "
                        "No money moves.", "A clear “no” with a reason is a proper answer. Nobody has to guess.",
                        "Core bank", [reply], "bad"))
    return out


def step(sid, at, order, title, plain, why, actor, proof, tone="ok"):
    return {"id": sid, "tier": "bank", "at": at, "order": 30 + order, "actor": actor, "title": title, "plain": plain,
            "why": why, "proof": proof, "tone": tone}


def fmt(amount):
    try:
        return f"{Decimal(amount):,}"
    except (InvalidOperation, TypeError):
        return str(amount)


# ------------------------------------------------------------------ web
class Base(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    bank = None

    def send(self, status, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if ctype != "font/woff2":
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
        xml = self.body()
        if self.path != "/CoreBank/TransferService":
            return self.send(404, "", "text/plain")
        status, reply, wait = self.bank.handle(xml)
        time.sleep(wait)
        try:
            self.send(status, reply, SOAP12)
        except (BrokenPipeError, ConnectionResetError):
            pass                                        # the caller stopped waiting; what was booked stays booked


class SoapDoor:
    """The SOAP port. Closing it means nobody can connect: that is a bank that is really offline."""

    def __init__(self, handler, port=BANK_PORT):
        self.handler, self.port, self.server, self.lock = handler, port, None, threading.Lock()

    @property
    def open(self):
        return self.server is not None

    def set(self, want_open):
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
        if self.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "web", "index.html"), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        if self.path == "/font.woff2":
            with open(os.path.join(HERE, "web", "font.woff2"), "rb") as f:
                return self.send(200, f.read(), "font/woff2")
        if self.path == "/api/state":
            return self.send(200, {**self.bank.state(), "open": self.door.open})
        if self.path == "/api/health":
            return self.send(200, {"up": True, "open": self.door.open, "messages": self.bank.message_count()})
        m = re.match(r"^/api/journey/([A-Z0-9]{4,40})$", self.path)
        return self.send(200, self.bank.journey(m[1])) if m else self.send(404, {"error": "not found"})

    def do_POST(self):
        sent = self.body()
        if not same_origin(self):
            return self.send(403, {"error": "cross-site request refused"})
        if self.path in ("/api/open", "/api/close"):
            self.door.set(self.path == "/api/open")
        elif self.path == "/api/slow-next":
            try:
                self.bank.slow_next = min(120.0, max(0.0, float(json.loads(sent)["seconds"]))) if sent else SLOW_SECONDS
            except (ValueError, KeyError, TypeError):
                return self.send(422, {"error": "seconds must be a number"})
        elif self.path == "/api/reset":
            self.bank.reset()
            self.door.set(True)
        else:
            return self.send(404, {"error": "not found"})
        return self.send(200, {"open": self.door.open, "slow_next": self.bank.slow_next > 0})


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
    print(f"bank: SOAP on :{BANK_PORT}, screen on :{CONSOLE_PORT}", flush=True)
    web.serve_forever()
