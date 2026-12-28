#!/usr/bin/env python3
"""A stand-in for MXIP, for the tests that run without Docker. It answers at the same addresses, and with the same answers, as
WSO2 API Manager, WSO2 Integrator and the ledger did in the real runs. It is NOT part of the demo: only the tests start it.

What it keeps real: it signs in to the real bank app, sends it real SOAP, and keeps payments, keys and references in memory.
"""
import base64
import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
now = lambda: int(time.time() * 1000)
b64 = lambda o: base64.urlsafe_b64encode(json.dumps(o).encode()).decode().rstrip("=")


class Middle:
    def __init__(self, bank_urls, wait=2.0):
        self.banks, self.wait, self.lock = bank_urls, wait, threading.RLock()
        self.clients, self.tokens, self.revoked, self.pays, self.keys, self.refs, self.hits = {}, {}, set(), {}, {}, set(), {}
        self.links = {b: {"secret": f"example-{b.lower()}-secret", "epoch": now()} for b in bank_urls}
        self.held, self.auths, self.away_until = {}, {}, 0

    # ------------------------------------------------------------ API Manager
    def register(self, b):
        name = str(b.get("name") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{2,39}", name):
            return 422, {"error": "Use 3 to 40 letters, digits, spaces or dashes for the name."}
        same = [c for c in self.clients.values() if c["name"] == name]
        if same and not b.get("replace"):
            return 409, {"error": "A client with this name is already registered."}
        for c in same:
            del self.clients[c["client_id"]]
        c = {"name": name, "may": b["may"], "limit": b.get("limit", "none"), "client_id": secrets.token_urlsafe(20).replace("-", "x").replace("_", "y"), "state": "on", "at": now(), "secret": secrets.token_hex(16), "life": 3600}
        self.clients[c["client_id"]] = c
        return 200, {**self.public(c), "secret": c["secret"]}

    public = staticmethod(lambda c: {k: c[k] for k in ("name", "may", "limit", "client_id", "state", "at")})

    def oauth(self, authorization, form):
        cid, _, secret = base64.b64decode((authorization or " ").split(" ")[-1]).decode().partition(":")
        c, ask = self.clients.get(cid), dict(urllib.parse.parse_qsl(form))
        if not c or c["secret"] != secret:
            return 401, {"error": "invalid_client", "error_description": "Client Authentication failed."}
        if ask.get("grant_type") == "password":
            return 400, {"error": "unauthorized_client"}
        if ask.get("grant_type") != "client_credentials":
            return 400, {"error": "invalid_request"}
        scope = " ".join(x for x in sorted(ask["scope"].split()) if x != "payments:write" or c["may"] == "pay")
        t = f"{b64({'alg': 'RS256'})}.{b64({'client_id': cid, 'scope': scope, 'exp': int(time.time()) + c['life'], 'jti': uuid.uuid4().hex, 'iss': 'https://localhost:9443/oauth2/token', 'aud': cid, 'filler': 'x' * 300})}.{secrets.token_urlsafe(256)}"
        self.tokens[t] = (cid, scope, time.time() + c["life"])
        return 200, {"access_token": t, "scope": scope, "token_type": "Bearer", "expires_in": c["life"]}

    def gate(self, method, path, h, body):
        no = lambda s, code, words: (s, {"code": code, "message": words, "description": words}, {})
        m = re.fullmatch(r"/payments/v1/([^/]*)", path) or re.fullmatch(r"/payments/v1()", path)
        if not m:
            return no(404, "404", "Not Found")
        if (method == "POST") == bool(m[1]):
            return no(405, "405", "Method Not Allowed")
        kind, _, t = (h.get("Authorization") or "").partition(" ")
        if kind != "Bearer":
            return no(401, "900902", "Missing Credentials")
        cid, scope, ends = self.tokens.get(t, (None, "", 0))
        c = self.clients.get(cid)
        if not c or ends <= time.time() or t in self.revoked:
            return no(401, "900901", "Invalid Credentials")
        if c["state"] == "off":
            return no(401, "900907", "The requested API is temporarily blocked")
        if ("payments:write" if method == "POST" else "payments:read") not in scope:
            return no(403, "900910", "The access token does not allow you to access the requested resource")
        window = int(time.time() // 60)
        self.hits[cid, window] = self.hits.get((cid, window), 0) + 1
        if c["limit"] == "trial" and self.hits[cid, window] > 20:
            return no(429, "900804", "Message throttled out")
        problem = lambda s, k, d="": (s, {"type": "https://api.mx.example/problems/" + k, "title": k, "status": s, "detail": d}, {"Retry-After": "2"} if s == 503 else {})
        if self.away_until > time.time():
            return problem(503, "ledger-unavailable", "retry with the same Idempotency-Key")
        return self.read(cid, m[1], no, problem) if method == "GET" else self.accept(cid, h, body, no, problem)

    # ------------------------------------------------------------ the ledger
    def read(self, cid, txn, no, problem):
        if not re.fullmatch(r"[0-7][0-9A-HJKMNP-TV-Z]{25}", txn):
            return no(400, "400", "Bad Request")
        p = self.pays.get(txn)
        if not p or p["cid"] != cid:
            return problem(404, "not-found", "no such payment")
        s = {"COMPLETED": "COMPLETED", "FAILED": "FAILED"}.get(p["state"], "PENDING")
        return 200, {"mx_txn_id": txn, "op_payment_ref": p["ref"], "status": s, "amount": p["amount"], "currency": p["currency"], "purpose": "TRANSFER", "ngb_ref": p["ngb_ref"],
                     "created_at": "2026-12-28T00:00:00Z", "updated_at": "2026-12-28T00:00:00Z"}, {}

    def accept(self, cid, h, body, no, problem):
        import story_rules
        key = h.get("Idempotency-Key")
        words = story_rules.explain_form({"method": "POST", "headers": [["Idempotency-Key", key or ""]], "body": body})
        if words != "The request does not match the contract.":
            return problem(400, "invalid-idempotency-key") if key and "UUID" in words else no(400, "400", "Bad Request")
        b = json.loads(body)
        mark = (cid, key)
        with self.lock:
            if mark in self.keys:
                same, out = self.keys[mark]
                return (*out[:2], {"X-MX-Replay": "true"}) if same == b else problem(422, "idempotency-key-reused", "this key was used with a different request")
            most = {"IQD": 0, "USD": 2}.get(b["currency"])
            rule = ("unsupported-currency" if most is None else "invalid-amount" if float(b["amount"]) == 0 else "too-many-decimals" if len(b["amount"].partition(".")[2]) > most
                    else "validation" if b["purpose"] == "PERMIT_FEE" or "quote_id" in b else None)
            if rule:
                out = problem(422, rule)
            elif (cid, b["op_payment_ref"]) in self.refs:
                return problem(409, "duplicate-reference")
            else:
                txn = "01" + "".join(secrets.choice(ALPHABET) for _ in range(24))
                p = {"txn": txn, "cid": cid, "ref": b["op_payment_ref"], "amount": b["amount"], "currency": b["currency"], "creditor": b["creditor"]["ngb_account"], "state": "RECEIVED", "ngb_ref": None, "events": []}
                self.pays[txn] = p
                self.refs.add((cid, p["ref"]))
                self.journal(p, "ACCEPTED", None, "RECEIVED")
                threading.Thread(target=self.dispatch, args=(p,), daemon=True).start()
                out = (202, {"mx_txn_id": txn, "op_payment_ref": p["ref"], "status": "PENDING"}, {})
            self.keys[mark] = (b, out)
            return out

    def journal(self, p, entry, old, new, **evidence):
        p["events"].append({"k": "journal", "at": now(), "entry": entry, "from": old, "to": new, "evidence": evidence})
        p["state"] = new

    # ------------------------------------------------------------ the integrator
    def sign_in(self, bank):
        link, held = self.links[bank], self.held.get(bank)
        if held and held[1] == link["epoch"]:
            return "REUSED"
        pair = base64.b64encode(f"mxip-middleware:{link['secret']}".encode()).decode()
        self.held[bank] = None
        status, out = self.call(bank, "/oauth2/token", b"grant_type=client_credentials&scope=transfers%3Acreate", {"Authorization": "Basic " + pair, "Content-Type": "application/x-www-form-urlencoded"}, 4)
        if status == 200:
            self.held[bank] = (json.loads(out)["access_token"], link["epoch"])
        return "NEW" if status == 200 else "REFUSED" if status else "UNREACHABLE"

    def call(self, bank, path, data, headers, seconds):
        try:
            with urllib.request.urlopen(urllib.request.Request(self.banks[bank] + path, data=data, headers=headers), timeout=seconds) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()
        except TimeoutError:
            return -1, ""
        except OSError as e:
            return (-1 if isinstance(getattr(e, "reason", None), TimeoutError) else 0), ""

    def soap(self, bank, kind, inside):
        xml = (f'<?xml version="1.0"?><soapenv:Envelope xmlns:soapenv="http://www.w3.org/2003/05/soap-envelope"><soapenv:Body><ngb:{kind}Request xmlns:ngb="urn:example:ngb:corebank:v1">{inside}</ngb:{kind}Request></soapenv:Body></soapenv:Envelope>')
        return self.call(bank, "/CoreBank/TransferService", xml.encode(), {"Authorization": "Bearer " + (self.held.get(bank) or ("",))[0], "Content-Type": "application/soap+xml"}, self.wait)

    def dispatch(self, p):
        for _ in range(200):
            time.sleep(0.05)
            if self.attempt(p):
                return
            time.sleep(1.0)

    def attempt(self, p):
        self.journal(p, "ATTEMPT_STARTED", "RECEIVED", "SUBMITTING")
        bank = next((b for b in self.banks if p["creditor"].startswith(b)), "NGB")
        log = lambda **e: p["events"].append({"at": now(), "bank": bank, **e})
        for _ in range(2):
            how = self.sign_in(bank)
            self.auths[bank] = {"at": now(), "result": how}
            log(k="bank-auth", result=how)
            if how in ("REFUSED", "UNREACHABLE"):
                self.journal(p, "OUTCOME_NOT_SENT", "SUBMITTING", "RECEIVED", fault_code="bank-auth-" + how)
                return False
            status, out = self.soap(bank, "SubmitTransfer", f"<ngb:EndToEndId>MXE{p['txn']}</ngb:EndToEndId><ngb:Amount currency=\"{p['currency']}\">{p['amount']}</ngb:Amount><ngb:CreditorAccount>{p['creditor']}</ngb:CreditorAccount>")
            if status > 0:
                log(k="bank-answer", http=str(status))
            if status != 401:
                break
            self.held[bank] = None
        fault = re.search(r"ngb:(\w+)</soap:Value>", out)
        if status == 0 or status == 401:
            self.journal(p, "OUTCOME_NOT_SENT", "SUBMITTING", "RECEIVED", fault_code="transport-101503")
            return False
        if status == 200:
            p["ngb_ref"] = re.search(r"NgbRef>([^<]+)<", out)[1]
            self.journal(p, "OUTCOME_COMPLETED", "SUBMITTING", "COMPLETED")
        elif fault:
            self.journal(p, "OUTCOME_REJECTED_BY_BANK", "SUBMITTING", "FAILED", fault_code="ngb:" + fault[1])
        else:
            self.journal(p, "OUTCOME_AMBIGUOUS", "SUBMITTING", "UNKNOWN", fault_code="transport-101504")
            time.sleep(1.5)
            _, out = self.soap(bank, "GetTransferStatus", f"<ngb:EndToEndId>MXE{p['txn']}</ngb:EndToEndId>")
            ref = re.search(r"NgbRef>([^<]+)<", out)
            p["ngb_ref"] = ref and ref[1]
            self.journal(p, "INQUIRY_RESOLVED", "UNKNOWN", "COMPLETED" if ref else "FAILED")
        return True

    # ------------------------------------------------------------ MXIP's console
    def console(self, method, path, b):
        if path == "/api/state":
            words = {"NEW": "token", "REUSED": "token", "REFUSED": "refused", "UNREACHABLE": "unreachable"}
            links = {b: {"secret": k["secret"], "state": words[self.auths[b]["result"]] if b in self.auths and self.auths[b]["at"] >= k["epoch"] else "ready"} for b, k in self.links.items()}
            return 200, {"clients": [self.public(c) for c in self.clients.values()], "ledger_away": self.away_until > time.time(), "banks": links}
        if m := re.fullmatch(r"/api/payment/(\w+)", path):
            p = self.pays.get(m[1])
            return (200, {"mx_txn_id": p["txn"], "op_payment_ref": p["ref"], "amount": p["amount"], "currency": p["currency"], "creditor": p["creditor"], "state": p["state"], "ngb_ref": p["ngb_ref"],
                          "e2e_id": "MXE" + p["txn"], "events": p["events"]}) if p else (404, {"error": "not found"})
        if path == "/api/clients":
            return self.register(b)
        if m := re.fullmatch(r"/api/clients/([^/]+)/([a-z-]+)", path):
            c = self.clients[m[1]]
            if m[2] in ("on", "off"):
                c["state"] = m[2]
            elif m[2] == "token-life":
                c["life"] = b["seconds"]
            elif m[2] == "new-secret":
                c["secret"] = secrets.token_hex(16)
                return 200, {**self.public(c), "secret": c["secret"]}
            return 200, self.public(c)
        if m := re.fullmatch(r"/api/bank-link/(\w+?)(/test|/fresh)?", path):
            bank = m[1]
            if m[2] != "/test":
                self.links[bank] = {"secret": b.get("secret", self.links[bank]["secret"]), "epoch": now()}
            if m[2] != "/fresh":
                keep, self.held[bank] = self.held.get(bank), None
                how, self.held[bank] = self.sign_in(bank), keep
                return 200, {"result": {"NEW": "accepted", "REFUSED": "refused"}.get(how, "unreachable")}
        if path == "/api/ledger":
            self.away_until = time.time() + b["seconds"]
        return 200, {"ok": True}


def serve(middle, port, kind):
    class H(BaseHTTPRequestHandler):
        def go(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
            extra = {}
            if kind == "console":
                status, out = middle.console(self.command, self.path, json.loads(raw or "{}"))
            elif self.path == "/oauth2/revoke":
                middle.revoked.add(raw.partition("=")[2])
                status, out = 200, {}
            elif self.path == "/oauth2/token":
                status, out = middle.oauth(self.headers.get("Authorization"), raw)
            else:
                status, out, extra = middle.gate(self.command, self.path, self.headers, raw)
            data = json.dumps(out).encode()
            self.send_response(status)
            for k, v in {**extra, "Content-Type": "application/json", "Content-Length": str(len(data))}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)
        do_GET = do_POST = go
        log_message = lambda *a: None
    s = ThreadingHTTPServer(("127.0.0.1", port), H)
    s.daemon_threads = True
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s
