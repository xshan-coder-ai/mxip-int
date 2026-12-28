"""MXIP's own records of one payment, as events in the order they happened. Read-only.

Where each event comes from:
    MI's log      signing in to the bank (event bank-auth) and the bank's HTTP answer (event bank-answer)
    mx_journal    every change the ledger made to the payment
Nothing is invented: an event exists only when its record does.
"""
import json
import os
import re
from datetime import datetime, timezone

import psycopg
from psycopg.rows import dict_row

DB = os.environ.get("VIEWER_DB", "")
MI_LOG = os.environ.get("MI_LOG", "/mi-logs/wso2carbon.log")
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


def tail_lines(path, limit=3_000_000):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - limit))
            return f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []


def log_events(txn=None):
    """MI's lines about the bank, for one payment or for all, oldest first."""
    found = (parse_log_line(x) for x in tail_lines(MI_LOG) if "event = bank-" in x and (not txn or txn in x))
    return [e for e in found if e]


# ------------------------------------------------------------------ the ledger
def query(sql, args=()):
    with psycopg.connect(DB, row_factory=dict_row, connect_timeout=3) as c:
        return c.execute(sql, args).fetchall()


def payment(txn):
    rows = query("SELECT mx_txn_id, op_payment_ref, amount_text AS amount, currency, creditor_ngb_account AS creditor, state, "
                 "ngb_ref FROM mx_transaction WHERE mx_txn_id=%s", (txn,))
    if not rows:
        return None
    journal = query("SELECT entry_type, from_state, to_state, evidence, recorded_at FROM mx_journal WHERE mx_txn_id=%s ORDER BY id", (txn,))
    return {**rows[0], "e2e_id": "MXE" + txn, "events": events(journal, log_events(txn))}


def events(journal, logs):
    """Pure function: records in, one list out."""
    out = [{"k": "journal", "at": ms(j["recorded_at"]), "entry": j["entry_type"], "from": j["from_state"], "to": j["to_state"],
            "evidence": j["evidence"] or {}} for j in journal]
    for e in logs:
        if e["event"] == "bank-auth":
            out.append({"k": "bank-auth", "at": e["at"], "bank": e.get("bank"), "result": e.get("result")})
        elif e["event"] == "bank-answer":
            out.append({"k": "bank-answer", "at": e["at"], "http": e.get("http_status")})
    return sorted(out, key=lambda e: e["at"])          # stable: the journal keeps its own order


def last_bank_auths():
    """For each bank, the newest result of asking for a token there, with its time."""
    return {e.get("bank"): {"at": e["at"], "result": e.get("result")} for e in log_events() if e["event"] == "bank-auth"}


def readable():
    query("SELECT 1 FROM mx_transaction LIMIT 1")
    return True
