#!/usr/bin/env python3
"""The middle tier's window (demo only, read-only). It turns the platform's own records into steps people can follow.

Where each step comes from:
    MI's log              the request came through the gate and was checked
    mx_journal            every change the ledger made to the payment, in order
    mx_outbox             what was put in the waiting line (RabbitMQ), and when
    mx_webhook_delivery   the signed result sent to the client app
Nothing is invented: a step appears only when its record exists, and the record is shown as proof.
"""
import json
import os
import re
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psycopg
from psycopg.rows import dict_row

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get("VIEWER_DB", "")
PORT = int(os.environ.get("PORT", "8080"))
MI_LOG = os.environ.get("MI_LOG", "/mi-logs/wso2carbon.log")
STATE_WORDS = {
    "RECEIVED": "written down, waiting to go to the bank", "REJECTED": "refused before the bank",
    "SUBMITTING": "on its way to the bank", "UNKNOWN": "sent, but the bank has not answered",
    "COMPLETED": "the bank moved the money", "FAILED": "the bank said no",
}
LOG_TIME = re.compile(r"\[(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d:\d\d)[,.](\d{3})\]")
LOG_FIELD = re.compile(r"(\w+)\s*=\s*([^,}\s]+)")


def ms(ts):
    return int(ts.timestamp() * 1000) if ts else None


# ------------------------------------------------------------------ MI's log
def parse_log_line(line):
    """An MI "event = ..." line as a dict with its time, or None."""
    if "event" not in line or not (t := LOG_TIME.search(line)):
        return None
    fields = dict(LOG_FIELD.findall(line[t.end():]))
    if "event" not in fields:
        return None
    # MI's container clock is UTC, like every container of this demo
    at = datetime.fromisoformat(f"{t[1]}T{t[2]}.{t[3]}+00:00").astimezone(timezone.utc)
    # the event's own fields; the routing details MI prints before them would only distract
    return {**fields, "at": ms(at), "line": f"{t[0]} {line[line.index('event'):].strip()}"}


def tail_lines(path, limit=400_000):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - limit))
            return f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []


def log_events(corr, txn):
    """MI's own lines for one request, by its correlation id, then by the payment's number."""
    out = {}
    for line in tail_lines(MI_LOG):
        if (corr and corr in line) or (txn and txn in line):
            e = parse_log_line(line)
            if e:
                out.setdefault(e["event"], e)
    return out


# ------------------------------------------------------------------ the ledger
def query(sql, args=()):
    with psycopg.connect(DB, row_factory=dict_row, connect_timeout=3) as c:
        return c.execute(sql, args).fetchall()


def find(ref):
    """A payment by its number or by the client app's own reference."""
    rows = query("SELECT mx_txn_id, op_payment_ref, amount_text AS amount, currency, creditor_ngb_account AS creditor, "
                 "state, ngb_ref, created_at FROM mx_transaction WHERE mx_txn_id=%s OR op_payment_ref=%s", (ref, ref))
    return rows[0] if rows else None


def journey(ref):
    p = find(ref)
    if not p:                              # no payment was recorded, but the request may have come through the gate
        came = log_events(ref, None).get("payments-accept-received")
        return {"found": False, "steps": [gate_step(came)] if came else []}
    txn = p["mx_txn_id"]
    journal = query("SELECT id, entry_type, from_state, to_state, evidence, correlation_id, recorded_at FROM mx_journal "
                    "WHERE mx_txn_id=%s ORDER BY id", (txn,))
    outbox = query("SELECT id, routing_key, payload, created_at, published_at FROM mx_outbox WHERE aggregate_id=%s "
                   "ORDER BY id", (txn,))
    hook = query("SELECT event_id, status, attempts, delivered_at FROM mx_webhook_delivery WHERE mx_txn_id=%s", (txn,))
    corr = next((j["correlation_id"] for j in journal if j["correlation_id"]), None)
    steps = build_steps(p, journal, outbox, hook[0] if hook else None, log_events(corr, txn))
    return {"found": True, "mx_txn_id": txn, "e2e_id": "MXE" + txn, "state": p["state"],
            "state_words": STATE_WORDS.get(p["state"], p["state"].lower()), "ngb_ref": p["ngb_ref"],
            "delivered": bool(hook and hook[0]["status"] == "DELIVERED"), "steps": steps}


def show(rows):
    """Records as readable text."""
    return "\n".join(json.dumps({k: v for k, v in r.items() if v not in (None, {}, "")}, default=str, ensure_ascii=False)
                     for r in rows)


def record(j):
    return {"label": "The ledger's journal entry (never changed or deleted)", "body": show([
        {"entry": j["entry_type"], "from": j["from_state"], "to": j["to_state"], "evidence": j["evidence"],
         "at": j["recorded_at"]}])}


