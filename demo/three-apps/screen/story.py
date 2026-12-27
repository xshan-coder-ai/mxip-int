"""Turns the real records of one request into the path that the screen shows.

Input: Orbit Pay's run (what it sent and received), MXIP's records of the payment, the bank's records of the reference.
Output: steps [from, to, tone, title, detail, message, carries] in the order they happened. A step exists only when at least
one app has a record of it. An app that is not running simply adds nothing.
Nodes: psp, tok (token service), gw (gateway), led (ledger), mi (integrator), btok (bank sign-in), core, acc.
"""
import json
import re
import time

GOOD, BAD, WAIT = "ok", "bad", "wait"
PHRASES = {200: "OK", 202: "Accepted", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed",
           409: "Conflict", 422: "Unprocessable", 429: "Too Many Requests", 500: "Server Error", 502: "Bad Gateway", 503: "Service Unavailable"}
ASK_WHY = {"invalid_client": "MXIP does not know this id and secret.", "unauthorized_client": "This client may use client credentials only.",
           "unsupported_grant_type": "There is no such sign-in type.", "invalid_request": "The sign-in type is missing or does not exist.",
           "invalid_scope": "The client asked for a permission it cannot have."}
RULES = {"too-many-decimals": "The amount has too many decimals.", "invalid-amount": "The amount must be above zero.",
         "unsupported-currency": "Only IQD and USD are accepted.", "validation": "Only a permit fee has a quote number, and it needs one.",
         "quote-invalid": "There is no such quote, or it was used.", "idempotency-key-reused": "This request key belongs to another payment.",
         "duplicate-reference": "This payment reference was already used with another key.", "not-found": "This client has no such payment.",
         "in-flight": "The first request with this key is still being handled."}
AT_THE_INTEGRATOR = {"missing-idempotency-key", "invalid-idempotency-key", "schema-validation-failed", "invalid-id"}
BANK_WHY = {"InvalidCreditorAccount": "The bank does not know this account.", "AccountClosed": "The account is closed.",
            "AmountLimitExceeded": "One transfer may be at most 10,000,000 IQD.", "InsufficientFunds": "Orbit Pay’s settlement account there is too low.",
            "TransferNotPermitted": "MXIP may not pay from this account."}
FIELDS = ["op_payment_ref", "amount", "currency", "creditor", "purpose"]
SLOW_MS = 2500


def phrase(status):
    return f"{status} {PHRASES.get(status, '')}".strip()


def money(text):
    whole, _, part = str(text).partition(".")
    return (f"{int(whole):,}" if whole.isdigit() else whole) + ("." + part if part else "")


def explain_form(sent):
    """What is wrong with a request that was refused with 400, in plain words. Same rules as the API's contract."""
    ok = lambda v, rx: isinstance(v, str) and re.fullmatch(rx, v)
    if sent["method"] == "GET":
        return "A tracking number has 26 letters and digits."
    key = next((v for k, v in sent["headers"] if k.lower() == "idempotency-key"), "")
    if not key:
        return "The request key is missing. Without it, a repeat could pay twice."
    if not re.fullmatch(r"(?i)[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", key):
        return "The request key must be a UUID."
    try:
        b = json.loads(sent["body"])
    except ValueError:
        return "The payload is not valid JSON."
    if not isinstance(b, dict):
        return "The payload must be a JSON object."
    if missing := next((f for f in FIELDS if f not in b), None):
        return f"“{missing}” is missing."
    if extra := next((f for f in b if f not in [*FIELDS, "quote_id"]), None):
        return f"The contract does not know the field “{extra}”."
    if not ok(b["op_payment_ref"], r"[A-Za-z0-9._-]{1,64}"):
        return "The reference may hold letters, digits, dots and dashes only."
    if not isinstance(b["amount"], str):
        return "The amount must be in quotes."
    if not ok(b["amount"], r"(0|[1-9][0-9]{0,17})(\.[0-9]{1,6})?"):
        return "The amount must be plain digits, with no sign and no commas."
    if not ok(b["currency"], r"[A-Z]{3}"):
        return "The currency must be three capital letters."
    c = b["creditor"]
    if not isinstance(c, dict) or set(c) != {"ngb_account"} or not ok(c["ngb_account"], r"[A-Z0-9]{6,34}"):
        return "The account number must be 6 to 34 capital letters and digits."
    if b["purpose"] not in ("TRANSFER", "PERMIT_FEE"):
        return "The purpose must be TRANSFER or PERMIT_FEE."
    return "The request does not match the contract."


