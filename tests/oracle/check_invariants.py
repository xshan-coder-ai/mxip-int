#!/usr/bin/env python3
"""Payment-invariant oracle (handbook TBL-CH57-05) over the ledger journal and the NGB mock's request log.

Evidence sources, never MI logs (CH-49):
  * ledger  : mx_transaction, mx_journal, mx_idempotency (read through `docker compose exec postgres psql`)
  * NGB mock: WireMock request journal (GET /__admin/requests)

Checks implemented here:
  O1  at most one SubmitTransfer per e2e_id at the mock; every mock call has a committed ATTEMPT_STARTED before it
  O2  stored idempotency answers match transaction state (202 -> not REJECTED, 422 -> REJECTED);
      no two active transactions for one (client_id, op_payment_ref)
  O4  every FAILED has definitive evidence; no FAILED where the mock posted
  O5  every mock posting has a ledger transaction; every COMPLETED/SETTLED has a mock posting
  O10 every state change is journalled: the journal forms an unbroken from->to chain ending in the current state
  O9  webhooks: no accepted webhook contradicts the ledger (status, event_id), no webhook was rejected for its
      signature, and every partner-visible final state is DELIVERED (receiver accepted that event) or recorded
      UNDELIVERABLE with a journal row

One break fails the run; breaks are never waived (D-CH52-1).
Usage: check_invariants.py [--compose-dir deploy/compose] [--wiremock http://localhost:8089]
                           [--orbitpay http://localhost:8090] [--drain-seconds 120]
"""
import argparse
import json
import re
import subprocess
import sys
import time
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime

SUBMIT_RE = re.compile(r"SubmitTransferRequest")
E2E_RE = re.compile(r"<(?:\w+:)?EndToEndId>\s*([^<\s]+)\s*</(?:\w+:)?EndToEndId>")
DEFINITIVE_FAILURE_EVIDENCE = {"NGB_NOT_FOUND_AFTER_FINALITY"}
CLOCK_TOLERANCE_MS = 1000


def psql_json(compose_dir: str, sql: str):
    """Run a query that returns one JSON value and parse it."""
    cmd = ["docker", "compose", "exec", "-T", "postgres", "psql", "-U", "mxtl_owner", "-d", "mxtl",
           "-At", "-v", "ON_ERROR_STOP=1", "-c", sql]
    out = subprocess.run(cmd, cwd=compose_dir, check=True, capture_output=True, text=True).stdout.strip()
    return json.loads(out) if out else []


def load_ledger(compose_dir: str):
    txns = psql_json(compose_dir, """
        SELECT coalesce(json_agg(t), '[]') FROM (
          SELECT mx_txn_id, e2e_id, client_id, op_payment_ref, state FROM mx_transaction) t""")
    journal = psql_json(compose_dir, """
        SELECT coalesce(json_agg(j ORDER BY j.id), '[]') FROM (
          SELECT id, mx_txn_id, entry_type, from_state, to_state, claim_version, evidence,
                 (extract(epoch FROM recorded_at) * 1000)::bigint AS recorded_ms
            FROM mx_journal) j""")
    idem = psql_json(compose_dir, """
        SELECT coalesce(json_agg(i), '[]') FROM (
          SELECT client_id, idem_key, mx_txn_id, stored_status FROM mx_idempotency) i""")
    return txns, journal, idem


PARTNER_STATUS = {"COMPLETED": "COMPLETED", "SETTLED": "COMPLETED", "FAILED": "FAILED",
                  "REVERSAL_PENDING": "REVERSED", "REVERSED": "REVERSED"}


def load_deliveries(compose_dir: str):
    return psql_json(compose_dir, """
        SELECT coalesce(json_agg(d), '[]') FROM (
          SELECT mx_txn_id, event_id, sequence, status, delivered_sequence FROM mx_webhook_delivery) d""")


def load_webhooks(orbitpay: str):
    with urllib.request.urlopen(f"{orbitpay}/__admin/webhooks", timeout=30) as r:
        return json.load(r).get("attempts", [])