def gate_step(came):
    return {"id": "mid-gate", "tier": "middle", "at": came["at"], "order": 10, "actor": "WSO2 API Manager",
            "title": "The front gate checks the app's pass", "tone": "ok",
            "plain": "The pass (its token) is genuine, still valid and carries the needed permission, so the gate lets the request "
                     "in. It attaches a signed note saying who is calling.",
            "why": "Every app must come through this one door. Without a pass, nothing gets further.",
            "proof": [{"label": "MI's log line. The client id in it was read from the gateway's signed note", "body": came["line"]}]}


def build_steps(p, journal, outbox, hook, logs):
    """Pure function: records in, steps out."""
    out = []

    def add(sid, at, order, actor, title, plain, why, proof, tone="ok"):
        out.append({"id": "mid-" + sid, "tier": "middle", "at": at, "order": order, "actor": actor, "title": title,
                    "plain": plain, "why": why, "proof": [x for x in proof if x], "tone": tone})

    whole, _, part = p["amount"].partition(".")
    amount = f"{int(whole):,}{'.' + part if part else ''} {p['currency']}"
    came = logs.get("payments-accept-received")
    if came:
        out.append(gate_step(came))
        proof = out[-1]["proof"][0]
        add("check", came["at"], 11, "WSO2 Integrator: MI", "The integrator checks the form",
            "Is the gate's note genuine? Is there a request key? Are the amount and account filled in properly? "
            "Then it hands the payment to the ledger.",
            "Mistakes are caught here, before they cost anyone money.",
            [{"label": "MI's log line for the ledger's answer", "body": logs["payments-accept-ledger-answer"]["line"]}
             if "payments-accept-ledger-answer" in logs else proof])

    tries, retry_step = 0, None
    for i, j in enumerate(journal):
        kind, at = j["entry_type"], ms(j["recorded_at"])
        later = journal[i + 1]["entry_type"] if i + 1 < len(journal) else None
        if kind == "ACCEPTED":
            add("ledger", at, 12, "Ledger service", "The ledger writes the payment down",
                f"{amount} to account {p['creditor']} gets its own tracking number, {p['mx_txn_id']}. "
                "Only now is the app told “we have it”.",
                "It is on record before anything else happens, so a crash or power cut cannot lose it.", [record(j)])
        elif kind == "REJECTED_AT_ACCEPT":
            add("ledger", at, 12, "Ledger service", "The ledger refuses the payment",
                "The amount breaks a rule for this currency. It is written down as refused and never goes to the bank.",
                "A refusal is recorded too, so the same request always gets the same answer.", [record(j)], "bad")
        elif kind == "ATTEMPT_STARTED":
            sent = [o for o in outbox if o["routing_key"] in ("payment.received", "payment.retry")]
            if tries == 0:
                add("send", at, 14, "WSO2 Integrator: MI", "The integrator translates and sends",
                    "It takes the payment from the line, locks it so nobody else can send it, turns the app's JSON into "
                    "the bank's SOAP, and calls the bank.",
                    "The app and the bank speak different languages. Neither has to change.",
                    [record(j), {"label": "The payment as the app sent it (JSON). The bank's step shows the same payment in SOAP",
                                 "body": json.dumps({"amount": p["amount"], "currency": p["currency"],
                                                     "creditor": {"ngb_account": p["creditor"]}})}])
            elif later and later != "OUTCOME_NOT_SENT":
                add("send-again", at, 14, "WSO2 Integrator: MI", "The bank is back, so the payment goes through",
                    f"After {tries} {'try' if tries == 1 else 'tries'}, this one reaches the bank. It carries the same reference as before.",
                    "Nobody had to press anything, and the customer never had to pay again.", [record(j)])
        elif kind == "OUTCOME_NOT_SENT":
            tries += 1
            if not retry_step:
                add("retry", at, 40, "Ledger service", "The bank's door is closed, so the payment waits", "",
                    "The integrator is certain nothing was sent, so trying again is safe.", [record(j)], "wait")
                retry_step = out[-1]
            retry_step["plain"] = (f"Nobody answered at the bank. The payment goes back in the line and is tried again every "
                                   f"few seconds. Failed tries so far: {tries}.")
        elif kind == "OUTCOME_COMPLETED":
            add("outcome", at, 40, "Ledger service", "The ledger records the bank's “yes”",
                f"The bank answered after {waited(journal[:i + 1])} seconds. The integrator reads its SOAP answer, and the payment is "
                f"marked completed, together with the bank's receipt {p['ngb_ref'] or ''}.",
                "“Completed” is only ever written with the bank's receipt as proof.",
                [record(j), {"label": "The answer, translated back", "body":
                             f"from the bank (SOAP):  <ngb:NgbRef>{p['ngb_ref']}</ngb:NgbRef>\nfor the client (JSON):  "
                             + json.dumps({"status": "COMPLETED", "ngb_ref": p["ngb_ref"]})}])
        elif kind == "OUTCOME_REJECTED_BY_BANK":
            code = str((j["evidence"] or {}).get("fault_code", "")).split(":")[-1]
            add("outcome", at, 40, "Ledger service", "The ledger records the bank's “no”",
                f"The payment is marked failed, with the bank's reason: {split_words(code)}.",
                "The reason is kept, so support staff can answer the customer's question.", [record(j)], "bad")
        elif kind == "OUTCOME_AMBIGUOUS" or (kind == "DISPATCH_DEADLINE" and j["to_state"] == "UNKNOWN"):
            add("unknown", at, 40, "Ledger service", "No answer in time, so the ledger writes “unknown”",
                f"The integrator stopped waiting after {waited(journal[:i + 1])} seconds. The bank may or may not have moved the money. The payment is marked "
                "“unknown”: not failed, and not sent again.",
                "Guessing here is how people get charged twice.", [record(j)], "wait")
        elif kind == "INQUIRY_RESOLVED":
            yes = j["to_state"] == "COMPLETED"
            add("resolved", at, 41, "Ledger service", "The question is settled",
                "The integrator asked the bank what happened, and the bank answered. The payment is marked "
                + ("completed, with the receipt." if yes else "failed: the bank never had it."),
                "The truth came from the bank's own books, not from a guess.", [record(j)], "ok" if yes else "bad")

    queued = next((o for o in outbox if o["routing_key"] == "payment.received" and o["published_at"]), None)
    if queued:
        add("queue", ms(queued["published_at"]), 13, "RabbitMQ", "The payment joins the waiting line",
            "The ledger puts a note in a queue: “this payment is ready to go to the bank”.",
            "The app does not have to stand and wait. If the bank is busy or closed, the line simply holds.",
            [{"label": "The note in the queue", "body": show([{"queue": "ngb-dispatch", "message": queued["payload"],
                                                                "sent_at": queued["published_at"]}])}])
    final = next((o for o in reversed(outbox) if o["routing_key"] == "payment.final" and o["published_at"]), None)
    if final:
        status = {"DELIVERED": "delivered", "PENDING": "on its way", "UNDELIVERABLE": "could not be delivered"}
        add("notify", ms(final["published_at"]), 42, "WSO2 Integrator: MI", "The result is sealed and sent to the app",
            "A small service signs the result, like a wax seal on a letter. The integrator then delivers it to the app.",
            "The seal lets the app check that the news is genuine and was not changed on the way.",
            [{"label": "The result message", "body": show([{"message": final["payload"], "sent_at": final["published_at"]},
                                                              {"delivery": status.get(hook["status"], hook["status"]) if hook else None,
                                                               "event_id": hook["event_id"] if hook else None,
                                                               "delivered_at": hook["delivered_at"] if hook else None}])}])
    return sorted(out, key=lambda s: (s["at"], s["order"]))


