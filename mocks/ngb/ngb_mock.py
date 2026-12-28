#!/usr/bin/env python3
"""Stateful NGB CoreBank mock (SOAP 1.2), standard library only (handbook TBL-CH57-03).

Behaviour by the last digits of the Amount in SubmitTransfer:
    ...999  documented business fault ngb:InsufficientFunds (no posting)
    (account NGB0034567890: ngb:AccountClosed whatever the amount, as at Northgate Bank, banks/northgate)
    ...777  posts, then replies after LATE_REPLY_SECONDS (past MI's read timeout: Case C)
    ...666  lost before booking: no posting, replies 503 only after LATE_REPLY_SECONDS (MI times out: UNKNOWN; every
            inquiry answers NOT_FOUND, so the payment is FAILED once the finality window has passed; M18)
    1401401 (this amount only) posts, then answers 401 with a fault: without a sign-in at the bank, a 401 proves
            nothing about the transfer, so it must not be sent again (Case F, P-020)
    other   posts and replies at once
GetTransferStatus answers from the mock's own ledger: POSTED with the original NgbRef if that
e2e_id was posted, otherwise NOT_FOUND. A second SubmitTransfer for an already-posted e2e_id is
NOT posted again (returns the original NgbRef), as a bank deduplicating on the end-to-end id would.
The oracle still counts every SubmitTransfer call, so a duplicate send is a break (O1).

Admin: GET /__admin/requests (WireMock-compatible shape), POST /__admin/reset.

Latency and concurrency (CH-52 §3.3, M19): POST /__admin/latency {"dist": "none" | "fixed" | "uniform" | "lognormal",
"ms": .., "min_ms": .., "max_ms": .., "median_ms": .., "sigma": .., "cap_ms": 8000} draws a delay for each
SubmitTransfer and GetTransferStatus answer (capped below MI's read timeout, so latency never turns into UNKNOWN;
the ...777/...666 modes keep their own delay). GET /__admin/stats gives the SubmitTransfer calls in flight now, the
maximum since the last POST /__admin/stats/reset, and the latency setting: the load test checks the maximum against
NGB's concurrency limit L (D-CH52-1).

Settlement file (CH-40 TBL-CH40-03, fictional Class 4): POST /__admin/settlement-file writes
NGB_MX_SETTLE_<business_date>_<seq>.csv into SETTLEMENT_DIR (the read-only SFTP folder), data first,
then <name>.sha256 (the done marker). One POST record per posting made so far. Body (all optional):
  {"business_date": "YYYY-MM-DD", "file_seq": 1, "amount_delta": {"<e2e_id>": "1.000"},
   "omit": ["<e2e_id>"], "extra": [{"e2e_id": "...", "amount": "50.000"}], "truncate": false,
   "posts": true, "only": ["<e2e_id>"],
   "reversals": [{"e2e_id": "...", "ngb_ref": "...", "orig_ngb_ref": "...", "amount": "..."}]}
"posts": false writes no POST records (a reversals-only file); "only" limits POST records to those e2e_ids.
A reversal (REV record) defaults to the posting's own ngb_ref as orig_ngb_ref, its amount, and a new ngb_ref.
"""
import json
import math
import os
import random
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LATE_REPLY_SECONDS = float(os.environ.get("LATE_REPLY_SECONDS", "15"))
PORT = int(os.environ.get("PORT", "8080"))
CLOSED_ACCOUNT = "NGB0034567890"
SOAP12 = "application/soap+xml; charset=UTF-8"
E2E = re.compile(r"<(?:\w+:)?EndToEndId>\s*([^<\s]+)\s*</")
AMOUNT = re.compile(r"<(?:\w+:)?Amount[^>]*>\s*([0-9.]+)\s*</")
ENV = ('<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope" '
       'xmlns:ngb="urn:example:ngb:corebank:v1"><soap:Body>{}</soap:Body></soap:Envelope>')

