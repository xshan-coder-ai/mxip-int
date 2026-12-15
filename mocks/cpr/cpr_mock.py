#!/usr/bin/env python3
"""Stateful Civic Permits Registry (CPR) mock, SOAP 1.1, standard library only (CH-43, CH-45 LAB-4).

Fictional Class 4 behaviour, chosen by the permit id's suffix so tests are deterministic:
    ...-EXP     RegisterFeePaid rejected, listed code QUOTE_EXPIRED; late registration accepted
    ...-EXPREF  RegisterFeePaid QUOTE_EXPIRED; late registration refused PERMIT_WITHDRAWN
    ...-REF     RegisterFeePaid refused PERMIT_WITHDRAWN (listed in the lab profile only, Q-069)
    ...-SLOW    replies after SLOW_SECONDS (past MI's CPR timeout: ambiguous)
    ...-FAULT   SOAP security fault (ambiguous, CH-41 §5.1)
    ...-ODD     unlisted code WEIRD_CODE (ambiguous)
    other       registered, with a registration reference
CPR deduplicates on the business reference (Q-062 (5)): a second RegisterFeePaid for a registered business
reference answers ALREADY_PAID with the mapped fields. QuoteFee returns a permit-holder name that MX must never
store (T45-15). Every call is journalled for the oracle: GET /__admin/calls; POST /__admin/reset.
POST /__admin/fail-quote {"permit_id": P, "count": N}: the next N QuoteFee calls for P answer a SOAP fault (M14: a
failing test-permit call after a window).
"""
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "8080"))
SLOW_SECONDS = float(os.environ.get("SLOW_SECONDS", "15"))
QUOTE_AMOUNT = os.environ.get("QUOTE_AMOUNT", "25000.000")
NS = "urn:example:cpr:fees:v1"
ENV = ('<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" '
       f'xmlns:cpr="{NS}"><soapenv:Body>{{}}</soapenv:Body></soapenv:Envelope>')
SOAP11 = "text/xml; charset=UTF-8"

_lock = threading.Lock()
_quotes = {}        # quote_ref -> (permit_id, amount, currency, expires)
_registered = {}    # business_ref -> (registration_ref, permit_id, amount, currency)
_calls = []         # oracle journal
_fail_quote = {}    # permit_id -> remaining QuoteFee faults


def tag(body, name):
    m = re.search(rf"<(?:\w+:)?{name}(?:\s[^>]*)?>\s*([^<]*?)\s*</(?:\w+:)?{name}>", body)
    return m.group(1) if m else None


def attr(body, name, a):
    m = re.search(rf"<(?:\w+:)?{name}\s[^>]*{a}=\"([^\"]*)\"", body)
    return m.group(1) if m else None


def fault(code, text):
    return 500, ENV.format(f"<soapenv:Fault><faultcode>{code}</faultcode><faultstring>{text}</faultstring></soapenv:Fault>")


def register_response(op, status, business_ref, permit, amount, currency, code=None, reg_ref=None):
    parts = [f"<cpr:Status>{status}</cpr:Status>"]
    if code:
        parts.append(f"<cpr:Code>{code}</cpr:Code>")
    if reg_ref:
        parts.append(f"<cpr:RegistrationRef>{reg_ref}</cpr:RegistrationRef>")
    parts.append(f"<cpr:BusinessRef>{business_ref}</cpr:BusinessRef><cpr:PermitId>{permit}</cpr:PermitId>"
                 f"<cpr:Amount currency=\"{currency}\">{amount}</cpr:Amount>")
    return 200, ENV.format(f"<cpr:{op}Response>{''.join(parts)}</cpr:{op}Response>")