def waited(journal):
    """Seconds from the last attempt to the last entry."""
    start = next((j for j in reversed(journal) if j["entry_type"] == "ATTEMPT_STARTED"), journal[0])
    seconds = (journal[-1]["recorded_at"] - start["recorded_at"]).total_seconds()
    return round(seconds) if seconds >= 1 else round(seconds, 1)


def split_words(code):
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", code).lower() or "not given"


def recent():
    rows = query("SELECT mx_txn_id, op_payment_ref, amount_text AS amount, currency, state, created_at FROM mx_transaction "
                 "ORDER BY created_at DESC LIMIT 12")
    return [{**r, "created_at": ms(r["created_at"]), "state_words": STATE_WORDS.get(r["state"], r["state"].lower())} for r in rows]


# ------------------------------------------------------------------ web
class Handler(BaseHTTPRequestHandler):
    def send(self, status, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if ctype != "font/woff2":
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        try:
            self.route()
        except psycopg.Error as e:
            print(f"ledger not readable: {type(e).__name__}", flush=True)
            self.send(503, {"error": "The ledger's database is not answering yet."})

    def route(self):
        files = {"/": ("index.html", "text/html; charset=utf-8"), "/font.woff2": ("font.woff2", "font/woff2")}
        if self.path in files:
            name, ctype = files[self.path]
            with open(os.path.join(HERE, "web", name), "rb") as f:
                return self.send(200, f.read(), ctype)
        if self.path == "/api/health":
            query("SELECT 1 FROM mx_transaction LIMIT 1")
            return self.send(200, {"up": True, "mi_log": os.path.exists(MI_LOG)})
        if self.path == "/api/recent":
            return self.send(200, recent())
        m = re.match(r"^/api/journey/([A-Za-z0-9._-]{1,64})$", self.path)
        return self.send(200, journey(m[1])) if m else self.send(404, {"error": "not found"})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print(f"step viewer on :{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