_lock = threading.Lock()
_postings = {}   # e2e_id -> ngb_ref
_details = {}    # e2e_id -> (amount, currency, creditor, posted_at)
CREDITOR = re.compile(r"<(?:\w+:)?CreditorAccount>\s*([^<\s]+)\s*</")
CURRENCY = re.compile(r"<(?:\w+:)?Amount[^>]*currency=\"([A-Z]{3})\"")
SETTLEMENT_DIR = os.environ.get("SETTLEMENT_DIR", "/settlement")
DEBIT_ACCOUNT = os.environ.get("DEBIT_ACCOUNT", "OPSETTLE01")
EXPONENT = {"IQD": 3, "USD": 2}
_journal = []    # WireMock-shaped entries
_latency = {"dist": "none"}
_inflight = {"now": 0, "max": 0, "submits": 0}


def draw_latency():
    """Seconds to wait before answering, per the configured distribution (capped)."""
    with _lock:
        cfg = dict(_latency)
    d = cfg.get("dist", "none")
    if d == "fixed":
        ms = float(cfg.get("ms", 0))
    elif d == "uniform":
        ms = random.uniform(float(cfg.get("min_ms", 0)), float(cfg.get("max_ms", 0)))
    elif d == "lognormal":
        ms = random.lognormvariate(math.log(max(float(cfg.get("median_ms", 100)), 1.0)), float(cfg.get("sigma", 0.5)))
    else:
        return 0.0
    return max(0.0, min(ms, float(cfg.get("cap_ms", 8000)))) / 1000.0


def _record(body, status):
    """What was asked and answered. A transfer booked behind an answer other than 200 says so (response.booked)."""
    m = E2E.search(body) if "SubmitTransferRequest" in body else None
    with _lock:
        booked = {"booked": True} if m and status != 200 and m.group(1) in _postings else {}
        _journal.append({"request": {"url": "/CoreBank/TransferService", "method": "POST", "body": body,
                                     "loggedDate": int(time.time() * 1000)},
                         "response": {"status": status, **booked}})


def handle_soap(body):
    """Returns (status, response_xml, delay_seconds)."""
    m = E2E.search(body)
    e2e = m.group(1) if m else None
    if "SubmitTransferRequest" in body:
        amount = (AMOUNT.search(body) or [None, ""])[1]
        if amount.endswith("999") or CLOSED_ACCOUNT in body:
            code, why = ("AccountClosed", "Account closed") if CLOSED_ACCOUNT in body else ("InsufficientFunds", "Insufficient funds")
            fault = ('<soap:Fault><soap:Code><soap:Value>soap:Sender</soap:Value><soap:Subcode>'
                     f'<soap:Value>ngb:{code}</soap:Value></soap:Subcode></soap:Code>'
                     f'<soap:Reason><soap:Text xml:lang="en">{why}</soap:Text></soap:Reason></soap:Fault>')
            return 500, ENV.format(fault), 0
        if amount.endswith("666"):
            fault = ('<soap:Fault><soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>'
                     '<soap:Reason><soap:Text xml:lang="en">Service unavailable</soap:Text></soap:Reason></soap:Fault>')
            return 503, ENV.format(fault), LATE_REPLY_SECONDS
        with _lock:
            ref = _postings.setdefault(e2e, "NGB-" + uuid.uuid4().hex[:12].upper())
            if e2e not in _details:
                cur = (CURRENCY.search(body) or [None, "IQD"])[1]
                cred = (CREDITOR.search(body) or [None, ""])[1]
                _details[e2e] = (amount, cur, cred, time.time())
        if amount == "1401401":
            return 401, ENV.format("<soap:Fault><soap:Code><soap:Value>soap:Sender</soap:Value></soap:Code>"
                                   '<soap:Reason><soap:Text xml:lang="en">Unauthorized</soap:Text></soap:Reason></soap:Fault>'), 0
        ok = (f"<ngb:SubmitTransferResponse><ngb:EndToEndId>{e2e}</ngb:EndToEndId>"
              f"<ngb:NgbRef>{ref}</ngb:NgbRef><ngb:Status>POSTED</ngb:Status></ngb:SubmitTransferResponse>")
        return 200, ENV.format(ok), (LATE_REPLY_SECONDS if amount.endswith("777") else 0)
    if "GetTransferStatusRequest" in body:
        with _lock:
            ref = _postings.get(e2e)
        status = "POSTED" if ref else "NOT_FOUND"
        ref_xml = f"<ngb:NgbRef>{ref}</ngb:NgbRef>" if ref else ""
        return 200, ENV.format(f"<ngb:GetTransferStatusResponse><ngb:EndToEndId>{e2e}</ngb:EndToEndId>"
                               f"<ngb:Status>{status}</ngb:Status>{ref_xml}</ngb:GetTransferStatusResponse>"), 0
    return 400, ENV.format("<soap:Fault><soap:Code><soap:Value>soap:Sender</soap:Value></soap:Code></soap:Fault>"), 0