def gate_reason(a):
    """(words, which check stopped it) for a refusal by the gateway. Checks: 0 genuine, 1 not ended, 2 not cancelled, 3 client
    active, 4 allowed, 5 within its limit. -1: there was no token. None: not about the token."""
    code, t = a["code"], a["token"]
    if code == "900902":
        return "No token was attached.", -1
    if code == "900901":
        if t["cancelled"]:
            return "The token was cancelled.", 2
        if t["ended"]:
            return "The token has expired.", 1
        return ("The token was changed: its signature does not match." if t["looks_real"] else "This is not a token.") if not t["known"] else "The gateway does not accept this token.", 0
    if code in ("900907", "900908", "900909"):
        return f"MXIP has suspended {t['client'] or 'this client'}.", 3
    if code == "900910":
        return "This token may not send payments.", 4
    if code.startswith("9008"):
        return f"{t['client'] or 'The client'} passed its limit for this minute.", 5
    if a["status"] >= 500:
        return "Something went wrong inside MXIP.", None
    if a["status"] == 404:
        return "The gateway has nothing at this address.", None
    if a["status"] == 405:
        return "This method is not offered at this address.", None
    return "", 6


class Story:
    def __init__(self, run, mxip=None, bank=None, name=None, now=None):
        self.name = name or "the bank"
        self.run, self.mxip, self.bank, self.now = run, mxip, bank, now or int(time.time() * 1000)
        self.steps, self.ans, self.ans_at, self.fin, self.stop, self.dec, self.held = [], None, None, None, None, None, False
        self.build()

    def add(self, *s):
        s = list(s) + [""] * (7 - len(s))
        self.steps.append(s)

    def answer(self, tone, s, why, body):
        self.ans, self.ans_at = {"tone": tone, "s": s, "why": why, "body": body}, len(self.steps) - 1

    def result(self):
        done = self.run["done"] or self.held
        return {"run": self.run["id"], "steps": self.steps, "done": done, "ans": self.ans, "ansAt": self.ans_at, "fin": self.fin if done else None,
                "stop": self.stop, "dec": self.dec, "txn": self.run["txn"], "held": self.held}

    # -------------------------------------------------------------- Orbit Pay and the gateway
    def build(self):
        for e in self.run["events"]:
            getattr(self, "on_" + e["kind"].replace("-", "_"), lambda e: None)(e)
        if self.run["txn"] and self.accepted:
            self.payment()

    accepted = False

    def on_ask(self, e):
        self.add("psp", "tok", "go", "Orbit Pay asks for a token", "It shows its client id and secret.", e["text"], "id")

    def on_token(self, e):
        may = "send and read payments" if "payments:write" in e["scope"] else "only read payments" if "payments:read" in e["scope"] else "do nothing here"
        why = f"It may {may}." + (" The made-up permission opens nothing." if "refund" in e["scope"] else "")
        self.add("tok", "psp", GOOD, "The token service returns a token", why, f"{phrase(e['status'])}\n{e['text']}", "token")
        self.answer(GOOD, "200 OK, token received", why + " It is attached to the next request.", e["text"])

    def on_no_token(self, e):
        e, why = {**e, "text": pretty(e["text"])}, ASK_WHY.get(e["error"], "The token service does not accept this.")
        self.add("tok", "psp", BAD, "The token service refuses", why, f"{phrase(e['status'])}\n{e['text']}")
        self.answer(BAD, f"{phrase(e['status'])}, {e['error']}", why, e["text"])

    def on_send(self, e):
        self.request = e
        title = ("Orbit Pay asks for a payment" if e["method"] == "GET" else "Orbit Pay repeats the request with the new token" if e["renewed"]
                 else "Orbit Pay sends the same request again" if any(s[3].startswith("Orbit Pay gets a clear") for s in self.steps)
                 else "Orbit Pay sends the request" + (", token attached" if e["attached"] else ""))
        self.add("psp", "gw", "go", title, "Same request key, so it can never be paid twice." if e["renewed"] else "", e["text"], "token" if e["attached"] else "")

    def on_answer(self, e):
        e = {**e, "text": pretty(e["text"])}
        status, line = e["status"], f"{phrase(e['status'])}\n{e['text']}"
        self.stop, t = 7, e["token"]
        if e["code"].isdigit():                                            # the gateway has its own number for every refusal
            why, self.stop = gate_reason(e)
            why = why or explain_form(self.run["sent"])
            self.add("gw", "psp", BAD, "The gateway refuses the request", why + " Nothing goes further.", line)
            return self.answer(BAD, phrase(status) + (f", code {e['code']}" if len(e["code"]) > 3 else ""), why, e["text"])
        self.add("gw", "gw", GOOD, "The gateway validates the token", "Genuine, not expired, not cancelled, client active, allowed, within its limit.",
                 "Signature   genuine\nExpiry      ends " + (time.strftime("%H:%M:%S UTC", time.gmtime(t["ends"])) if t["ends"] else "?")
                 + f"\nCancelled   no\nClient      {t['client'] or '?'}, active\nPermission  {t['scope']}")
        if status == 503 or e["problem"] in AT_THE_INTEGRATOR:
            why = "The payment cannot be written down, so it is not accepted." if status == 503 else explain_form(self.run["sent"])
            self.add("gw", "mi", GOOD, "The gateway forwards the request", "It adds a signed note: who is calling.", "")
            self.steps[-1][5] = self.request["text"].split("\n")[0] + "\nX-JWT-Assertion: (signed note about the caller)"
            self.add("mi", "gw", BAD, "The ledger does not answer, so the integrator says “not now”" if status == 503 else "The integrator refuses the request", why, line)
            self.add("gw", "psp", BAD, "Orbit Pay gets a clear “no”", why, line)
            return self.answer(BAD, phrase(status), why, e["text"])
        read = e["method"] == "GET"
        if not read:
            self.add("gw", "mi", GOOD, "The gateway forwards the request", "It adds a signed note: who is calling.",
                     self.request["text"].split("\n")[0] + "\nX-JWT-Assertion: (signed note about the caller)")
        if status in (200, 202):
            if read:
                self.add("led", "gw", GOOD, "The ledger looks it up", "", e["text"])
                self.add("gw", "psp", GOOD, "Orbit Pay gets the payment", "Nothing changed.", line)
                return self.answer(GOOD, "200 OK", "Read only. Nothing changed.", e["text"])
            if e["replay"]:
                self.add("led", "gw", GOOD, "The ledger recognises the request key", "There is still only one payment.", "X-MX-Replay: true")
                self.add("gw", "psp", GOOD, "Orbit Pay gets the same tracking number again", "", f"{phrase(status)}\nX-MX-Replay: true\n{e['text']}")
                return self.answer(GOOD, "202 Accepted, the same answer", "The same request again. There is still only one payment.", e["text"])
            self.accepted, self.accepted_at = True, e["at"]
            m = self.mxip or {}
            self.add("mi", "led", GOOD, "The ledger records the payment", "It is on record before any money moves.",
                     f"Payment   {m.get('op_payment_ref', '')}\nAmount    {money(m.get('amount', ''))} {m.get('currency', '')}\nState     RECEIVED\nTracking  {self.run['txn']}")
            self.add("gw", "psp", GOOD, "Orbit Pay gets a tracking number", "MXIP keeps working while Orbit Pay waits.", line)
            return self.answer(GOOD, "202 Accepted", "MXIP has the payment and gave it a tracking number.", e["text"])
        why = RULES.get(e["problem"]) or e["detail"] or "MXIP could not handle the request."
        self.add("led", "gw", BAD, "The ledger refuses", why + " Nothing goes to the bank.", line)
        self.add("gw", "psp", BAD, "Orbit Pay gets a clear “no”", why, line)
        return self.answer(BAD, phrase(status) + (f", {e['problem']}" if e["problem"] else ""), why, e["text"])

    def on_unreachable(self, e):
        self.add("gw", "psp", BAD, "MXIP’s gateway does not answer", "Is MXIP running?", e["text"])
        self.answer(BAD, "No answer", "MXIP’s gateway cannot be reached.", e["text"])

    # -------------------------------------------------------------- MXIP and the bank
    def attempts(self):
        """MXIP's records split into tries: what was sent to the bank, what it answered, and how the ledger wrote it down."""
        tries, after = [], []
        for e in (self.mxip or {}).get("events", []):
            entry = e.get("entry", "")
            if entry == "ATTEMPT_STARTED":
                tries.append({"at": e["at"], "seq": [], "end": None})
            elif e["k"] != "journal" and tries and not tries[-1]["end"]:
                tries[-1]["seq"].append(e)
            elif tries and not tries[-1]["end"] and entry in ("OUTCOME_NOT_SENT", "OUTCOME_COMPLETED", "OUTCOME_REJECTED_BY_BANK", "OUTCOME_AMBIGUOUS", "DISPATCH_DEADLINE"):
                tries[-1]["end"] = e
            elif entry == "INQUIRY_RESOLVED":
                after.append(e)
        return tries, after

    def payment(self):
        tries, after = self.attempts()
        self.sent_msgs = [m for m in (self.bank or {}).get("messages", []) if m["kind"] == "SubmitTransfer"]
        waited = None                                                      # the first try that could not be sent
        for n, t in enumerate(tries):
            failed = t["end"] and t["end"]["entry"] == "OUTCOME_NOT_SENT"
            through = any(e["k"] == "bank-answer" and e.get("http") != "401" for e in t["seq"])
            if waited and not through:
                continue                                                   # the same failure again, or not known yet
            self.one_try(t, again=bool(waited))
            if failed:
                waited = t
                self.not_yet(t["end"]["at"])
        for e in after:
            self.inquiry(e)
        last = next((p for p in reversed(self.run["events"]) if p["kind"] == "poll"), None)
        if last and last.get("state") in ("COMPLETED", "FAILED"):
            self.final(last)
        elif waited and not any(any(e["k"] == "bank-answer" and e.get("http") != "401" for e in t["seq"]) for t in tries):
            refused = "REFUSED" in str(waited["end"]["evidence"].get("fault_code"))
            self.held = bool(self.polls(waited["end"]["at"])) and (refused or self.now - waited["end"]["at"] > 45_000)
            self.fin = {"tone": WAIT, "t": "PENDING", "d": f"{self.name[0].upper() + self.name[1:]} refuses MXIP. The payment waits until that is put right." if refused
                        else f"{self.name[0].upper() + self.name[1:]} does not answer. The payment waits and is tried again."}
            self.dec = {"tone": WAIT, "t": "MXIP was not let in" if refused else "Not reachable", "d": "No transfer was looked at."}
        elif self.run["done"]:
            self.fin = {"tone": WAIT, "t": "PENDING", "d": "There is no final answer yet."}

    def polls(self, since, until=None):
        return [p for p in self.run["events"] if p["kind"] == "poll" and p["at"] >= since and (until is None or p["at"] < until) and p.get("state") == "PENDING"]

    def not_yet(self, since, until=None):
        if p := self.polls(since, until):
            self.add("psp", "gw", "go", "Orbit Pay asks: is it done?", "It uses the same token.", p[0]["sent"], "token")
            self.add("gw", "psp", WAIT, "Orbit Pay hears “not yet”", "", f"{phrase(p[0]['status'])}\n{pretty(p[0]['text'])}")

    def one_try(self, t, again):
        seq, m = t["seq"], self.mxip
        generic = f"SubmitTransferRequest\n  EndToEndId       {m['e2e_id']}\n  Amount           {m['amount']} {m['currency']}\n  CreditorAccount  {m['creditor']}"
        for i, e in enumerate(seq):
            if e["k"] == "bank-auth":
                nxt = seq[i + 1] if i + 1 < len(seq) else None
                self.sign_in(e)
                if e["result"] not in ("NEW", "REUSED", "OFF"):
                    continue
                msg = self.sent_msgs.pop(0) if self.sent_msgs else None
                shut = not nxt and t["end"] and t["end"]["entry"] == "OUTCOME_NOT_SENT"
                old = nxt and nxt.get("http") == "401"
                self.add("mi", "core", "go", "MXIP calls the bank, but its door is closed" if shut else "MXIP sends the transfer with an old bank token" if old
                         else "MXIP tries again, bank token attached" if again else "MXIP sends the transfer, bank token attached",
                         "The connection is refused, so nothing was sent." if shut else "The JSON is now the bank’s own SOAP format.",
                         "POST /CoreBank/TransferService\nAuthorization: Bearer (bank token)\n\n" + (tidy(msg["request"]) if msg else generic), "token")
                if msg and msg["result"] in ("POSTED", "ALREADY_DONE"):
                    self.add("core", "acc", GOOD, "The bank authorises it and moves the money" if msg["result"] == "POSTED" else "The bank recognises the reference",
                             "MXIP may pay from this account, and the amount is within its limit." if msg["result"] == "POSTED" else "It moved this money before, and does not move it again.",
                             (msg["entries"] or "") + f"\nReceipt {msg['ngb_ref']}")
                    self.dec = {"tone": GOOD, "t": f"Accepted, {money(m['amount'])} {m['currency']}", "d": f"Token valid, account permitted. Receipt {msg['ngb_ref']}."}
                over = (nxt or t["end"] or {"at": self.now})["at"]
                if not shut and over - e["at"] > SLOW_MS:
                    self.add("mi", "mi", WAIT, "MXIP waits for the bank", "It waits up to 10 seconds.", "No answer from the bank yet")
                    self.not_yet(e["at"] + SLOW_MS, over)
                self.last_msg = msg
            elif e["k"] == "bank-answer":
                self.bank_answer(e, self.last_msg)
        if t["end"]:
            self.written_down(t["end"])

    last_msg = None

    def sign_in(self, e):
        if e["result"] == "REUSED":
            return self.add("mi", "mi", GOOD, "MXIP still has a bank token, and uses it again", f"The account belongs to {self.name}. No new sign-in is needed.", f"Token at {self.name}: still valid")
        if e["result"] == "OFF":
            return None
        self.add("mi", "btok", "go", "MXIP calls the bank, but its door is closed" if e["result"] == "UNREACHABLE" else f"MXIP signs in to {self.name}",
                 "The connection is refused, so nothing was sent." if e["result"] == "UNREACHABLE" else f"The account belongs to {self.name}. MXIP has its own id and secret there.",
                 "POST /oauth2/token\nAuthorization: Basic (MXIP’s id : secret at the bank)\n\ngrant_type=client_credentials\n&scope=transfers:create", "id")
        if e["result"] == "NEW":
            self.add("btok", "mi", GOOD, "The bank returns a bank token", "MXIP keeps it and uses it again until it ends.",
                     '200 OK\n{\n  "access_token": "…",\n  "token_type": "Bearer",\n  "scope": "transfers:create"\n}', "token")
        elif e["result"] == "REFUSED":
            self.add("btok", "mi", BAD, "The bank refuses MXIP", "The id or secret is not right, or MXIP is suspended.", '401 Unauthorized\n{ "error": "invalid_client" }')
        return None

    def bank_answer(self, e, msg):
        if e["http"] == "401":
            return self.add("core", "mi", BAD, "The bank refuses the token", "It did not look at the transfer. No money has moved.",
                            '401 Unauthorized\nWWW-Authenticate: Bearer error="invalid_token"')
        reply = tidy(msg["reply"]) if msg else ""
        if e["http"] == "200":
            return self.add("core", "mi", GOOD, "The bank answers with a receipt", "", f"200 OK\n{reply}")
        why = BANK_WHY.get(msg["result"] if msg else "", "The bank gave no clear reason.")
        self.dec = {"tone": BAD, "t": "Refused", "d": why}
        return self.add("core", "mi", BAD, "The bank says no", why, f"{phrase(int(e['http'] or 500))}\n{reply}")

    def written_down(self, e):
        m, entry = self.mxip, e["entry"]
        code = str(e["evidence"].get("fault_code") or "").split(":")[-1]
        if entry == "OUTCOME_NOT_SENT":
            self.add("mi", "led", WAIT, "The payment waits", "Nothing was sent, so trying again is safe. MXIP tries every few seconds.",
                     f"Payment  {m['op_payment_ref']}\nState    RECEIVED\nReason   {code}")
        elif entry == "OUTCOME_COMPLETED":
            self.add("mi", "led", GOOD, "The ledger records the result", "The bank’s receipt is the proof.",
                     f"Payment  {m['op_payment_ref']}\nState    COMPLETED\nReceipt  {m['ngb_ref']}")
        elif entry == "OUTCOME_REJECTED_BY_BANK":
            self.add("mi", "led", BAD, "The ledger records “not paid”", "The bank’s reason is kept for support staff.",
                     f"Payment  {m['op_payment_ref']}\nState    FAILED\nReason   {code}")
        else:
            self.add("mi", "led", WAIT, "No clear answer, so the ledger writes “unknown”", "It does not send the transfer again. That could pay twice.",
                     f"Payment  {m['op_payment_ref']}\nState    UNKNOWN\nReason   {code}")

    def inquiry(self, e):
        asked = next((x for x in reversed((self.bank or {}).get("messages", [])) if x["kind"] == "GetTransferStatus" and x["result"] in ("POSTED", "NOT_FOUND")), None)
        yes = e["to"] == "COMPLETED"
        self.add("mi", "core", "go", "MXIP asks the bank: did you move it?", "Asking is safe.", tidy(asked["request"]) if asked else "GetTransferStatusRequest", "token")
        self.add("core", "mi", GOOD if yes else BAD, "The bank says yes, and gives the receipt" if yes else "The bank says it never had this transfer", "", tidy(asked["reply"]) if asked else "")
        self.add("mi", "led", GOOD if yes else BAD, "The ledger records the result", "The truth came from the bank’s own books.",
                 f"Payment  {self.mxip['op_payment_ref']}\nState    {e['to']}" + (f"\nReceipt  {self.mxip['ngb_ref']}" if yes else ""))

    def final(self, p):
        paid = p["state"] == "COMPLETED"
        receipt = (json.loads(p["text"]) if p["text"].startswith("{") else {}).get("ngb_ref")
        self.add("psp", "gw", "go", "Orbit Pay asks for the result, same token", "The gateway validates the token again.", p["sent"], "token")
        self.add("gw", "psp", GOOD if paid else BAD, "Orbit Pay gets the final answer: " + ("paid" if paid else "not paid"),
                 "Back in the JSON format it started with." if paid else "", f"{phrase(p['status'])}\n{pretty(p['text'])}")
        self.fin = {"tone": GOOD if paid else BAD, "t": p["state"], "d": f"The money has arrived. Bank receipt {receipt}." if paid
                    else "The bank said no. The reason is in MXIP and at the bank."}


def pretty(text):
    try:
        return json.dumps({k: v for k, v in json.loads(text).items() if k not in ("created_at", "updated_at", "purpose") and v is not None}, indent=2)
    except (ValueError, AttributeError):
        return text


def tidy(xml):
    """The SOAP body only, one element per line, so that it fits the message panel."""
    body = re.search(r"<(?:\w+:)?Body[^>]*>(.*)</(?:\w+:)?Body>", xml or "", re.S)
    text = re.sub(r"\s+xmlns(:\w+)?=\"[^\"]*\"", "", body[1] if body else xml or "")
    text = re.sub(r">\s+<", "><", text.strip())
    out, depth = [], 0
    for part in re.findall(r"<[^>]+>[^<]*</[^>]+>|<[^>]+>|[^<]+", text):
        if part.startswith("</"):
            depth -= 1
        out.append("  " * max(0, depth) + part)
        if part.startswith("<") and not part.startswith("</") and "</" not in part and not part.endswith("/>"):
            depth += 1
    return "\n".join(out)


def tell(run, mxip=None, bank=None, name=None, now=None):
    return Story(run, mxip, bank, name, now).result()
