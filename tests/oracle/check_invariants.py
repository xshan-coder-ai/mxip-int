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

One break fails the run; breaks are never waived (D-CH52-1).
Usage: check_invariants.py [--compose-dir deploy/compose] [--wiremock http://localhost:8089]
"""
import argparse
import json
import re
import subprocess
import sys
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
    a = ap.parse_args()
    txns, journal, idem = load_ledger(a.compose_dir)
    calls = load_mock_calls(a.wiremock)
    breaks = check(txns, journal, idem, calls)
    states = Counter(t["state"] for t in txns)
    print(f"oracle: {len(txns)} transactions {dict(states)}, {len(journal)} journal rows, "
          f"{len(idem)} idempotency records, {len(calls)} SubmitTransfer calls at the mock")
    for b in breaks:
        print("BREAK", b)
    print("oracle:", "PASS" if not breaks else f"FAIL ({len(breaks)} breaks)")
    return 1 if breaks else 0


if __name__ == "__main__":
    sys.exit(main())
