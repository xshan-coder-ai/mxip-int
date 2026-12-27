"""The 53 cases: what each one asks for, how the three apps are prepared for it, and what must come out.

A case is prepared only with the controls that the apps' own panels offer. Nothing is simulated: afterwards Orbit Pay sends a
real request, and the screen shows whatever really happens.
"""
import json

KARIM, CLOSED, NOWHERE = "NGB0012345678", "NGB0034567890", "NGB0099999999"
UNKNOWN_TXN = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
CLIENTS = {"Orbit Pay": "none", "Blue Shop": "none", "Tigris Wallet": "trial"}      # name -> request limit
START, ASK, ENDS, TOKEN, FORM, RULES, BANK, MANY = ("Start here", "Asking for a token", "Tokens that end", "Token", "Payload and headers",
                                              "Payment rules", "Bank", "Several banks")


def C(cid, group, name, status, code="", final=None, moved=0, **how):
    return {"id": cid, "group": group, "name": name, "expect": {"status": status, "code": code, "final": final, "moved": moved}, **how}


# status/code: Orbit Pay's (last) direct answer. final: the final answer. moved: how often the bank moved money for the reference
CASES = [
    C("ok", START, "A payment that works", 202, final="COMPLETED", moved=1),
    C("get", START, "Read a payment", 200, read="own", write=False),
    C("a1", ASK, "Wrong secret", 401, "invalid_client", ask={"secret": "wrong-secret"}),
    C("a2", ASK, "Unknown client id", 401, "invalid_client", ask={"id": "Nobody123456789"}),
    C("a3", ASK, "Password sign-in, not allowed", 400, "unauthorized_client", ask={"grant": "pw"}),
    C("a4", ASK, "Sign-in type does not exist", 400, "invalid_request", ask={"grant": "odd"}),
    C("a5", ASK, "Sign-in type is missing", 400, "invalid_request", ask={"grant": "no"}),
    C("a6", ASK, "Made-up permission", 403, "900910", ask={"write": False, "refund": True}, then_pay=True),
    C("e1", ENDS, "Token ended, Orbit Pay renews it", 202, final="COMPLETED", moved=1, token="Old token", renew=True),
    C("e2", ENDS, "MXIP reuses its bank token", 202, final="COMPLETED", moved=1, bank_token="valid"),
    C("e3", ENDS, "Bank token ended, MXIP renews it", 202, final="COMPLETED", moved=1, bank_token="ended"),
    C("t1", TOKEN, "No token attached", 401, "900902", auth="none"),
    C("t2", TOKEN, "Id and secret in place of a token", 401, "900902", auth="basic"),
    C("t3", TOKEN, "Made-up token", 401, "900901", text="let-me-in"),
    C("t4", TOKEN, "Token with one letter changed", 401, "900901", token="Current token", change=True),
    C("t5", TOKEN, "Token has expired", 401, "900901", token="Old token"),
    C("t6", TOKEN, "Token was cancelled", 401, "900901", token="Cancelled token"),
    C("t7", TOKEN, "Read-only token used to pay", 403, "900910", write=False),
    C("t8", TOKEN, "Client is suspended", 401, "900907", token="Blue Shop’s token"),
    C("t9", TOKEN, "Too many requests", 429, "900804", token="Tigris Wallet’s token"),
    C("f1", FORM, "No request key", 400, nokey=True),
    C("f2", FORM, "Request key has the wrong form", 400, key="12345"),
    C("f3", FORM, "Payload is not JSON", 400, body="pay Karim 250000 please"),
    C("f4", FORM, "Amount is missing", 400, sub=['  "amount": "250000",\n', ""]),
    C("f5", FORM, "Amount is a number, not text", 400, sub=['"250000"', "250000"]),
    C("f6", FORM, "Amount is negative", 400, sub=["250000", "-250000"]),
    C("f7", FORM, "Account number is too short", 400, sub=[KARIM, "NGB1"]),
    C("f8", FORM, "Unknown extra field", 400, sub=['  "purpose"', '  "tip": "5000",\n  "purpose"']),
    C("f9", FORM, "Unknown purpose", 400, sub=["TRANSFER", "GIFT"]),
    C("r1", RULES, "Half a dinar", 422, "too-many-decimals", sub=["250000", "250000.5"]),
    C("r2", RULES, "Amount is zero", 422, "invalid-amount", sub=['"250000"', '"0"']),
    C("r3", RULES, "Currency not accepted", 422, "unsupported-currency", sub=["IQD", "EUR"]),
    C("r4", RULES, "Permit fee without its quote", 422, "validation", sub=["TRANSFER", "PERMIT_FEE"]),
    C("r5", RULES, "Same request sent twice", 202, moved=1, before=True),
    C("r6", RULES, "One request key for two payments", 422, "idempotency-key-reused", moved=1, before=True, sub=["250000", "300000"]),
    C("r7", RULES, "Same reference with a new key", 409, "duplicate-reference", moved=1, before=True, newkey=True),
    C("r8", RULES, "Tracking number does not exist", 404, "not-found", read="unknown"),
    C("r9", RULES, "Another client’s payment", 404, "not-found", read="other"),
    C("r10", RULES, "Ledger is away for a moment", 202, final="COMPLETED", moved=1, world="ledger", again=True),
    C("b1", BANK, "Receiving account is closed", 202, final="FAILED", sub=[KARIM, CLOSED]),
    C("b2", BANK, "Receiving account does not exist", 202, final="FAILED", sub=[KARIM, NOWHERE]),
    C("b3", BANK, "Above the bank’s limit", 202, final="FAILED", sub=["250000", "10000001"]),
    C("b4", BANK, "Not enough money at the bank", 202, final="FAILED", world="poor"),
    C("b5", BANK, "MXIP may not use this account", 202, final="FAILED", world="forbid"),
    C("b6", BANK, "Bank refuses MXIP’s secret", 202, final="PENDING", world="secret"),
    C("b7", BANK, "Bank answers slowly", 202, final="COMPLETED", moved=1, world="slow"),
    C("b8", BANK, "Bank is closed", 202, final="COMPLETED", moved=1, world="closed"),
    C("b9", BANK, "Money moves, but the answer is lost", 202, final="COMPLETED", moved=1, world="late"),
    C("m1", MANY, "Pay an Eastbridge account", 202, final="COMPLETED", moved=1, bank="EBB"),
    C("m2", MANY, "Pay a Cedar Valley account", 202, final="COMPLETED", moved=1, bank="CVB"),
    C("m3", MANY, "One bank is closed, another still pays", 202, final="COMPLETED", moved=1, bank="EBB", other_closed="NGB"),
    C("m4", MANY, "Only one bank refuses MXIP", 202, final="PENDING", bank="EBB", world="secret"),
    C("m5", MANY, "Closed account at Cedar Valley", 202, final="FAILED", bank="CVB", sub=["CVB0077889900", "CVB0099001122"]),
]
OPEN_ACCOUNT = {"NGB": KARIM, "EBB": "EBB0011223344", "CVB": "CVB0077889900"}                 # who is paid, unless a case says otherwise
CLOSED_ACCOUNT = {"NGB": CLOSED, "EBB": "EBB0033445566", "CVB": "CVB0099001122"}
BY_ID = {c["id"]: c for c in CASES}


