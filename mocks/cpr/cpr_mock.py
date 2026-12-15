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

WS-Security (CH-41 §5.1, U-100; M16): with CPR_WSSEC_CERT set (the certificate MX registered with CPR), every call
must carry a wsse:Security header: Timestamp (fresh, 5 min skew) and an XML Signature (RSA-SHA256, exclusive C14N,
SHA-256) over the Timestamp and the Body, made with that certificate's key. Otherwise a SOAP security fault (500):
wsse:InvalidSecurity (missing or malformed), wsse:MessageExpired, wsse:FailedAuthentication (bad signature or key).
Each journalled call records "signature" (valid | missing | invalid | expired | untrusted | unchecked) and
"signature_valid" (signed with MX's registered key). POST /__admin/trust {"mode": "foreign"} simulates CPR holding a
different key for MX (runbook "unregistered key"); {"mode": "registered"} restores it. Calls with X-Lab-Direct: 1 are
the lab's own negative tests (journalled with lab_direct). Needs lxml and cryptography (compose installs them).
"""
import json
import os
import re
import threading
import time
import uuid
import base64
import hashlib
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
_trust = {"mode": "registered"}
_last_signed = {"raw": None}

WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
DSIG = "http://www.w3.org/2000/09/xmldsig#"
SOAPENV = "http://schemas.xmlsoap.org/soap/envelope/"
EXC_C14N = "http://www.w3.org/2001/10/xml-exc-c14n#"
RSA_SHA256 = "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256"
SHA256 = "http://www.w3.org/2001/04/xmlenc#sha256"
SKEW = timedelta(minutes=5)
CERT_PATH = os.environ.get("CPR_WSSEC_CERT", "")
try:
    from lxml import etree as LET
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    WSSEC_LIBS = True
except ImportError:          # k8s lab image without the libraries: verification off
    WSSEC_LIBS = False
REGISTERED_DER = None
if CERT_PATH and WSSEC_LIBS:
    with open(CERT_PATH, "rb") as f:
        REGISTERED_DER = x509.load_pem_x509_certificate(f.read()).public_bytes(serialization.Encoding.DER)
ENFORCE = REGISTERED_DER is not None


def _ts(text):
    return datetime.fromisoformat((text or "").strip().replace("Z", "+00:00"))


def verify_wssec(raw, registered_der, now=None):
    """(status, signature_valid): status valid|missing|invalid|expired|untrusted; signature_valid means signed with
    registered_der's key over a Timestamp and the SOAP Body (exclusive C14N, RSA-SHA256, SHA-256 digests)."""
    now = now or datetime.now(timezone.utc)
    try:
        doc = LET.fromstring(raw, LET.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))
    except LET.XMLSyntaxError:
        return "invalid", False
    q = lambda ns, n: "{%s}%s" % (ns, n)
    header = doc.find(q(SOAPENV, "Header"))
    body = doc.find(q(SOAPENV, "Body"))
    sec = header.find(q(WSSE, "Security")) if header is not None else None
    if sec is None or body is None:
        return "missing", False
    token, ts, sig = sec.find(q(WSSE, "BinarySecurityToken")), sec.find(q(WSU, "Timestamp")), sec.find(q(DSIG, "Signature"))
    if token is None or ts is None or sig is None:
        return "missing", False
    try:
        der = base64.b64decode("".join((token.text or "").split()))
        cert = x509.load_der_x509_certificate(der)
        si = sig.find(q(DSIG, "SignedInfo"))
        if si.find(q(DSIG, "CanonicalizationMethod")).get("Algorithm") != EXC_C14N \
                or si.find(q(DSIG, "SignatureMethod")).get("Algorithm") != RSA_SHA256:
            return "invalid", False
        ids = {}
        for el in doc.iter():
            i = el.get(q(WSU, "Id"))
            if i is not None:
                if i in ids:
                    return "invalid", False            # duplicate ids: wrapping attempt
                ids[i] = el
        covered = set()
        for ref in si.findall(q(DSIG, "Reference")):
            uri = ref.get("URI") or ""
            el = ids.get(uri[1:]) if uri.startswith("#") else None
            transforms = [t.get("Algorithm") for t in ref.iter(q(DSIG, "Transform"))]
            if el is None or transforms != [EXC_C14N] or ref.find(q(DSIG, "DigestMethod")).get("Algorithm") != SHA256:
                return "invalid", False
            digest = base64.b64encode(hashlib.sha256(LET.tostring(el, method="c14n", exclusive=True, with_comments=False)).digest()).decode()
            if digest != "".join((ref.find(q(DSIG, "DigestValue")).text or "").split()):
                return "invalid", False
            covered.add(id(el))
        if id(body) not in covered or id(ts) not in covered:
            return "invalid", False
        sigval = base64.b64decode("".join((sig.find(q(DSIG, "SignatureValue")).text or "").split()))
        cert.public_key().verify(sigval, LET.tostring(si, method="c14n", exclusive=True, with_comments=False),
                                 padding.PKCS1v15(), hashes.SHA256())
    except Exception:
        return "invalid", False
    signed_by_mx = registered_der is not None and der == registered_der
    created, expires = _ts(ts.findtext(q(WSU, "Created"))), _ts(ts.findtext(q(WSU, "Expires")))
    if now + SKEW < created or now > expires + SKEW:
        return "expired", signed_by_mx
    if not signed_by_mx:
        return "untrusted", False
    return "valid", True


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
        elif self.path == "/__admin/last-signed":
            with _lock:
                raw = _last_signed["raw"]
            self._send(200 if raw else 404, raw or "", SOAP11)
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
        if self.path == "/__admin/trust":
            req = json.loads(body or "{}")
            with _lock:
                _trust["mode"] = "foreign" if req.get("mode") == "foreign" else "registered"
            self._send(200, json.dumps(_trust), "application/json")
            return
        sig_status, sig_valid = verify_wssec(body.encode("utf-8"), REGISTERED_DER) if WSSEC_LIBS else ("unchecked", False)
        with _lock:
            trust = _trust["mode"]
        if ENFORCE and sig_status == "valid" and trust == "foreign":
            sig_status = "untrusted"
        if ENFORCE and sig_status != "valid":
            code = {"missing": "wsse:InvalidSecurity", "expired": "wsse:MessageExpired"}.get(sig_status, "wsse:FailedAuthentication")
            status, xml = fault(code, "WS-Security: " + sig_status)
            delay, op = 0, next((o for o in ("RequestLateRegistration", "RegisterFeePaid", "QuoteFee") if o in body), "unknown")
        else:
            if sig_status == "valid":
                with _lock:
                    _last_signed["raw"] = body
            status, xml, delay, op = handle(body)
        with _lock:
            _calls.append({"op": op, "business_ref": tag(body, "BusinessRef"), "permit_id": tag(body, "PermitId"),
                           "status": status, "received_ms": int(time.time() * 1000), "signature": sig_status,
                           "signature_valid": sig_valid, "lab_direct": self.headers.get("X-Lab-Direct") == "1"})
        if delay:
            time.sleep(delay)
        try:
            self._send(status, xml, SOAP11)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    print(f"cpr-mock listening on :{PORT}; WS-Security {'enforced' if ENFORCE else 'not enforced'}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
