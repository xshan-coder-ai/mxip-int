#!/usr/bin/env python3
"""Stateful NGB CoreBank mock (SOAP 1.2), standard library only (handbook TBL-CH57-03).

Behaviour by the last digits of the Amount in SubmitTransfer:
    ...999  documented business fault ngb:InsufficientFunds (no posting)
    ...777  posts, then replies after LATE_REPLY_SECONDS (past MI's read timeout: Case C)
    other   posts and replies at once
GetTransferStatus answers from the mock's own ledger: POSTED with the original NgbRef if that
e2e_id was posted, otherwise NOT_FOUND. A second SubmitTransfer for an already-posted e2e_id is
NOT posted again (returns the original NgbRef), as a bank deduplicating on the end-to-end id would.
The oracle still counts every SubmitTransfer call, so a duplicate send is a break (O1).

Admin: GET /__admin/requests (WireMock-compatible shape), POST /__admin/reset.
"""
import json
import os
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LATE_REPLY_SECONDS = float(os.environ.get("LATE_REPLY_SECONDS", "15"))
PORT = int(os.environ.get("PORT", "8080"))
SOAP12 = "application/soap+xml; charset=UTF-8"
E2E = re.compile(r"<(?:\w+:)?EndToEndId>\s*([^<\s]+)\s*</")
AMOUNT = re.compile(r"<(?:\w+:)?Amount[^>]*>\s*([0-9.]+)\s*</")
ENV = ('<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope" '
       'xmlns:ngb="urn:example:ngb:corebank:v1"><soap:Body>{}</soap:Body></soap:Envelope>')

_lock = threading.Lock()
_postings = {}   # e2e_id -> ngb_ref
_journal = []    # WireMock-shaped entries


def _record(body, status):
    with _lock:
        _journal.append({"request": {"url": "/CoreBank/TransferService", "method": "POST", "body": body,
                                     "loggedDate": int(time.time() * 1000)},
                         "response": {"status": status}})


def handle_soap(body):
    """Returns (status, response_xml, delay_seconds)."""
    m = E2E.search(body)
    e2e = m.group(1) if m else None
    if "SubmitTransferRequest" in body:
        amount = (AMOUNT.search(body) or [None, ""])[1]
        if amount.endswith("999"):
            fault = ('<soap:Fault><soap:Code><soap:Value>soap:Sender</soap:Value><soap:Subcode>'
                     '<soap:Value>ngb:InsufficientFunds</soap:Value></soap:Subcode></soap:Code>'
                     '<soap:Reason><soap:Text xml:lang="en">Insufficient funds</soap:Text></soap:Reason></soap:Fault>')
            return 500, ENV.format(fault), 0
        with _lock:
            ref = _postings.setdefault(e2e, "NGB-" + uuid.uuid4().hex[:12].upper())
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
        if self.path == "/__admin/reset":
            with _lock:
                _postings.clear()
                _journal.clear()
            self._send(200, "{}", "application/json")
            return
        status, xml, delay = handle_soap(body)
        _record(body, status)          # logged when received, before any delay (posting already happened)
        if delay:
            time.sleep(delay)
        try:
            self._send(status, xml, SOAP12)
        except (BrokenPipeError, ConnectionResetError):
            pass                        # caller gave up (timeout / reply lost): the posting stands

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    print(f"ngb-mock listening on :{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
