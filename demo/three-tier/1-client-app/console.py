"""Tier 1: a newly registered client, using its own id and secret.

One run is one situation: get a token from the gate, attach it to a request, send it, wait for the final answer. Every call
is real. What the client saw is kept as steps; the other tiers add theirs. Secrets and full tokens never enter a step.
"""
import base64
import binascii
import json
import threading
import time
import uuid

from app import GATE, TOKEN_URL, Unreachable, pretty, replay, step

REVOKE_URL = TOKEN_URL.replace("/token", "/revoke")
NOBODY = "01ARZ3NDEKTSV4RRFFQ69G5FAV"            # a well-formed tracking number that does not exist: a harmless question
READ, WRITE = "payments:read", "payments:write"
FORM = "application/x-www-form-urlencoded"
GATE_CODES = {   # WSO2 API Manager's error codes, in plain words
    "900900": "it could not check the token", "900901": "the token is not valid", "900902": "there is no token",
    "900906": "the token is for something else", "900907": "this client's access is switched off",
    "900908": "this client is not signed up for the API", "900909": "this client's access is not approved yet",
    "900910": "the token does not carry the needed permission", "900801": "too many requests", "900802": "too many requests",
    "900803": "too many requests", "900804": "too many requests", "900805": "too many requests", "900806": "too many requests",
}
MIDDLE_WORDS = {
    "missing-idempotency-key": "there is no request key", "invalid-idempotency-key": "the request key has the wrong form",
    "schema-validation-failed": "the form is not filled in properly", "too-many-decimals": "dinars have no such small parts here",
    "idempotency-key-reused": "this request key already belongs to a different payment",
    "not-found": "this client has no such payment", "ledger-unavailable": "the ledger is not answering",
    "duplicate-reference": "this reference was already used",
}


def claims(token):
    """What is written inside a token (not a check: only the gate can check it)."""
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError, binascii.Error):
        return {}


def readable(token):
    c = claims(token)
    when = lambda k: time.strftime("%H:%M:%S UTC", time.gmtime(c[k])) if isinstance(c.get(k), (int, float)) else None
    return json.dumps({k: v for k, v in {"client id": c.get("client_id") or c.get("azp") or c.get("consumerKey"),
                                          "permissions": c.get("scope") or "none", "issued": when("iat"), "expires": when("exp"),
                                          "issued by": c.get("iss")}.items() if v}, indent=2)


def problem(text):
    """(code, words) from an error body of the gate or the middleware."""
    try:
        b = json.loads(text)
    except ValueError:
        return "", ""
    code = str(b.get("code") or (b.get("type") or "").rsplit("/", 1)[-1])
    if code == "400":                                      # the gate compares every request with the API's contract
        return code, "the request key is missing" if "idempotency-key" in text else "the form is not filled in properly"
    return code, GATE_CODES.get(code) or MIDDLE_WORDS.get(code) or b.get("detail") or b.get("message") or ""


def changed(token):
    """The same token with one letter of its signature changed."""
    head, _, sig = token.rpartition(".")
    i = len(sig) // 2
    return f"{head}.{sig[:i]}{'A' if sig[i] != 'A' else 'B'}{sig[i + 1:]}"