def _fmt(amount, currency):
    from decimal import Decimal
    exp = EXPONENT.get(currency, 2)
    return str(Decimal(amount).quantize(Decimal(1).scaleb(-exp)))


def write_settlement(cfg):
    """Writes one TBL-CH40-03 file and its .sha256 marker; returns the file name and record count."""
    import datetime
    import hashlib
    from decimal import Decimal
    bd = cfg.get("business_date") or datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    seq = int(cfg.get("file_seq", 1))
    omit = set(cfg.get("omit", []))
    delta = cfg.get("amount_delta", {})
    created = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=3))).isoformat(timespec="seconds")
    only = set(cfg.get("only", [])) or None
    with _lock:
        items = [(e, _postings[e]) + _details[e] for e in _postings if e in _details and e not in omit
                 and (only is None or e in only)] if cfg.get("posts", True) else []
        known = {e: (_postings[e],) + _details[e] for e in _postings if e in _details}
    items.sort(key=lambda x: x[5])
    # A labelled correction (CH-40 §4.3): own NGB file ID, header field 9 names the file it replaces.
    replaces = cfg.get("replaces")
    suffix = cfg.get("correction_suffix", "C1")
    file_id = f"NGB-STL-{bd}-{seq:04d}" + (f"-{suffix}" if replaces else "")
    lines = [f"H|NGB|MX|{file_id}|{bd}|{seq:04d}|{created}|1.0|{replaces or ''}"]
    total = Decimal(0)
    n = 0
    for e2e, ref, amount, cur, cred, _ in items:
        a = Decimal(amount) + Decimal(delta.get(e2e, "0"))
        n += 1
        total += a
        lines.append(f"D|{n}|POST|{e2e}|{ref}||{_fmt(a, cur)}|{cur}|{DEBIT_ACCOUNT}|{cred}|{bd}|{bd}")
    for x in cfg.get("extra", []):
        n += 1
        a = Decimal(x["amount"])
        total += a
        lines.append(f"D|{n}|POST|{x['e2e_id']}|{x.get('ngb_ref', 'NGB-EXTRA' + str(n))}||{_fmt(a, 'IQD')}|IQD|"
                     f"{DEBIT_ACCOUNT}|{x.get('creditor', 'NGB0000000000')}|{bd}|{bd}")
    posts = n
    rev_total = Decimal(0)
    for x in cfg.get("reversals", []):
        ref0, amount0, cur, cred, _ = known.get(x["e2e_id"], (None, x.get("amount", "0"), "IQD", "NGB0000000000", 0))
        n += 1
        a = Decimal(x.get("amount", amount0))
        rev_total += a
        lines.append(f"D|{n}|REV|{x['e2e_id']}|{x.get('ngb_ref', 'NGBREV' + str(seq) + 'X' + str(n))}|"
                     f"{x.get('orig_ngb_ref', ref0)}|{_fmt(a, cur)}|{cur}|{DEBIT_ACCOUNT}|{cred}|{bd}|{bd}")
    lines.append(f"T|{n}|{posts}|{_fmt(total, 'IQD')}|{n - posts}|{_fmt(rev_total, 'IQD')}")
    data = ("\n".join(lines) + "\n").encode("utf-8")
    if cfg.get("truncate"):
        data = data[: data.rfind(b"T|")]
    name = f"NGB_MX_SETTLE_{bd.replace('-', '')}_{seq:04d}" + (f"_{suffix}" if replaces else "") + ".csv"
    os.makedirs(SETTLEMENT_DIR, exist_ok=True)
    path = os.path.join(SETTLEMENT_DIR, name)
    with open(path + ".part", "wb") as f:
        f.write(data)
    os.chmod(path + ".part", 0o644)
    os.replace(path + ".part", path)                       # data file first ...
    marker = hashlib.sha256(data).hexdigest() + "  " + name + "\n"
    if cfg.get("bad_marker"):
        marker = "0" * 64 + "  " + name + "\n"
    with open(path + ".sha256.part", "w") as f:
        f.write(marker)
    os.chmod(path + ".sha256.part", 0o644)
    os.replace(path + ".sha256.part", path + ".sha256")    # ... marker second (CH-10 §9A)
    return name, n, file_id


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, status, body, ctype):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/__admin/stats":
            with _lock:
                out = {"in_flight": _inflight["now"], "max_in_flight": _inflight["max"],
                       "submits": _inflight["submits"], "latency": dict(_latency)}
            self._send(200, json.dumps(out), "application/json")
            return
        if self.path.startswith("/__admin/requests"):
            with _lock:
                payload = json.dumps({"requests": list(reversed(_journal))})
            self._send(200, payload, "application/json")
        elif self.path == "/__admin/health":
            self._send(200, '{"status":"UP"}', "application/json")
        else:
            self._send(404, "", "text/plain")

    def _read_body(self):
        # MI's pass-through transport sends chunked bodies (no Content-Length).
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            parts = []
            while True:
                size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                if size == 0:
                    while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                        pass  # trailers
                    break
                parts.append(self.rfile.read(size))
                self.rfile.readline()  # CRLF after each chunk
            return b"".join(parts).decode("utf-8", "replace")
        return self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8", "replace")

    def do_POST(self):
        body = self._read_body()
        if self.path == "/__admin/settlement-file":
            name, n, file_id = write_settlement(json.loads(body or "{}"))
            self._send(201, json.dumps({"name": name, "records": n, "ngb_file_id": file_id}), "application/json")
            return
        if self.path == "/__admin/latency":
            req = json.loads(body or "{}")
            if req.get("dist", "none") not in ("none", "fixed", "uniform", "lognormal"):
                self._send(400, json.dumps({"error": "dist: none | fixed | uniform | lognormal"}), "application/json")
                return
            with _lock:
                _latency.clear()
                _latency.update(req)
            self._send(200, json.dumps(_latency), "application/json")
            return
        if self.path == "/__admin/stats/reset":
            with _lock:
                _inflight["max"] = _inflight["now"]
                _inflight["submits"] = 0
            self._send(200, "{}", "application/json")
            return
        if self.path == "/__admin/reset":
            with _lock:
                _postings.clear()
                _details.clear()
                _journal.clear()
            self._send(200, "{}", "application/json")
            return
        submit = "SubmitTransferRequest" in body
        if submit:
            with _lock:
                _inflight["now"] += 1
                _inflight["submits"] += 1
                _inflight["max"] = max(_inflight["max"], _inflight["now"])
        try:
            status, xml, delay = handle_soap(body)
            _record(body, status)          # logged when received, before any delay (posting already happened)
            delay = delay or draw_latency()
            if delay:
                time.sleep(delay)
        finally:
            if submit:
                with _lock:
                    _inflight["now"] -= 1
        try:
            self._send(status, xml, SOAP12)
        except (BrokenPipeError, ConnectionResetError):
            pass                        # caller gave up (timeout / reply lost): the posting stands

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    print(f"ngb-mock listening on :{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