def handle(body):
    """Returns (status, xml, delay_seconds, operation)."""
    if "QuoteFee" in body and "RegisterFeePaid" not in body:
        permit = tag(body, "PermitId") or ""
        with _lock:
            left = _fail_quote.get(permit, 0)
            if left > 0:
                _fail_quote[permit] = left - 1
        if left > 0:
            return (*fault("soapenv:Server", "service unavailable"), 0, "QuoteFee")
        ref = "CPRQ-" + uuid.uuid4().hex[:10].upper()
        expires = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat(timespec="seconds")
        with _lock:
            _quotes[ref] = (permit, QUOTE_AMOUNT, "IQD", expires)
        xml = (f"<cpr:QuoteFeeResponse><cpr:QuoteRef>{ref}</cpr:QuoteRef><cpr:PermitId>{permit}</cpr:PermitId>"
               f"<cpr:Amount currency=\"IQD\">{QUOTE_AMOUNT}</cpr:Amount><cpr:ExpiresAt>{expires}</cpr:ExpiresAt>"
               f"<cpr:PermitHolderName>Layla Example</cpr:PermitHolderName></cpr:QuoteFeeResponse>")
        return 200, ENV.format(xml), 0, "QuoteFee"
    late = "RequestLateRegistration" in body
    op = "RequestLateRegistration" if late else "RegisterFeePaid"
    if op not in body:
        return (*fault("soapenv:Client", "unknown operation"), 0, "unknown")
    business_ref = tag(body, "BusinessRef") or ""
    permit = tag(body, "PermitId") or ""
    amount = tag(body, "Amount") or ""
    currency = attr(body, "Amount", "currency") or ""
    with _lock:
        done = _registered.get(business_ref)
    if done:
        return (*register_response(op, "ALREADY_PAID", business_ref, done[1], done[2], done[3], "ALREADY_PAID"), 0, op)
    if permit.endswith("-SLOW"):
        delay = SLOW_SECONDS
    else:
        delay = 0
    if permit.endswith("-FAULT"):
        return (*fault("wsse:FailedAuthentication", "The security token could not be authenticated"), 0, op)
    if permit.endswith("-ODD"):
        return (*register_response(op, "REJECTED", business_ref, permit, amount, currency, "WEIRD_CODE"), delay, op)
    if not late and (permit.endswith("-EXP") or permit.endswith("-EXPREF")):
        return (*register_response(op, "REJECTED", business_ref, permit, amount, currency, "QUOTE_EXPIRED"), delay, op)
    if (late and permit.endswith("-EXPREF")) or (not late and permit.endswith("-REF")):
        return (*register_response(op, "REJECTED", business_ref, permit, amount, currency, "PERMIT_WITHDRAWN"), delay, op)
    reg = "CPR-REG-" + uuid.uuid4().hex[:8].upper()
    with _lock:
        _registered[business_ref] = (reg, permit, amount, currency)
    return (*register_response(op, "REGISTERED", business_ref, permit, amount, currency, None, reg), delay, op)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, status, body, ctype):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read(self):
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            parts = []
            while True:
                size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                if size == 0:
                    while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                        pass
                    break
                parts.append(self.rfile.read(size))
                self.rfile.readline()
            return b"".join(parts).decode("utf-8", "replace")
        return self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8", "replace")

    def do_GET(self):
        if self.path.startswith("/__admin/calls"):
            with _lock:
                self._send(200, json.dumps({"calls": list(_calls)}), "application/json")
        elif self.path == "/__admin/health":
            self._send(200, '{"status":"UP"}', "application/json")
        else:
            self._send(404, "", "text/plain")

    def do_POST(self):
        body = self._read()
        if self.path == "/__admin/reset":
            with _lock:
                _quotes.clear()
                _registered.clear()
                _calls.clear()
                _fail_quote.clear()
            self._send(200, "{}", "application/json")
            return
        if self.path == "/__admin/fail-quote":
            req = json.loads(body or "{}")
            with _lock:
                _fail_quote[req.get("permit_id", "")] = int(req.get("count", 1))
            self._send(200, "{}", "application/json")
            return
        status, xml, delay, op = handle(body)
        with _lock:
            _calls.append({"op": op, "business_ref": tag(body, "BusinessRef"), "permit_id": tag(body, "PermitId"),
                           "status": status, "received_ms": int(time.time() * 1000)})
        if delay:
            time.sleep(delay)
        try:
            self._send(status, xml, SOAP11)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    print(f"cpr-mock listening on :{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