class Stuck(Exception):
    """A case cannot be prepared. The text is for the audience."""


def payload(ref, amount="250000", account=KARIM):
    return json.dumps({"op_payment_ref": ref, "amount": amount, "currency": "IQD", "creditor": {"ngb_account": account},
                       "purpose": "TRANSFER"}, indent=2)


def headers(ref, key, nokey=False):
    return [{"k": "Content-Type", "v": "application/json", "on": True}, {"k": "Idempotency-Key", "v": key, "on": not nokey},
            {"k": "X-Correlation-ID", "v": ref, "on": True}]


class Director:
    """Prepares the apps. apps: a function (app, method, path, body=None, seconds=..) -> (status, answer)."""

    def __init__(self, apps, wait, names):
        self.apps, self.wait, self.names, self.setup = apps, wait, names, {"ready": False, "text": "Waiting for Orbit Pay and MXIP."}

    def ask(self, app, path, body=None, seconds=30):
        status, out = self.apps(app, "GET" if body is None else "POST", path, body, seconds)
        if status != 200:
            name = self.names[app]
            raise Stuck(f"{name} is not running. Start it, then try again." if status == 0 else out.get("error") or f"{name} answered with {status}.")
        return out

    # -------------------------------------------------------------- once: clients and tokens to try
    def set_up(self):
        """Registers the three clients at MXIP and gives Orbit Pay their ids, secrets and first tokens. Safe to repeat."""
        orbit, mxip = self.ask("Orbit Pay", "/api/state"), self.ask("MXIP", "/api/state")
        for name, limit in CLIENTS.items():
            mine, theirs = by(orbit["clients"], name), by(mxip["clients"], name)
            if not mine or not theirs or mine["id"] != theirs["client_id"] or not self.token(mine):
                self.say(f"Registering {name} at MXIP…")
                made = self.ask("MXIP", "/api/clients", {"name": name, "may": "pay", "limit": limit, "replace": True}, 120)
                self.ask("Orbit Pay", "/api/client", {"name": name, "id": made["client_id"], "secret": made["secret"]})
                self.token(made | {"id": made["client_id"]})
        orbit = self.ask("Orbit Pay", "/api/state")
        c = by(orbit["clients"], "Orbit Pay")
        have = {t["name"] for t in orbit["tokens"]}
        if "Cancelled token" not in have:
            self.say("Getting a token and cancelling it…")
            self.token(c)
            self.ask("Orbit Pay", "/api/cancel", {"token": self.value("Current token")}, 90)
        if "Old token" not in have:
            self.say("Getting a token that ends after a few seconds…")
            self.ask("MXIP", f"/api/clients/{c['id']}/token-life", {"seconds": 6}, 60)
            try:
                self.token(c, keep_as="Old token")
            finally:
                self.ask("MXIP", f"/api/clients/{c['id']}/token-life", {"seconds": 3600}, 60)
        if not any(p["client"] == "Tigris Wallet" for p in orbit["payments"]):
            self.say("Making one payment as another client…")
            self.txn("other", c)
        self.token(c, write=False)
        self.token(c)
        self.setup = {"ready": True, "text": ""}

    def say(self, text):
        print("set up:", text, flush=True)
        self.setup = {"ready": False, "text": text}

    def token(self, client, **kw):
        return self.ask("Orbit Pay", "/api/token", {"id": client["id"], "secret": client["secret"], **kw})["tid"]

    def value(self, name):
        t = by(self.ask("Orbit Pay", "/api/state")["tokens"], name)
        if not t:
            raise Stuck(f"Orbit Pay has no “{name}”. Reload the page to set the demo up again.")
        return t["value"]

    # -------------------------------------------------------------- before every case: everything back to normal
    def bank_back_to_normal(self, code):
        bank, b = self.ask(code, "/api/state"), lambda path, body: self.ask(code, path, body)
        if bank["mode"] != "ok" or not bank["open"]:
            b("/api/mode", {"mode": "ok"})
        if not bank["partner"]:
            b("/api/partner", {"active": True})
        if not bank["may_pay"]:
            b("/api/may-pay", {"may": True})
        if float(bank["accounts"][0]["balance"].replace(",", "")) < 20_000_000:
            b("/api/settlement", {"low": False})
        if next(a for a in bank["accounts"] if a["id"] == CLOSED_ACCOUNT[code])["open"]:
            b("/api/account", {"id": CLOSED_ACCOUNT[code], "open": False})
        if self.ask("MXIP", f"/api/bank-link/{code}/test", {})["result"] == "refused":
            self.ask("MXIP", f"/api/bank-link/{code}", {"secret": b("/api/new-secret", {})["secret"]})

    def back_to_normal(self, needed):
        """Changes only what is not normal, so it is quick. A bank that this case does not need may be stopped."""
        for code in OPEN_ACCOUNT:
            if code == needed or self.apps(code, "GET", "/api/health", None, 3)[0] == 200:
                self.bank_back_to_normal(code)
        mxip, orbit = self.ask("MXIP", "/api/state"), self.ask("Orbit Pay", "/api/state")
        if mxip["ledger_away"]:
            self.ask("MXIP", "/api/ledger", {"seconds": 0})
        c = by(orbit["clients"], "Orbit Pay")
        for name in CLIENTS:
            theirs = by(mxip["clients"], name)
            if not theirs or not by(orbit["clients"], name):
                raise Stuck("The demo is not set up yet. Reload the page.")
            if name != "Blue Shop" and theirs["state"] == "off":
                self.ask("MXIP", f"/api/clients/{theirs['client_id']}/on", {}, 60)
                self.ask("Orbit Pay", "/api/until-accepted", {"token": self.fresh_token(by(orbit["clients"], name))}, 90)
        if not self.token(c):                                      # MXIP gave out a new secret, and Orbit Pay never got it
            made = self.ask("MXIP", f"/api/clients/{c['id']}/new-secret", {}, 60)
            c = {**c, "secret": made["secret"]}
            self.ask("Orbit Pay", "/api/client", c)
            if not self.token(c):
                raise Stuck("Orbit Pay cannot sign in at MXIP.")
        return c

    def fresh_token(self, client):
        """A token that still works for this client: asked for anew."""
        tid = self.token(client)
        return next((t["value"] for t in self.ask("Orbit Pay", "/api/state")["tokens"] if t["tid"] == tid), "")

    def helper_payment(self, token, ref, key, amount="1000", final=True):
        """One ordinary payment that a case needs to exist first."""
        run = self.ask("Orbit Pay", "/api/run", {"send": {"method": "POST", "path": "/payments/v1/", "auth": "bearer", "token": token,
                       "headers": sent(headers(ref, key)), "body": payload(ref, amount)}})["run"]
        for _ in range(150):
            r = self.ask("Orbit Pay", "/api/run/" + run)
            if r["done"] or (r["txn"] and not final):
                break
            self.wait(0.2)
        if not r["txn"]:
            raise Stuck("A payment that this case needs did not go through. Try again in a minute.")
        return r["txn"]

    # -------------------------------------------------------------- one case
    def prepare(self, cid):
        """Returns what the page loads into Orbit Pay's panel: the sign-in (or none) and the request."""
        case = BY_ID[cid]
        code = case.get("bank", "NGB")
        c = self.back_to_normal(code)
        nxt = self.ask("Orbit Pay", "/api/next", {})
        ref, key, extra = nxt["ref"], nxt["key"], {}
        write = case.get("write", True)
        ask = {"id": c["id"], "secret": c["secret"], "grant": "cc", "write": write, "refund": False, **case.get("ask", {})}
        out = {"case": cid, "bank": code, "ask": ask, "sign_in": True, "auth": case.get("auth", "bearer"), "token": "$new", "method": "POST", "path": "/payments/v1/",
               "renew": case.get("renew", cid != "t5"), "again": case.get("again", False), "send": "ask" not in case or case.get("then_pay", False)}
        if case.get("bank_token"):
            first = self.ask("Orbit Pay", "/api/next", {})
            self.helper_payment(self.fresh_token(c), first["ref"], first["key"])
            if case["bank_token"] == "ended":
                self.ask(code, "/api/end-token", {})
        else:
            self.ask("MXIP", f"/api/bank-link/{code}/fresh", {})
        if case.get("before"):
            self.helper_payment(self.fresh_token(c), ref, key, "250000")
            if case.get("newkey"):
                key = self.ask("Orbit Pay", "/api/next", {})["key"]
        if "token" in case or "text" in case or out["auth"] != "bearer":
            out["sign_in"] = False
            out["token"] = case["text"] if "text" in case else self.special_token(case, c)
        if case.get("read"):
            out |= {"method": "GET", "path": "/payments/v1/" + self.txn(case["read"], c)}
        body = case.get("body") or payload(ref, account=OPEN_ACCOUNT[code])
        if case.get("sub"):
            body = body.replace(*case["sub"])
        self.world(case.get("world"), code, extra)
        if case.get("other_closed"):
            self.ask(case["other_closed"], "/api/mode", {"mode": "closed", "seconds": 30})
        return {**out, "ref": ref, "body": body, "headers": headers(ref, case.get("key", key), case.get("nokey", False)), **extra}

    def special_token(self, case, c):
        name = case.get("token", "Current token")
        if name == "Blue Shop’s token":
            blue = by(self.ask("MXIP", "/api/state")["clients"], "Blue Shop")
            value = self.fresh_token(by(self.ask("Orbit Pay", "/api/state")["clients"], "Blue Shop"))
            if blue["state"] != "off":
                self.ask("MXIP", f"/api/clients/{blue['client_id']}/off", {}, 60)
            if self.ask("Orbit Pay", "/api/until-refused", {"token": value}, 90)["after"] is None:
                raise Stuck("The gateway has not noticed the suspension yet. Try again in a moment.")
            return value
        if name == "Tigris Wallet’s token":
            value = self.fresh_token(by(self.ask("Orbit Pay", "/api/state")["clients"], "Tigris Wallet"))
            if not self.ask("Orbit Pay", "/api/use-up", {"token": value}, 60)["limit_reached"]:
                raise Stuck("The limit was not reached. Try again.")
            return value
        value = self.fresh_token(c) if name == "Current token" else self.value(name)
        if case.get("change"):
            head, _, sig = value.rpartition(".")
            i = len(sig) // 2
            value = f"{head}.{sig[:i]}{'A' if sig[i] != 'A' else 'B'}{sig[i + 1:]}"
        return value

    def txn(self, whose, c):
        if whose == "unknown":
            return UNKNOWN_TXN
        client = "Orbit Pay" if whose == "own" else "Tigris Wallet"
        orbit = self.ask("Orbit Pay", "/api/state")
        for p in orbit["payments"]:
            if p["client"] == client and (whose == "other" or p["status"] == "COMPLETED"):
                return p["txn"]
        for _ in range(7):                                         # the other client may have used up its limit for this minute
            try:
                return self.one_for(client, orbit, whose == "own")
            except Stuck:
                self.wait(10)
        raise Stuck("A payment that this case needs did not go through. Try again in a minute.")

    def one_for(self, client, orbit, final):
        n = self.ask("Orbit Pay", "/api/next", {})
        return self.helper_payment(self.fresh_token(by(orbit["clients"], client)), n["ref"], n["key"], final=final)

    def world(self, what, code, extra):
        bank = lambda path, body: self.ask(code, path, body)
        if what in ("slow", "late"):
            bank("/api/mode", {"mode": what})
        elif what == "closed":
            bank("/api/mode", {"mode": "closed", "seconds": 9})
        elif what == "poor":
            bank("/api/settlement", {"low": True})
        elif what == "forbid":
            bank("/api/may-pay", {"may": False})
        elif what == "secret":
            extra["shown"] = bank("/api/new-secret", {})["secret"]
        elif what == "ledger":
            self.ask("MXIP", "/api/ledger", {"seconds": 7})


def by(rows, name):
    return next((r for r in rows if r["name"] == name), None)


def sent(rows):
    return [{"k": h["k"], "v": h["v"]} for h in rows if h["on"]]