def drain(compose_dir: str, seconds: int):
    """Wait until no webhook delivery is PENDING (or time runs out; leftovers are then judged)."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if not any(d["status"] == "PENDING" for d in load_deliveries(compose_dir)):
            return
        time.sleep(3)


def check_webhooks(txns, journal, deliveries, attempts):
    breaks = []
    by_id = {t["mx_txn_id"]: t for t in txns}
    dl = {d["mx_txn_id"]: d for d in deliveries}
    undeliverable_rows = {r["mx_txn_id"] for r in journal if r["entry_type"] == "WEBHOOK_UNDELIVERABLE"}
    accepted = defaultdict(set)
    for a in attempts:
        if a.get("status") == 401 or a.get("signature_ok") is False:
            breaks.append(f"O9 webhook rejected by the partner ({a.get('reason')}) for {a.get('mx_txn_id') or a.get('event_id')}")
            continue
        if not (200 <= int(a.get("status") or 0) < 300):
            continue
        t = by_id.get(a.get("mx_txn_id"))
        if t is None:
            breaks.append(f"O9 accepted webhook for unknown transaction {a.get('mx_txn_id')}")
            continue
        expected = PARTNER_STATUS.get(t["state"])
        if a.get("payment_status") != expected:
            breaks.append(f"O9 webhook for {t['mx_txn_id']} said {a.get('payment_status')}, ledger state {t['state']}")
        if a.get("body_event_id_matches_header") is False:
            breaks.append(f"O9 webhook for {t['mx_txn_id']} body event_id differs from X-MX-Event-Id")
        accepted[t["mx_txn_id"]].add(a.get("event_id"))
    for t in txns:
        if t["state"] not in PARTNER_STATUS:
            continue
        d = dl.get(t["mx_txn_id"])
        if d is None:
            breaks.append(f"O9 final {t['state']} {t['mx_txn_id']} has no webhook delivery record")
        elif d["status"] == "DELIVERED":
            if d["event_id"] not in accepted[t["mx_txn_id"]]:
                breaks.append(f"O9 {t['mx_txn_id']} recorded DELIVERED but the partner never accepted {d['event_id']}")
        elif d["status"] == "UNDELIVERABLE":
            if t["mx_txn_id"] not in undeliverable_rows:
                breaks.append(f"O9 {t['mx_txn_id']} UNDELIVERABLE without a WEBHOOK_UNDELIVERABLE journal row")
        else:
            breaks.append(f"O9 final {t['state']} {t['mx_txn_id']} still {d['status']} after the drain")
    return breaks


def load_mock_calls(wiremock: str):
    with urllib.request.urlopen(f"{wiremock}/__admin/requests", timeout=30) as r:
        data = json.load(r)
    calls = []
    for entry in data.get("requests", []):
        req = entry.get("request", {})
        body = req.get("body") or ""
        if not SUBMIT_RE.search(body):
            continue  # inquiries are reads; only SubmitTransfer can post
        m = E2E_RE.search(body)
        logged = req.get("loggedDate")
        if logged is None and req.get("loggedDateString"):
            logged = int(datetime.fromisoformat(req["loggedDateString"].replace("Z", "+00:00")).timestamp() * 1000)
        calls.append({
            "e2e_id": m.group(1) if m else None,
            "status": (entry.get("response") or {}).get("status"),
            "logged_ms": logged,
        })
    return calls


def check(txns, journal, idem, calls):
    breaks = []
    by_id = {t["mx_txn_id"]: t for t in txns}
    by_e2e = {t["e2e_id"]: t for t in txns}
    jrn = defaultdict(list)
    for row in journal:
        jrn[row["mx_txn_id"]].append(row)

    # ---- O1: one posting attempt per e2e_id, each preceded by a committed ATTEMPT_STARTED
    per_e2e = Counter(c["e2e_id"] for c in calls)
    for e2e, n in per_e2e.items():
        if e2e is None:
            breaks.append("O1 SubmitTransfer without an EndToEndId at the mock")
        elif n > 1:
            breaks.append(f"O1 {n} SubmitTransfer calls at the mock for {e2e}")
    for c in calls:
        t = by_e2e.get(c["e2e_id"])
        if not t:
            continue  # reported by O5
        starts = [r["recorded_ms"] for r in jrn[t["mx_txn_id"]] if r["entry_type"] == "ATTEMPT_STARTED"]
        if c["logged_ms"] is None or not any(s <= c["logged_ms"] + CLOCK_TOLERANCE_MS for s in starts):
            breaks.append(f"O1 mock call for {c['e2e_id']} has no ATTEMPT_STARTED committed before it")

    # ---- O2: stored answers consistent with state; one active payment per partner reference
    for i in idem:
        t = by_id.get(i["mx_txn_id"])
        if t is None:
            breaks.append(f"O2 idempotency record {i['client_id']}/{i['idem_key']} has no transaction")
        elif i["stored_status"] == 202 and t["state"] == "REJECTED":
            breaks.append(f"O2 stored 202 for REJECTED {t['mx_txn_id']}")
        elif i["stored_status"] == 422 and t["state"] != "REJECTED":
            breaks.append(f"O2 stored 422 for non-REJECTED {t['mx_txn_id']} ({t['state']})")
    active = Counter((t["client_id"], t["op_payment_ref"]) for t in txns if t["state"] != "REJECTED")
    for key, n in active.items():
        if n > 1:
            breaks.append(f"O2 {n} active transactions for client/reference {key}")

    # ---- O4 / O5: evidence for FAILED; postings match COMPLETED
    posted = {c["e2e_id"] for c in calls if c["status"] == 200}
    for c in calls:
        if c["e2e_id"] not in by_e2e:
            breaks.append(f"O5 mock call for {c['e2e_id']} with no ledger transaction")
    for t in txns:
        rows = jrn[t["mx_txn_id"]]
        if t["state"] == "FAILED":
            ev = [r.get("evidence") or {} for r in rows if r["to_state"] == "FAILED"]
            definitive = any((e.get("fault_code") or "").strip() and not str(e.get("fault_code")).startswith("transport-")
                             or e.get("evidence_type") in DEFINITIVE_FAILURE_EVIDENCE for e in ev)
            if not definitive:
                breaks.append(f"O4 FAILED {t['mx_txn_id']} without definitive evidence: {ev}")
            if t["e2e_id"] in posted:
                breaks.append(f"O4 FAILED {t['mx_txn_id']} but the mock posted {t['e2e_id']}")
        if t["state"] in ("COMPLETED", "SETTLED") and t["e2e_id"] not in posted:
            breaks.append(f"O5 {t['state']} {t['mx_txn_id']} without a mock posting")

    # ---- O10: journal chain is complete and ends in the current state
    for t in txns:
        rows = jrn[t["mx_txn_id"]]
        if not rows:
            breaks.append(f"O10 {t['mx_txn_id']} has no journal rows")
            continue
        if rows[0]["from_state"] is not None:
            breaks.append(f"O10 {t['mx_txn_id']} first journal row starts from {rows[0]['from_state']}")
        current = None
        for r in rows:
            if r["from_state"] is not None and r["from_state"] != current:
                breaks.append(f"O10 {t['mx_txn_id']} journal gap: {current} -> row {r['id']} from {r['from_state']}")
            current = r["to_state"] if r["to_state"] is not None else current
        if current != t["state"]:
            breaks.append(f"O10 {t['mx_txn_id']} state {t['state']} but journal ends at {current}")
    return breaks


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--compose-dir", default="deploy/compose")
    ap.add_argument("--wiremock", default="http://localhost:8089")
    ap.add_argument("--orbitpay", default="http://localhost:8090")
    ap.add_argument("--drain-seconds", type=int, default=120)
    a = ap.parse_args()
    drain(a.compose_dir, a.drain_seconds)
    txns, journal, idem = load_ledger(a.compose_dir)
    calls = load_mock_calls(a.wiremock)
    deliveries = load_deliveries(a.compose_dir)
    attempts = load_webhooks(a.orbitpay)
    breaks = check(txns, journal, idem, calls) + check_webhooks(txns, journal, deliveries, attempts)
    states = Counter(t["state"] for t in txns)
    print(f"oracle: {len(txns)} transactions {dict(states)}, {len(journal)} journal rows, "
          f"{len(idem)} idempotency records, {len(calls)} SubmitTransfer calls at the mock, "
          f"{len(deliveries)} webhook deliveries {dict(Counter(d['status'] for d in deliveries))}, "
          f"{len(attempts)} webhook attempts at the partner")
    for b in breaks:
        print("BREAK", b)
    print("oracle:", "PASS" if not breaks else f"FAIL ({len(breaks)} breaks)")
    return 1 if breaks else 0


if __name__ == "__main__":
    sys.exit(main())