class Console:
    def __init__(self, app):
        self.app, self.gate = app, app.gate

    def start(self, b):
        """b: scenario, client {name, id, secret}, account, amount."""
        c = b["client"]
        ref = f"CL-{time.strftime('%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
        p = {"ref": ref, "to": b["account"], "account": b["account"], "amount": str(b["amount"]), "status": "SENDING", "txn": None,
             "receipt": None, "steps": [], "key": str(uuid.uuid4()), "at": int(time.time() * 1000), "held": False, "note": "",
             "console": True, "name": c["name"], "id": c["id"], "secret": c["secret"], "http": None, "sealed": False}
        self.app.payments[ref] = p
        threading.Thread(target=self._run, args=(p, b["scenario"]), daemon=True).start()
        return ref

    def _run(self, p, sid):
        try:
            getattr(self, "s_" + sid.replace("-", "_"), self.s_ok)(p)
        except (Unreachable, KeyError, ValueError, IndexError) as e:
            p["note"] = str(e)
            self._add(p, "lost", 60, "The client gets no usable answer", "The connection to the gate failed, or its answer made no sense.",
                      "The client says what it knows and nothing more.", [{"label": "Technical reason", "body": str(e) or type(e).__name__}], "bad")
            p["status"] = "UNSURE" if p["txn"] else "REFUSED"
        finally:
            p.pop("secret", None)

    def _add(self, p, sid, order, title, plain, why, proof, tone="ok", tier="client", actor=None):
        p["steps"].append(step(sid, order, title, plain, why, proof, tone, tier, actor or p["name"]))

    # -------------------------------------------------------------- 1. the token
    def _ask(self, p, scope=f"{WRITE} {READ}", grant="client_credentials", cid=None, secret=None, extra=""):
        cid, secret = cid or p["id"], secret or p["secret"]
        form = "&".join(x for x in (f"grant_type={grant}" if grant else "", f"scope={scope.replace(' ', '+')}" if scope else "", extra) if x)
        pair = base64.b64encode(f"{cid}:{secret}".encode()).decode()
        status, _, text = self.gate.http("POST", TOKEN_URL, form.encode(), {"Authorization": "Basic " + pair, "Content-Type": FORM})
        sent = {"label": "What the client sent", "body": f"POST /oauth2/token\nAuthorization: Basic (id {cid} and its secret, hidden)\n\n"
                + form.replace("password=guess", "password=(hidden)")}
        try:
            body = json.loads(text)
        except ValueError:
            body = {}
        return status, body, text, sent

    def _token(self, p, sid="token", note="", **kw):
        """Asks for a token and tells both sides of it. Returns the token, or None when the gate refuses."""
        status, body, text, sent = self._ask(p, **kw)
        self._add(p, sid, 0, "The client asks for a token" + note, "It shows its id and secret at the front gate.",
                  "The secret is shown only here. Every later request carries a token instead, which soon expires.", [sent])
        if status == 200 and body.get("access_token"):
            token = body["access_token"]
            safe = {**body, "access_token": token[:14] + "…"}
            self._add(p, sid + "-given", 1, "The gate knows the client and issues a token",
                      f"The id and secret are right. The token works for {body.get('expires_in', '?')} seconds.",
                      "A token is like a day ticket: useful now, worthless soon.",
                      [{"label": "What the gate answered", "body": f"HTTP {status}\n\n{json.dumps(safe, indent=2, ensure_ascii=False)}"},
                       {"label": "What is written inside the token", "body": readable(token)}], tier="middle", actor="WSO2 API Manager")
            return token
        p["http"] = status
        self._add(p, sid + "-refused", 1, "The gate refuses to give a token", self._why_no_token(body),
                  "Without a token there is no way in. The request never reaches the services behind the gate.",
                  [{"label": "What the gate answered", "body": f"HTTP {status}\n\n{pretty(text)}"}], "bad", "middle", "WSO2 API Manager")
        p["status"] = "REFUSED"
        return None

    @staticmethod
    def _why_no_token(body):
        if "Unsupported" in str(body.get("error_description")):
            return "The client asked in a way the gate does not know."
        return {"invalid_client": "It does not recognise this id and secret.",
                "unauthorized_client": "The client is known, but it may not get a token in this way.",
                "invalid_request": "The question is incomplete.", "invalid_scope": "The client asked for a permission it cannot have.",
                "invalid_grant": "What the client offered in exchange for a token is not valid."}.get(
            body.get("error"), "It does not accept the question as asked.")

    # -------------------------------------------------------------- 2. the request
    def _body(self, p, **change):
        b = {"op_payment_ref": p["ref"], "amount": p["amount"], "currency": "IQD", "creditor": {"ngb_account": p["account"]},
             "purpose": "TRANSFER", **change}
        return json.dumps({k: v for k, v in b.items() if v is not None})

    def _send(self, p, token, sid="", title="The client attaches the token and sends the payment", body=None, key="own", auth=None, tell=True):
        """Returns (status, headers, text). Tells what was sent; the caller tells what came back."""
        body = body or self._body(p)
        h = {"Content-Type": "application/json", "X-Correlation-ID": p["ref"]}
        if auth or token:
            h["Authorization"] = auth or "Bearer " + token
        if key:
            h["Idempotency-Key"] = p["key"]
        if tell:
            shown = "(no Authorization header)" if "Authorization" not in h else "Authorization: Basic (id and secret, hidden)" if auth else f"Authorization: Bearer {token[:14]}…"
            self._add(p, "send" + sid, 5, title, f"{p['amount']} IQD to account {self._body_account(body)}, as JSON.",
                      "The token says who is asking. The request key makes sure one payment stays one payment.",
                      [{"label": "What the client sent", "body": "POST /payments/v1/\n" + shown
                        + (f"\nIdempotency-Key: {h['Idempotency-Key']}" if key else "\n(no Idempotency-Key header)") + f"\n\n{pretty(body)}"}])
        return self.gate.http("POST", GATE + "/", body.encode(), h)

    @staticmethod
    def _body_account(body):
        return (json.loads(body).get("creditor") or {}).get("ngb_account", "?")

    def _refused(self, p, status, text, sid=""):
        """Who said no, told from the answer itself: the gate has its own codes, the middleware names its problems."""
        p["http"] = status
        code, words = problem(text)
        came = [{"label": "The answer the client received", "body": f"HTTP {status}\n\n{pretty(text)}"}]
        if code.isdigit():
            at_gate = "The gate checks the token and says no" if status in (401, 403) else "The gate checks the form and says no" if status == 400 else "The gate says no"
            self._add(p, "gate-no" + sid, 10, at_gate, f"Reason: {words or 'see the answer'}. The request stops here.",
                      "The services behind the gate are never troubled by it.", came, "bad", "middle", "WSO2 API Manager")
        else:
            who = "Ledger service" if code in ("idempotency-key-reused", "too-many-decimals", "not-found", "duplicate-reference") else "WSO2 Integrator: MI"
            self._add(p, "middle-no" + sid, 12, "The services say no" if who != "WSO2 Integrator: MI" else "The integrator says no",
                      f"Reason: {words or 'see the answer'}. Nothing goes to the bank.",
                      "The gate let the client in. What it asked for is checked separately.", came, "bad", "middle", who)
        self._add(p, "told" + sid, 45, "The client gets a clear “no”", f"The answer is HTTP {status}, with the reason.",
                  "A clear answer tells the client what to correct.", came, "bad")
        if not sid and not p["txn"]:             # sid: the story goes on; a tracking number: an earlier payment still runs
            p["status"] = "REFUSED"

    def _accepted(self, p, status, headers, text, sid=""):
        p["http"] = status
        p["txn"] = json.loads(text)["mx_txn_id"]
        if p["status"] == "SENDING":
            p["status"] = "PENDING"
        self._add(p, "receipt" + sid, 20, "The client gets a tracking number",
                  f"“We have it”, says the answer, with number {p['txn']}. The bank has not answered yet.",
                  "The client does not have to hold the line while the bank works.",
                  [{"label": "The answer the client received", "body": f"HTTP {status}\n\n{pretty(text)}"}])
        early = self.app.early.pop(p["txn"], None)
        if early:
            self.sealed(p, *early)

    def _final(self, p, token):
        """The client asks for the final answer with the same token until there is one."""
        wait, asked, waiting, end = 1.0, 0, None, time.time() + 150
        while time.time() < end:
            time.sleep(wait)
            status, _, text = self.gate.http("GET", f"{GATE}/{p['txn']}", None, {"Authorization": "Bearer " + token, "X-Correlation-ID": p["ref"]})
            asked += 1
            now = json.loads(text) if status == 200 else {}
            if now.get("status") in ("COMPLETED", "FAILED"):
                paid = now["status"] == "COMPLETED"
                self._add(p, "final", 55, "The client gets the final answer: " + ("paid" if paid else "not paid"),
                          "It asks with its tracking number and the same token. The gate checks the token again, and the ledger "
                          + (f"answers in JSON, with the bank's receipt {now.get('ngb_ref')}." if paid else "answers in JSON that the bank said no."),
                          "The bank's own language never reaches the client.",
                          [{"label": "What the client sent", "body": f"GET /payments/v1/{p['txn']}\nAuthorization: Bearer {token[:14]}…"},
                           {"label": "The final answer (JSON)", "body": f"HTTP {status}\n\n{pretty(text)}"}], "ok" if paid else "bad")
                p["receipt"], p["status"] = now.get("ngb_ref"), now["status"]
                return
            if not waiting:
                self._add(p, "wait", 22, "The client asks, and the answer is “not yet”", "",
                          "The middleware is still waiting for the bank, and says so honestly.",
                          [{"label": "The answer the client received", "body": f"HTTP {status}\n\n{pretty(text)}"}], "wait")
                waiting = p["steps"][-1]
            waiting["plain"] = f"The payment is on its way, but the bank has not answered. Times asked so far: {asked}."
            wait = min(wait * 1.6, 8)
        p["status"], p["note"] = "UNSURE", "no final answer within 150 seconds"

    def sealed(self, p, msg, sig):
        """The signed result also arrives by itself (webhook)."""
        if msg.get("status") not in ("COMPLETED", "FAILED") or p["sealed"]:
            return
        p["sealed"] = True
        self._add(p, "sealed", 50, "The sealed result also arrives by itself", "The middle tier does not wait to be asked. "
                  "It delivers the result too, and the client side checks the seal.",
                  "Two ways to learn the result: if one message is lost, the other remains.",
                  [{"label": "The sealed message", "body": pretty(json.dumps(msg))},
                   {"label": "The seal (HMAC-SHA256)", "body": f"X-MX-Signature: {sig[:26]}…\ngenuine: yes"}])

    def _pay(self, p, token, **kw):
        status, h, text = self._send(p, token, **kw)
        if status != 202:
            return self._refused(p, status, text)
        self._accepted(p, status, h, text)
        return self._final(p, token)

    def _until_refused(self, token, seconds=40):
        """The gate learns about a cancelled token or client in the background. Asks a harmless question until it knows."""
        t0 = time.time()
        while time.time() - t0 < seconds:
            status, _, text = self.gate.http("GET", f"{GATE}/{NOBODY}", None, {"Authorization": "Bearer " + token})
            if status in (401, 403, 429):
                return round(time.time() - t0, 1)
            time.sleep(1)
        return None

    # -------------------------------------------------------------- the situations
    def s_ok(self, p):
        """Also: the bank refuses, is slow, late or closed, and a switched-off client. The difference is not in the client."""
        if token := self._token(p):
            self._pay(p, token)

    def s_token_only(self, p):
        if self._token(p):
            p["http"], p["status"] = 200, "TOKEN"

    def s_wrong_secret(self, p):
        self._token(p, note=", with a wrong secret", secret="not-" + p["secret"][:-1])

    def s_unknown_client(self, p):
        self._token(p, note=", with an id nobody registered", cid="nobody_" + p["id"][7:])

    def s_wrong_grant(self, p):
        self._token(p, note=" with a user's password instead", grant="password", extra="username=layla&password=guess")

    def s_unknown_grant(self, p):
        self._token(p, note=" in a way that does not exist", grant="please")

    def s_no_grant(self, p):
        self._token(p, note=" but forgets to say how", grant=None)

    def s_asks_too_much(self, p):
        """API Manager writes a permission it does not know into the token. Paying needs payments:write, so it does not help."""
        token = self._token(p, note=" and makes up a permission", scope="payments:refund")
        if token:
            self._pay(p, token)

    def s_no_token(self, p):
        self._pay(p, None, title="The client forgets to attach a token")

    def s_secret_as_token(self, p):
        pair = base64.b64encode(f"{p['id']}:{p['secret']}".encode()).decode()
        self._pay(p, None, title="The client sends its id and secret instead of a token", auth="Basic " + pair)

    def s_changed_token(self, p):
        if token := self._token(p):
            self._pay(p, changed(token), title="Somebody changes one letter of the token, then sends it")

    def _expired(self, p):
        """The desk has set this client's tokens to a few seconds. The client uses one after its time is over."""
        if not (token := self._token(p)):
            return None
        left = (claims(token).get("exp") or 0) - time.time()
        if left > 20:
            raise ValueError(f"the token still works for {round(left)} seconds")
        time.sleep(max(0, left) + 1.5)
        return token, *self._send(p, token, title="The token's time is over, and the client still uses it")

    def s_expired_token(self, p):
        if got := self._expired(p):
            token, status, h, text = got
            self._refused(p, status, text) if status != 202 else (self._accepted(p, status, h, text), self._final(p, token))

    def s_renewed_token(self, p):
        if not (got := self._expired(p)):
            return
        token, status, h, text = got
        if status == 202:
            self._accepted(p, status, h, text)
            return self._final(p, token)
        self._refused(p, status, text, "-first")
        if token := self._token(p, sid="again", note=" again"):
            status, h, text = self._send(p, token, sid="-again", title="The client sends the same payment with the new token")
            if status != 202:
                return self._refused(p, status, text)
            self._accepted(p, status, h, text)
            self._final(p, token)

    def s_revoked_token(self, p):
        if not (token := self._token(p)):
            return
        pair = base64.b64encode(f"{p['id']}:{p['secret']}".encode()).decode()
        status, _, _ = self.gate.http("POST", REVOKE_URL, f"token={token}".encode(), {"Authorization": "Basic " + pair, "Content-Type": FORM})
        took = self._until_refused(token)
        self._add(p, "revoke", 2, "The client cancels its own token",
                  "It fears the token was stolen and asks the gate to cancel it. " + (f"The gate stopped accepting it after {took} seconds."
                  if took is not None else "The gate had not stopped accepting it after 40 seconds."),
                  "A stolen token can be stopped before it expires.",
                  [{"label": "What the client sent", "body": f"POST /oauth2/revoke\nAuthorization: Basic (id and secret, hidden)\n\ntoken={token[:14]}…\n\nHTTP {status}"}])
        self._pay(p, token, title="Somebody uses the cancelled token")

    def s_no_permission(self, p):
        if token := self._token(p, note=" that may only read", scope=READ):
            self._pay(p, token, title="The client tries to pay with a token that may only read")

    def s_suspended(self, p):
        if token := self._token(p):
            self._until_refused(token)
            self._pay(p, token)

    def s_quota(self, p):
        if not (token := self._token(p)):
            return
        sent, end = 0, time.time() + 45
        while time.time() < end:
            status, _, _ = self.gate.http("GET", f"{GATE}/{NOBODY}", None, {"Authorization": "Bearer " + token})
            sent += 1
            if status == 429:
                break
            time.sleep(0.25)
        self._add(p, "many", 4, "The client sends far too many requests", f"It asks {sent} questions within seconds. Its limit is 20 a minute.",
                  "One client's mistake must not slow down everybody else.", [{"label": "Questions sent", "body": f"{sent} × GET /payments/v1/{NOBODY}\nthe last answer: HTTP {status}"}], "wait")
        self._pay(p, token, title="Then the client tries to pay")

    def s_no_key(self, p):
        if token := self._token(p):
            self._pay(p, token, title="The client forgets the request key", key=None)

    def s_bad_form(self, p):
        if token := self._token(p):
            self._pay(p, token, title="The client leaves the amount out", body=self._body(p, amount=None))

    def s_amount_rule(self, p):
        if token := self._token(p):
            p["amount"] = p["amount"].split(".")[0] + ".5"
            self._pay(p, token, title="The client sends half a dinar")

    def s_key_reuse(self, p):
        if not (token := self._token(p)):
            return
        status, h, text = self._send(p, token)
        if status != 202:
            return self._refused(p, status, text)
        self._accepted(p, status, h, text)
        other = self._body(p, amount=str(int(p["amount"].split(".")[0]) + 1))
        status, _, text = self._send(p, token, sid="-other", title="The client uses the same request key for another amount", body=other)
        self._refused(p, status, text) if status != 202 else p.update(http=status)
        self._final(p, token)

    def s_twice(self, p):
        if not (token := self._token(p)):
            return
        status, h, text = self._send(p, token)
        if status != 202:
            return self._refused(p, status, text)
        self._accepted(p, status, h, text)
        s2, h2, t2 = self._send(p, token, tell=False)
        same = s2 == 202 and json.loads(t2).get("mx_txn_id") == p["txn"]
        p["http"] = s2
        self._add(p, "again", 21, "The same request, sent again, changes nothing" if same else "The second request was treated differently",
                  "It gets the same tracking number." if same else f"The answer was HTTP {s2}.",
                  "Networks lose answers. A client may always repeat a request with the same key.",
                  [{"label": "The answer to the second request", "body": f"HTTP {s2}\n" + (f"X-MX-Replay: {replay(h2)}\n" if replay(h2) else "") + "\n" + pretty(t2)}],
                  "ok" if same else "bad")
        self._final(p, token)

    def s_not_mine(self, p):
        """Asks for a payment that belongs to Orbit Pay."""
        other = next((x for x in reversed(list(self.app.payments.values())) if x["txn"] and not x.get("console")), None)
        if not other:
            ref, why = self.app.pay("NGB0012345678", "1000")
            other = self.app.payments[ref] if ref else {"txn": None}
            end = time.time() + 20
            while not other["txn"] and time.time() < end:
                time.sleep(0.2)
        if not other["txn"]:
            raise Unreachable("no payment of another client to ask for")
        if not (token := self._token(p)):
            return
        self._add(p, "send", 5, "The client asks for somebody else's payment", f"It guesses the tracking number of an Orbit Pay payment, {other['txn']}.",
                  "A valid token proves who you are. It does not open other people's drawers.",
                  [{"label": "What the client sent", "body": f"GET /payments/v1/{other['txn']}\nAuthorization: Bearer {token[:14]}…"}])
        status, _, text = self.gate.http("GET", f"{GATE}/{other['txn']}", None, {"Authorization": "Bearer " + token, "X-Correlation-ID": p["ref"]})
        self._refused(p, status, text)

    def s_ledger_down(self, p):
        """The ledger is away for a few seconds. The client repeats the same request with the same key."""
        if not (token := self._token(p)):
            return
        status, h, text = self._send(p, token)
        if status != 202:
            self._refused(p, status, text, "-first")
            tries, end = 0, time.time() + 60
            while status != 202 and time.time() < end:
                time.sleep(3)
                tries += 1
                status, h, text = self._send(p, token, tell=False)
            self._add(p, "retry", 19, "The client sends the same request again", f"Same request key, same payment. It goes through after {tries} more {'try' if tries == 1 else 'tries'}."
                      if status == 202 else f"Still HTTP {status} after {tries} tries.",
                      "The answer said “try again with the same key”, so repeating it is safe.",
                      [{"label": "The last answer", "body": f"HTTP {status}\n\n{pretty(text)}"}], "ok" if status == 202 else "bad")
        if status != 202:
            p["http"] = status
            p["status"] = "REFUSED"
            return
        self._accepted(p, status, h, text)
        self._final(p, token)
