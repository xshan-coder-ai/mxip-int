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
  O9  webhooks: the latest accepted webhook (highest sequence) matches the ledger (status, event_id), no webhook was rejected for its
      signature, and every partner-visible final state is DELIVERED (receiver accepted that event) or recorded
      UNDELIVERABLE with a journal row (RECON_EXCEPTION keeps the partner status it had, CH-40 §6)
  O11 fee saga (CH-45 S1-S9): no saga both REGISTERED and refunded; at most one non-FAILED refund per saga; every
      CPR register/late-registration call at the mock has its own CPR_ATTEMPT_STARTED record; every COMPENSATING
      entry rests on a listed refusal or a four-eyes resolution; every refund was released by two people;
      REFUNDED only with a completed refund
  O12 reconciliation (CH-40 D-CH40-2): SETTLED only with a fully matching file record (or a four-eyes mx_resolve,
      O15); absence never makes FAILED;
      every RECON_EXCEPTION has an open (not CLOSED) break; every unmatched bank record has a break
  O13 reversals (CH-40 D-CH40-3): REVERSED only with a REV record classified REVERSE; every REVERSAL_REQUESTED
      and REVERSAL_REFUSED was four-eyes; a refusal returns to COMPLETED or SETTLED; never a confirmed reversal and a
      live refund for one payment; every record classified BREAK_x has a break of type x
  O14 break register (CH-40 §6): every CLOSED break has two distinct names (WRITTEN_OFF a third, distinct), or is
      AUTO_MATCHED citing a MATCH record of the same payment; every break's event chain is unbroken, follows
      FIG-CH40-02 and ends in its current status
  O15 a payment leaves RECON_EXCEPTION only through mx_resolve: a MANUAL_RESOLUTION journal row that names a CLOSED
      break of the same payment with the same operator and approver
  O16 labelled corrections (CH-40 §4.3, T40-05, T40-24): one accepted correction per replaced file, staged after
      its original; a record the original holds and the correction repeats is never MATCH or REVERSE (identical ->
      REPEAT, changed -> BREAK_CORRECTION); every record the correction drops has a WITHDRAWN_IN_CORRECTION break and
      no correction moves a row anywhere but RECON_EXCEPTION (never an automatic undo); a revalidation that staged a
      file was four-eyes
  O17 approver identity (CH-47 TM47-03/TM47-04, G-02): every closure, write-off, operator reversal action, refund
      release, saga resolution and file revalidation names an approver that presented a verified, single-use token
      for that action and target (mx_approval_use), distinct from the operator; since M9 every operator action
      (break acknowledge, bank query/answer, proposal, write-off proposal, reversal actions, refund release, saga
      resolution, revalidation) names an operator that presented a verified operator token for it
  O18 lost settlement windows (CH-40 §4.2, M9): every NGB business day (Sunday-Thursday) from the first regular
      file's business date whose deadline (06:00 +03:00 next business day) has passed has a DONE regular file or an
      open LOST_WINDOW break; no LOST_WINDOW break names a non-business day; one accepted regular file per
      (business year, sequence) (T40-24); NGB holidays (M10, --ngb-holidays) are never business days and never carry
      a LOST_WINDOW break
  O19 DR lost-window register (CH-40 §6.3, TBL-CH40-07, M10): every released hold ended with its entry as Present
      (citing a settlement record that is this payment: its derived e2e_id, or equal amount, currency and creditor on
      an unmatched record) or Absent (NGB's letter, after the finality window, no record with its e2e_id), with two
      different verified people (operator and approver tokens for that action and entry); holds stay only on open
      entries; IN_LEDGER entries hold nothing; no record is Present for two entries
  O20-O22 DR failover (CH-33, CH-36 TBL-CH36-09, M11): no payment posted twice across the sites (a DR attempt or a
      recreated row never adds a SubmitTransfer); partner webhook sequences never regress per payment in arrival
      order; DR_EPOCH, recreation and DR attempts raise claim_version to at least E; every runbook step four-eyes,
      resume only after the epoch
  O23 partner decimal profiles (D-CH35-1, M12): no accepted (non-REJECTED) payment carries more decimal places than
      its partner's profile allows (else the currency default)
  O24 outbox (D-023, CH-08 §8C, M12): no row lost (every row published after the drain) and, per aggregate, rows are
      published in id order
  O25 webhook operations (CH-36 TBL-CH36-09, CH-27 §5.1, M13): a re-delivered webhook reaches the partner with the
      event_id and sequence recorded when it was marked; a parked delivery ("not before") gets no partner attempt
      before its time and is then delivered with the same event_id
  O26 CPR windows (D-CH43-2, M13): no CPR attempt and no step re-drive inside a window; every paused clock resumed
      once the window ended; a saga sent to review by its step clock had waited the review time net of paused time
  O27 no fee quote recorded while CPR was closed (T43-04, M14)
  O28 held steps released only after an OK test-permit call completed after the window's end (TBL-CH45-10, M14)
  O29 no quote recorded with an announced CPR window inside its validity plus the resolution bound (CH-45 §3, M15)
  O30 every CPR call MX made carried a valid WS-Security signature with MX's registered key (CH-41 §5.1, M16)
  O31 UNKNOWN -> FAILED by inquiry only on NOT_FOUND past the finality window, by evidence and by journal time (M18)
  O32 the NGB mock never had more SubmitTransfer calls in flight than L (--ngb-limit; CH-32 §6, M20)

One break fails the run; breaks are never waived (D-CH52-1).
Usage: check_invariants.py [--compose-dir deploy/compose] [--wiremock http://localhost:8089]
                           [--orbitpay http://localhost:8090] [--cpr http://localhost:8091] [--drain-seconds 120]
"""
import argparse
import datetime as dt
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


PG_SERVICE = "postgres"      # --pg-service postgres-dc2 after the DR drill (M11)
PG_COMPOSE: list = []        # compose files/profile needed to reach that service


def psql_json(compose_dir: str, sql: str):
    """Run a query that returns one JSON value and parse it."""
    cmd = ["docker", "compose", *PG_COMPOSE, "exec", "-T", PG_SERVICE, "psql", "-U", "mxtl_owner", "-d", "mxtl",
           "-At", "-v", "ON_ERROR_STOP=1", "-c", sql]
    out = subprocess.run(cmd, cwd=compose_dir, check=True, capture_output=True, text=True).stdout.strip()
    return json.loads(out) if out else []


def load_ledger(compose_dir: str):
    txns = psql_json(compose_dir, """
        SELECT coalesce(json_agg(t), '[]') FROM (
          SELECT mx_txn_id, e2e_id, client_id, op_payment_ref, state, status_before_exception, purpose, refund_of,
                 amount_text, currency
            FROM mx_transaction) t""")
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
                  "REVERSAL_PENDING": "REVERSING", "REVERSED": "REVERSED"}


def load_deliveries(compose_dir: str):
    return psql_json(compose_dir, """
        SELECT coalesce(json_agg(d), '[]') FROM (
          SELECT mx_txn_id, event_id, sequence, status, delivered_sequence FROM mx_webhook_delivery) d""")


def load_webhooks(orbitpay: str):
    """Every webhook attempt the partners saw. Several receivers, separated by commas: each payment has one receiver."""
    attempts = []
    for base in filter(None, (x.strip() for x in orbitpay.split(","))):
        with urllib.request.urlopen(f"{base}/__admin/webhooks", timeout=30) as r:
            attempts += json.load(r).get("attempts", [])
    return attempts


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
    latest = {}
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
        prev = latest.get(t["mx_txn_id"])
        if prev is None or int(a.get("sequence") or 0) >= int(prev.get("sequence") or 0):
            latest[t["mx_txn_id"]] = a
        if a.get("body_event_id_matches_header") is False:
            breaks.append(f"O9 webhook for {t['mx_txn_id']} body event_id differs from X-MX-Event-Id")
        accepted[t["mx_txn_id"]].add(a.get("event_id"))
    # Statuses move on (COMPLETED -> REVERSING -> REVERSED): only the latest accepted webhook must match the ledger.
    for txn_id, a in latest.items():
        t = by_id[txn_id]
        expected = PARTNER_STATUS.get(t["state"])
        if t["state"] == "RECON_EXCEPTION":                 # keeps the partner status it had (CH-06 §7C)
            expected = t.get("status_before_exception") or "PENDING"
        if a.get("payment_status") != expected:
            breaks.append(f"O9 latest webhook for {txn_id} said {a.get('payment_status')}, ledger state {t['state']}")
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
            "booked": (entry.get("response") or {}).get("booked", False),   # the mock's word, behind an answer not 200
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
        # After a DR failover DC1's ATTEMPT_STARTED may be in the lost window: the row's DR_RUNBOOK attempt (or its
        # recreation) records that NGB may hold it and that it was never re-sent (CH-36 TBL-CH36-09, O20).
        if any(r["entry_type"] in DR_ATTEMPT_ENTRIES for r in jrn[t["mx_txn_id"]]):
            continue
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
    posted = {c["e2e_id"] for c in calls if c["status"] == 200 or c.get("booked")}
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


def load_saga(compose_dir: str):
    sagas = psql_json(compose_dir, """
        SELECT coalesce(json_agg(s), '[]') FROM (
          SELECT saga_id, state, mx_txn_id, refund_txn_id,
                 (extract(epoch FROM paid_at) * 1000)::bigint AS paid_ms,
                 (extract(epoch FROM clock_paused_total) * 1000)::bigint AS paused_ms,
                 clock_paused_at IS NOT NULL AS paused_now FROM mx_saga) s""")
    sjournal = psql_json(compose_dir, """
        SELECT coalesce(json_agg(j ORDER BY j.id), '[]') FROM (
          SELECT id, saga_id, entry_type, from_state, to_state, actor, evidence,
                 (extract(epoch FROM recorded_at) * 1000)::bigint AS recorded_ms FROM mx_saga_journal) j""")
    return sagas, sjournal


def load_recon(compose_dir: str):
    records = psql_json(compose_dir, """
        SELECT coalesce(json_agg(r), '[]') FROM (
          SELECT file_id, rec_no, rec_type, e2e_id, outcome FROM mx_settlement_record) r""")
    breaks = psql_json(compose_dir, """
        SELECT coalesce(json_agg(b), '[]') FROM (
          SELECT break_type, mx_txn_id, e2e_id, file_id, rec_no, status FROM mx_recon_break) b""")
    return records, breaks


def load_breaks(compose_dir: str):
    rows = psql_json(compose_dir, """
        SELECT coalesce(json_agg(b ORDER BY b.break_id), '[]') FROM (
          SELECT break_id, break_key, break_type, status, mx_txn_id, e2e_id, resolution, operator, approver, approver2,
                 evidence FROM mx_recon_break) b""")
    events = psql_json(compose_dir, """
        SELECT coalesce(json_agg(e ORDER BY e.id), '[]') FROM (
          SELECT id, break_id, from_status, to_status, actor FROM mx_break_event) e""")
    return rows, events


def load_m8(compose_dir: str):
    files = psql_json(compose_dir, """
        SELECT coalesce(json_agg(f ORDER BY f.file_id), '[]') FROM (
          SELECT file_id, ngb_file_id, replaces, status, business_date, file_seq FROM mx_settlement_file) f""")
    full = psql_json(compose_dir, """
        SELECT coalesce(json_agg(r), '[]') FROM (
          SELECT file_id, rec_no, rec_type, e2e_id, ngb_ref, outcome, amount_minor, currency, creditor_account
            FROM mx_settlement_record) r""")
    revals = psql_json(compose_dir, """
        SELECT coalesce(json_agg(v), '[]') FROM (
          SELECT file_id, operator, approver, approval_jti, outcome FROM mx_file_revalidation) v""")
    uses = psql_json(compose_dir, """
        SELECT coalesce(json_agg(u), '[]') FROM (SELECT jti, subject, action, target, kind FROM mx_approval_use) u""")
    return files, full, revals, uses


def load_outbox(compose_dir: str, wait_s: int = 90):
    """Outbox rows after waiting (bounded) for the relay to publish what is still pending."""
    deadline = time.time() + wait_s
    while True:
        rows = psql_json(compose_dir, """
            SELECT coalesce(json_agg(o), '[]') FROM (
              SELECT id, aggregate_id, routing_key,
                     (extract(epoch FROM published_at) * 1000000)::bigint AS published_us FROM mx_outbox) o""")
        if all(r.get("published_us") is not None for r in rows) or time.time() > deadline:
            return rows
        time.sleep(3)


def load_dr(compose_dir: str):
    entries = psql_json(compose_dir, """
        SELECT coalesce(json_agg(e ORDER BY e.entry_id), '[]') FROM (
          SELECT entry_id, listed_mx_txn_id, status, amount_minor, currency, creditor_account, record_file_id,
                 record_no, e2e_id, evidence, operator, approver,
                 (extract(epoch FROM accepted_at) * 1000)::bigint AS accepted_ms,
                 (extract(epoch FROM closed_at) * 1000)::bigint AS closed_ms FROM mx_lost_window) e""")
    holds = psql_json(compose_dir, """
        SELECT coalesce(json_agg(h ORDER BY h.hold_id), '[]') FROM (
          SELECT hold_id, entry_id, kind, status, outcome, evidence, operator, approver FROM mx_dr_hold) h""")
    return entries, holds


def check_dr(entries, holds, records, uses, finality_ms=86_400_000):
    breaks = []
    by_id = {e["entry_id"]: e for e in entries}
    rec = {(r["file_id"], r["rec_no"]): r for r in records}
    ops = {(u["action"], u["target"], u["subject"]) for u in uses if u.get("kind") == "operator"}
    aps = {(u["action"], u["target"], u["subject"]) for u in uses if u.get("kind", "approver") == "approver"}
    cited = Counter()
    for e in entries:
        eid, st = e["entry_id"], e["status"]
        if st not in ("PRESENT", "ABSENT"):
            continue
        act = "dr.present" if st == "PRESENT" else "dr.absent"
        if not e.get("operator") or not e.get("approver") or e["operator"] == e["approver"]:
            breaks.append(f"O19 entry {eid} {st} by {e.get('operator')}/{e.get('approver')} (four-eyes)")
        if (act, str(eid), e.get("operator")) not in ops:
            breaks.append(f"O19 entry {eid} {st}: operator {e.get('operator')} presented no verified {act} token")
        if (act, str(eid), e.get("approver")) not in aps:
            breaks.append(f"O19 entry {eid} {st}: approver {e.get('approver')} presented no verified {act} token")
        if st == "PRESENT":
            r = rec.get((e.get("record_file_id"), e.get("record_no")))
            cited[(e.get("record_file_id"), e.get("record_no"))] += 1
            if r is None:
                breaks.append(f"O19 entry {eid} PRESENT without a settlement record")
            elif e.get("listed_mx_txn_id"):
                if r["e2e_id"] != "MXE" + e["listed_mx_txn_id"].strip():
                    breaks.append(f"O19 entry {eid} PRESENT on another payment's record")
            elif (r.get("amount_minor"), r.get("currency"), r.get("creditor_account")) != \
                    (e["amount_minor"], e["currency"], e["creditor_account"]):
                breaks.append(f"O19 entry {eid} PRESENT on a record of another amount or creditor")
        else:
            ev = e.get("evidence") or {}
            if not ev.get("ngb_letter"):
                breaks.append(f"O19 entry {eid} ABSENT without NGB's window report or letter")
            if e.get("closed_ms") is None or e["closed_ms"] < e["accepted_ms"] + finality_ms:
                breaks.append(f"O19 entry {eid} ABSENT inside the finality window")
            if e.get("listed_mx_txn_id") and any(r["e2e_id"] == "MXE" + e["listed_mx_txn_id"].strip() for r in records):
                breaks.append(f"O19 entry {eid} ABSENT although the file holds its record")
    for k, n in cited.items():
        if n > 1:
            breaks.append(f"O19 record {k[0]}/{k[1]} PRESENT for {n} entries")
    for h in holds:
        e = by_id.get(h["entry_id"]) or {}
        if h["status"] == "RELEASED":
            if h.get("outcome") != e.get("status") or not h.get("evidence") or h.get("operator") != e.get("operator") \
                    or h.get("approver") != e.get("approver"):
                breaks.append(f"O19 hold {h['hold_id']} released apart from its entry ({h.get('outcome')} vs {e.get('status')})")
        elif e.get("status") not in ("OPEN", "MATCHED", "CANDIDATE", "ESCALATED"):
            breaks.append(f"O19 hold {h['hold_id']} still HELD on a {e.get('status')} entry")
        if e.get("status") == "IN_LEDGER":
            breaks.append(f"O19 hold {h['hold_id']} on an IN_LEDGER entry")
    return breaks


def check_corrections(journal, files, records, rbreaks, revals):
    breaks = []
    by_ngb = {f["ngb_file_id"]: f for f in files if f.get("ngb_file_id") and f["status"] != "QUARANTINED"}
    accepted = Counter(f["replaces"] for f in files if f.get("replaces") and f["status"] != "QUARANTINED")
    for rep, n in accepted.items():
        if n > 1:
            breaks.append(f"O16 {n} accepted corrections of {rep}")
    recs = defaultdict(list)
    for r in records:
        recs[r["file_id"]].append(r)
    withdrawn = {(b.get("e2e_id"), b.get("file_id"), b.get("rec_no")) for b in rbreaks
                 if b["break_type"] == "WITHDRAWN_IN_CORRECTION"}
    for f in files:
        if not f.get("replaces") or f["status"] == "QUARANTINED":
            continue
        orig = by_ngb.get(f["replaces"])
        if orig is None:
            breaks.append(f"O16 correction {f['file_id']} accepted without its original {f['replaces']}")
            continue
        if orig["file_id"] > f["file_id"] and not any(v["file_id"] == f["file_id"] for v in revals):
            breaks.append(f"O16 correction {f['file_id']} staged before its original")
        okeys = {(r["e2e_id"], r["ngb_ref"], r["rec_type"]): r for r in recs[orig["file_id"]]}
        ckeys = {(r["e2e_id"], r["ngb_ref"], r["rec_type"]) for r in recs[f["file_id"]]}
        for r in recs[f["file_id"]]:
            if (r["e2e_id"], r["ngb_ref"], r["rec_type"]) in okeys and r.get("outcome") in ("MATCH", "REVERSE"):
                breaks.append(f"O16 correction record {f['file_id']}/{r['rec_no']} applied as {r['outcome']}")
        if f["status"] == "DONE":
            for k, r in okeys.items():
                if k not in ckeys and (r["e2e_id"], r["file_id"], r["rec_no"]) not in withdrawn:
                    breaks.append(f"O16 record {r['file_id']}/{r['rec_no']} dropped by correction {f['file_id']} "
                                  f"without a WITHDRAWN_IN_CORRECTION break")
    for r in journal:
        ev = r.get("evidence") or {}
        if r["entry_type"].startswith("SETTLEMENT_") and ev.get("break_type") in ("WITHDRAWN_IN_CORRECTION", "CORRECTION") \
                and r["from_state"] != r["to_state"] \
                and r["to_state"] != "RECON_EXCEPTION":
            breaks.append(f"O16 {r['mx_txn_id']} moved {r['from_state']} -> {r['to_state']} by a correction")
    for v in revals:
        if v["outcome"] in ("STAGED", "HELD") and (not v["approver"] or v["approver"] == v["operator"]):
            breaks.append(f"O16 file {v['file_id']} revalidated by {v['operator']}/{v['approver']} (four-eyes)")
    return breaks


OPERATOR_EVENTS = {("OPEN", "INVESTIGATING"): "break.acknowledge", ("ESCALATED", "INVESTIGATING"): "break.acknowledge",
                   ("INVESTIGATING", "BANK_QUERY"): "break.bank-query", ("BANK_QUERY", "INVESTIGATING"): "break.bank-answer",
                   ("INVESTIGATING", "PROPOSED"): "break.propose",
                   ("INVESTIGATING", "WRITE_OFF_PROPOSED"): "break.write-off-propose"}


def check_approvals(journal, sjournal, brks, revals, uses, events=(), operators=True):
    breaks = []
    have = {(u["action"], u["target"], u["subject"]) for u in uses if u.get("kind", "approver") == "approver"}
    ops = {(u["action"], u["target"], u["subject"]) for u in uses if u.get("kind") == "operator"}
    by_jti = {u["jti"]: u for u in uses}

    def need_op(action, target, who, what):
        if operators and (action, str(target), who) not in ops:
            breaks.append(f"O17 {what}: operator {who} presented no verified {action} operator token for {target}")

    for e in events:
        act = OPERATOR_EVENTS.get((e["from_status"], e["to_status"]))
        if act and e["actor"] != "reconciliation":
            need_op(act, e["break_id"], e["actor"], f"break {e['break_id']} {e['from_status']}->{e['to_status']}")

    def need(action, target, who, operator, what):
        if not who:
            breaks.append(f"O17 {what}: no approver")
        elif (action, str(target), who) not in have:
            breaks.append(f"O17 {what}: approver {who} presented no verified {action} token for {target}")
        elif operator and who == operator:
            breaks.append(f"O17 {what}: approver {who} is the operator")

    for b in brks:
        if b["status"] != "CLOSED" or b.get("resolution") == "AUTO_MATCHED":
            continue
        if b.get("resolution") == "WRITTEN_OFF":
            need("break.write-off", b["break_id"], b.get("approver"), b.get("operator"), f"break {b['break_id']} write-off")
            need("break.write-off", b["break_id"], b.get("approver2"), b.get("operator"), f"break {b['break_id']} write-off (2nd)")
        else:
            need("break.approve", b["break_id"], b.get("approver"), b.get("operator"), f"break {b['break_id']} closure")
    actions = {"REVERSAL_REQUESTED": "reversal.request", "REVERSAL_REFUSED": "reversal.refusal",
               "REVERSAL_CONFIRMED": "reversal.confirmation"}
    for r in journal:
        ev = r.get("evidence") or {}
        act = actions.get(r["entry_type"])
        if act and ev.get("operator"):          # NGB's REV record confirms with no operator: no approval
            need(act, r["mx_txn_id"], ev.get("approver"), ev.get("operator"), f"{r['entry_type']} on {r['mx_txn_id']}")
            need_op(act, r["mx_txn_id"], ev.get("operator"), f"{r['entry_type']} on {r['mx_txn_id']}")
    for r in sjournal:
        if r["entry_type"] == "REFUND_RELEASED":
            who = (r.get("actor") or "").split("+")
            need("refund.release", r["saga_id"], who[1] if len(who) == 2 else None, who[0],
                 f"refund release of saga {r['saga_id']}")
            need_op("refund.release", r["saga_id"], who[0], f"refund release of saga {r['saga_id']}")
        if r["entry_type"].startswith("RESOLVED_"):
            ev = r.get("evidence") or {}
            need("saga.resolve", r["saga_id"], ev.get("approver"), ev.get("operator"), f"resolution of saga {r['saga_id']}")
            need_op("saga.resolve", r["saga_id"], ev.get("operator"), f"resolution of saga {r['saga_id']}")
    for v in revals:
        u = by_jti.get(v["approval_jti"])
        if u is None or u["action"] != "file.revalidate" or u["target"] != str(v["file_id"]) or u["subject"] != v["approver"]:
            breaks.append(f"O17 revalidation of file {v['file_id']}: token {v['approval_jti']} does not match")
        need_op("file.revalidate", v["file_id"], v["operator"], f"revalidation of file {v['file_id']}")
    return breaks


DR_ATTEMPT_ENTRIES = {"DR_RUNBOOK_ATTEMPT", "DR_ATTEMPT_UNKNOWN", "DR_RECREATED"}
DR_EPOCH_E = 1_000_000


def check_failover(txns, journal, calls, attempts, runbook):
    """O20 no payment sent twice across sites; O21 webhook sequences never regress; O22 runbook four-eyes, epoch."""
    breaks = []
    per_e2e = Counter(c["e2e_id"] for c in calls if c.get("e2e_id"))
    dr_rows = defaultdict(set)
    for r in journal:
        if r["entry_type"] in DR_ATTEMPT_ENTRIES:
            dr_rows[r["mx_txn_id"]].add(r["entry_type"])
    for t in txns:
        dr = dr_rows.get(t["mx_txn_id"], set())
        if dr and per_e2e.get(t["e2e_id"], 0) > 1:
            breaks.append(f"O20 {t['mx_txn_id']} sent {per_e2e[t['e2e_id']]} times across the failover")
        if "DR_RECREATED" in dr and per_e2e.get(t["e2e_id"], 0) != 1:
            breaks.append(f"O20 recreated {t['mx_txn_id']} has {per_e2e.get(t['e2e_id'], 0)} postings (DC1's one expected)")
    seen = {}
    for a in attempts:                                   # arrival order at the partner
        if not (200 <= int(a.get("status") or 0) < 300) or a.get("reason") == "duplicate":
            continue
        seq, tid = int(a.get("sequence") or 0), a.get("mx_txn_id")
        if tid in seen and seq < seen[tid]:
            breaks.append(f"O21 webhook sequence for {tid} regressed: {seq} after {seen[tid]}")
        seen[tid] = max(seq, seen.get(tid, 0))
    for r in journal:
        if r["entry_type"] in ("DR_EPOCH", "DR_RECREATED", "DR_RUNBOOK_ATTEMPT") and int(r.get("claim_version") or 0) < DR_EPOCH_E:
            breaks.append(f"O22 {r['entry_type']} on {r['mx_txn_id']} below E (claim_version {r.get('claim_version')})")
    for s in runbook:
        if s["step"] != "HOLD_ON_START" and (not s.get("approver") or s["approver"] == s["operator"]):
            breaks.append(f"O22 runbook step {s['step']} by {s['operator']}/{s.get('approver')} (four-eyes)")
    steps = [s["step"] for s in runbook]
    if "RESUME" in steps and "EPOCH" not in steps[:steps.index("RESUME")]:
        breaks.append("O22 dispatch resumed before DR_EPOCH")
    return breaks


def decimals(amount_text):
    t = str(amount_text)
    return len(t.split(".", 1)[1]) if "." in t else 0


def check_profiles(txns, profiles, currencies):
    breaks = []
    default = {c["code"]: c["max_accept_decimals"] for c in currencies}
    prof = {(p["client_id"], p["currency"]): p["max_accept_decimals"] for p in profiles}
    for t in txns:
        if t["state"] == "REJECTED" or t.get("amount_text") is None:
            continue
        allowed = prof.get((t["client_id"], t["currency"]), default.get(t["currency"]))
        if allowed is None or decimals(t["amount_text"]) > allowed:
            breaks.append(f"O23 {t['mx_txn_id']} accepted {t['amount_text']} {t['currency']} for {t['client_id']} "
                          f"(profile allows {allowed} places)")
    return breaks


def check_outbox(rows):
    breaks = []
    by_agg = defaultdict(list)
    for r in rows:
        if r.get("published_us") is None:
            breaks.append(f"O24 outbox row {r['id']} ({r['routing_key']} for {r['aggregate_id']}) never published")
        by_agg[r["aggregate_id"]].append(r)
    for agg, rs in by_agg.items():
        last = None
        for r in sorted(rs, key=lambda x: x["id"]):
            if r.get("published_us") is None:
                continue
            if last is not None and r["published_us"] < last[1]:
                breaks.append(f"O24 outbox row {r['id']} for {agg} published before earlier row {last[0]}")
            last = (r["id"], r["published_us"])
    return breaks


def check_webhook_ops(journal, attempts, tolerance_ms=1500):
    breaks = []
    by_event = defaultdict(list)
    for a in attempts:
        by_event[a.get("event_id")].append(a)
    for r in journal:
        ev = r.get("evidence") or {}
        if r["entry_type"] == "WEBHOOK_REDELIVERY_MARKED":
            ok = [a for a in by_event.get(ev.get("event_id"), []) if 200 <= int(a.get("status") or 0) < 300
                  and int(a.get("sequence") or 0) == int(ev.get("sequence") or -1)
                  and int(a.get("received_ms") or 0) >= r["recorded_ms"] - tolerance_ms]
            if not ok:
                breaks.append(f"O25 re-delivery of {ev.get('event_id')} (sequence {ev.get('sequence')}) for {r['mx_txn_id']} never "
                              f"reached the partner with that event_id and sequence")
        if r["entry_type"] == "WEBHOOK_NOT_BEFORE":
            nb = int(ev.get("not_before_ms") or 0)
            early = [a for a in by_event.get(ev.get("event_id"), [])
                     if r["recorded_ms"] + tolerance_ms < int(a.get("received_ms") or 0) < nb - tolerance_ms]
            if early:
                breaks.append(f"O25 partner called for {ev.get('event_id')} before its not-before ({len(early)} attempts)")
            later = [a for a in by_event.get(ev.get("event_id"), []) if 200 <= int(a.get("status") or 0) < 300
                     and int(a.get("received_ms") or 0) >= nb - tolerance_ms]
            if not later:
                breaks.append(f"O25 parked webhook {ev.get('event_id')} for {r['mx_txn_id']} never delivered after its not-before")
    return breaks


def check_cpr_windows(windows, sagas, sjournal, review_ms=3_600_000, now_ms=None):
    breaks = []
    now_ms = now_ms or int(time.time() * 1000)
    spans = [(w["starts_ms"], w["ends_ms"]) for w in windows]
    by_saga = {x["saga_id"]: x for x in sagas}
    for r in sjournal:
        if r["entry_type"] in ("CPR_ATTEMPT_STARTED", "STEP_REDRIVEN") and any(s <= r["recorded_ms"] < e for s, e in spans):
            breaks.append(f"O26 {r['entry_type']} for saga {r['saga_id']} inside a CPR window")
        if r["entry_type"] == "STEP_CLOCK_REVIEW":
            sg = by_saga.get(r["saga_id"]) or {}
            if sg.get("paid_ms") and r["recorded_ms"] - sg["paid_ms"] - (sg.get("paused_ms") or 0) < review_ms:
                breaks.append(f"O26 saga {r['saga_id']} sent to review before its step clock (net of pauses) ran out")
    open_windows = any(s <= now_ms < e for s, e in spans)
    if not open_windows:
        for sg in sagas:
            if sg.get("paused_now"):
                breaks.append(f"O26 saga {sg['saga_id']} clock still paused with no CPR window open")
    paused = Counter(r["saga_id"] for r in sjournal if r["entry_type"] == "CLOCK_PAUSED")
    resumed = Counter(r["saga_id"] for r in sjournal if r["entry_type"] == "CLOCK_RESUMED")
    for sid, n in paused.items():
        if not open_windows and resumed.get(sid, 0) != n:
            breaks.append(f"O26 saga {sid}: {n} pauses, {resumed.get(sid, 0)} resumes")
    return breaks


def check_cpr_release(windows, probes, quotes, sjournal):
    """O27 no quote recorded while CPR was closed; O28 held steps released only after an OK test-permit call completed
    after the last window's (effective) end, or at the end when no test permit is configured (evidence NO_TEST_PERMIT)."""
    breaks = []
    spans = [(w["starts_ms"], w["ends_ms"]) for w in windows if w["ends_ms"] > w["starts_ms"]]
    for q in quotes:
        if any(st <= q["created_ms"] < en for st, en in spans):
            breaks.append(f"O27 quote {q['quote_id']} for {q['permit_id']} recorded inside a CPR window")
    ok = {p["probe_id"]: p for p in probes if p.get("result") == "OK"}
    for r in sjournal:
        if r["entry_type"] != "STEP_RELEASED":
            continue
        ev = r.get("evidence") or {}
        ended = [en for st, en in spans if en <= r["recorded_ms"]]
        last_end = max(ended) if ended else None
        if any(st <= r["recorded_ms"] < en for st, en in spans):
            breaks.append(f"O28 step of saga {r['saga_id']} released inside a CPR window")
        if ev.get("reason") == "NO_TEST_PERMIT":
            continue
        p = ok.get(int(ev.get("probe_id") or 0))
        if p is None or p["completed_ms"] > r["recorded_ms"] or (last_end is not None and p["completed_ms"] < last_end):
            breaks.append(f"O28 step of saga {r['saga_id']} released without an OK test-permit call after the window end")
    return breaks


def check_quote_cutoff(windows, quotes, bound_ms=0, margin_ms=0):
    """O29 quote cut-off (CH-45 §3, M15): no quote recorded while an announced window (created before the quote, not
    cancelled by then, not over) starts within the quote's validity plus the payment's resolution bound. The stored
    expires_at is the validity minus the quote skew, so this horizon is slightly inside the one MXTL checked."""
    breaks = []
    for q in quotes:
        horizon = (q.get("expires_ms") or 0) + bound_ms
        for w in windows:
            announced = w.get("created_ms") is not None and w["created_ms"] <= q["created_ms"]
            live = w.get("cancel_ms") is None or w["cancel_ms"] > q["created_ms"]
            if announced and live and w["ends_ms"] > q["created_ms"] and w["starts_ms"] - margin_ms <= horizon:
                breaks.append(f"O29 quote {q['quote_id']} for {q['permit_id']} recorded with CPR window {w['window_id']} "
                              f"inside its validity plus resolution bound")
    return breaks


BUSINESS_DAYS = {6, 0, 1, 2, 3}          # Python weekday(): Sunday=6, Monday=0 ... Thursday=3 (NGB placeholder, Q-058)
NGB_TZ = dt.timezone(dt.timedelta(hours=3))


def lost_window_due(day, holidays=()):
    nxt = day + dt.timedelta(days=1)
    while nxt.weekday() not in BUSINESS_DAYS or nxt.isoformat() in holidays:
        nxt += dt.timedelta(days=1)
    return dt.datetime.combine(nxt, dt.time(6, 0), NGB_TZ)


def check_lost_windows(files, brks, now=None, margin_s=300, holidays=()):
    breaks = []
    holidays = {str(h) for h in holidays}

    def business(d):
        return d.weekday() in BUSINESS_DAYS and d.isoformat() not in holidays

    now = now or dt.datetime.now(dt.timezone.utc)
    regular = [f for f in files if not f.get("replaces") and f["status"] != "QUARANTINED" and f.get("business_date")]
    seqs = Counter((str(f["business_date"])[:4], f.get("file_seq")) for f in regular if f.get("file_seq") is not None)
    for (year, seq), n in seqs.items():
        if n > 1:
            breaks.append(f"O18 {n} accepted regular files for sequence {seq} of {year}")
    lw = {b["break_key"][16:]: b for b in brks if (b.get("break_key") or "").startswith("LOST_WINDOW:DAY:")}
    for day, b in lw.items():
        if day in holidays:
            breaks.append(f"O18 lost-window break {b['break_id']} on NGB holiday {day}")
        elif dt.date.fromisoformat(day).weekday() not in BUSINESS_DAYS:
            breaks.append(f"O18 lost-window break {b['break_id']} on non-business day {day}")
    if not regular:
        return breaks
    done = {str(f["business_date"]) for f in regular if f["status"] == "DONE"}
    day = min(dt.date.fromisoformat(str(f["business_date"])) for f in regular)
    today = now.astimezone(NGB_TZ).date()
    while day < today:
        if business(day) and lost_window_due(day, holidays) < now - dt.timedelta(seconds=margin_s):
            b = lw.get(day.isoformat())
            if day.isoformat() not in done and (b is None or b["status"] == "CLOSED"):
                breaks.append(f"O18 business day {day} has neither a DONE file nor an open lost-window break")
        day += dt.timedelta(days=1)
    return breaks


def load_cpr_calls(cpr: str):
    if not cpr:
        return []
    with urllib.request.urlopen(f"{cpr}/__admin/calls", timeout=30) as r:
        return json.load(r).get("calls", [])


def check_ngb_concurrency(stats, limit):
    """O32 (CH-32 §6 2 x C + R <= L, D-CH52-1, M20): the NGB mock never saw more SubmitTransfer calls in flight than
    the configured limit (the mock's maximum since its last stats reset)."""
    if not limit or stats is None:
        return []
    m = int(stats.get("max_in_flight") or 0)
    return [f"O32 {m} SubmitTransfer calls in flight at NGB, above the limit {limit}"] if m > limit else []


def load_ngb_stats(wiremock):
    try:
        with urllib.request.urlopen(f"{wiremock}/__admin/stats", timeout=10) as r:
            return json.load(r)
    except Exception:
        return None


def check_finality(journal, finality_s=600, tolerance_ms=2000):
    """O31 (CH-38 I1, M18): an UNKNOWN payment becomes FAILED by inquiry only on NGB's NOT_FOUND past the finality
    window: evidence NGB_NOT_FOUND_AFTER_FINALITY with unknown_for_s >= the window, and the journal itself shows the
    FAILED at least the window after the payment entered UNKNOWN. Other UNKNOWN -> FAILED paths (four-eyes
    resolution) are O15's."""
    breaks = []
    rows_by = defaultdict(list)
    for r in journal:
        rows_by[r["mx_txn_id"]].append(r)
    for tid, rows in rows_by.items():
        rows.sort(key=lambda r: r["id"])
        entered = None
        for r in rows:
            if r.get("to_state") == "UNKNOWN" and r.get("from_state") != "UNKNOWN":
                entered = r["recorded_ms"]
            if r.get("from_state") == "UNKNOWN" and r.get("to_state") == "FAILED" and r["entry_type"] == "INQUIRY_RESOLVED":
                ev = r.get("evidence") or {}
                if ev.get("evidence_type") != "NGB_NOT_FOUND_AFTER_FINALITY":
                    breaks.append(f"O31 {tid} FAILED by inquiry without NOT_FOUND-after-finality evidence: {ev}")
                elif int(ev.get("unknown_for_s") or 0) < finality_s:
                    breaks.append(f"O31 {tid} FAILED after {ev.get('unknown_for_s')} s UNKNOWN (window {finality_s} s)")
                if entered is None or r["recorded_ms"] - entered < finality_s * 1000 - tolerance_ms:
                    breaks.append(f"O31 {tid} FAILED before the finality window had passed since UNKNOWN")
    return breaks


def check_cpr_signatures(cpr_calls):
    """O30 (CH-41 §5.1, U-100; M16): every CPR call MX made carried a valid WS-Security signature with MX's
    registered key over Timestamp and Body (the mock's verdict); the lab's own direct negative calls are excluded."""
    breaks = []
    for c in cpr_calls:
        if c.get("lab_direct"):
            continue
        if c.get("signature_valid") is not True:
            breaks.append(f"O30 CPR {c.get('op')} call for {c.get('business_ref') or c.get('permit_id')} without a valid "
                          f"MX signature ({c.get('signature')})")
    return breaks


COMPENSATION_GROUNDS = {"CPR_DEFINITIVE_REFUSAL", "RESOLVED_WILL_NOT_REGISTER"}


def check_saga(txns, sagas, sjournal, cpr_calls):
    breaks = []
    by_id = {t["mx_txn_id"]: t for t in txns}
    jrn = defaultdict(list)
    for r in sjournal:
        jrn[r["saga_id"]].append(r)
    live_refunds = Counter(t["refund_of"] for t in txns if t.get("refund_of") and t["state"] not in ("FAILED", "REJECTED"))
    for pay, n in live_refunds.items():
        if n > 1:
            breaks.append(f"O11 {n} live refunds for payment {pay}")
    attempts = Counter(r["saga_id"] for r in sjournal if r["entry_type"] == "CPR_ATTEMPT_STARTED")
    calls = Counter(c.get("business_ref") for c in cpr_calls
                    if c.get("op") in ("RegisterFeePaid", "RequestLateRegistration") and not c.get("lab_direct"))
    for ref, n in calls.items():
        if n > attempts.get(ref, 0):
            breaks.append(f"O11 {n} CPR registration calls for saga {ref} but {attempts.get(ref, 0)} attempt records")
    for s in sagas:
        rows = jrn[s["saga_id"]]
        refunded = s.get("refund_txn_id") is not None
        if s["state"] == "REGISTERED" and refunded:
            breaks.append(f"O11 saga {s['saga_id']} REGISTERED and refunded")
        for r in rows:
            if r["to_state"] == "COMPENSATING" and r["from_state"] != "COMPENSATING" \
                    and r["entry_type"] not in COMPENSATION_GROUNDS:
                breaks.append(f"O11 saga {s['saga_id']} entered COMPENSATING on {r['entry_type']}")
        if refunded:
            rel = [r for r in rows if r["entry_type"] == "REFUND_RELEASED"]
            if not rel:
                breaks.append(f"O11 saga {s['saga_id']} has a refund but no REFUND_RELEASED record")
            for r in rel:
                who = (r.get("actor") or "").split("+")
                if len(who) != 2 or not all(who) or who[0] == who[1]:
                    breaks.append(f"O11 saga {s['saga_id']} refund released by {r.get('actor')} (four-eyes)")
            if not any(r["to_state"] == "COMPENSATING" for r in rows):
                breaks.append(f"O11 saga {s['saga_id']} refunded without passing COMPENSATING")
        if s["state"] == "REFUNDED":
            rt = by_id.get(s.get("refund_txn_id"))
            if rt is None or rt["state"] not in ("COMPLETED", "SETTLED"):
                breaks.append(f"O11 saga {s['saga_id']} REFUNDED but refund is {rt and rt['state']}")
    return breaks


def check_recon(txns, journal, records, rbreaks):
    breaks = []
    matched = {r["e2e_id"] for r in records if r["outcome"] == "MATCH"}
    broken_txn = {b["mx_txn_id"] for b in rbreaks if b.get("mx_txn_id") and b.get("status") != "CLOSED"}
    broken_rec = {(b.get("file_id"), b.get("rec_no")) for b in rbreaks}
    resolved_settled = {r["mx_txn_id"] for r in journal
                        if r["entry_type"] == "MANUAL_RESOLUTION" and r["to_state"] == "SETTLED"}
    for t in txns:
        if t["state"] == "SETTLED" and t["e2e_id"] not in matched and t["mx_txn_id"] not in resolved_settled:
            breaks.append(f"O12 SETTLED {t['mx_txn_id']} without a matching settlement record or mx_resolve")
        if t["state"] == "RECON_EXCEPTION" and t["mx_txn_id"] not in broken_txn:
            breaks.append(f"O12 RECON_EXCEPTION {t['mx_txn_id']} without an open break")
    for r in journal:
        if r["to_state"] == "FAILED" and r["entry_type"].startswith("SETTLEMENT"):
            breaks.append(f"O12 {r['mx_txn_id']} made FAILED by reconciliation ({r['entry_type']})")
    for r in records:
        if r["outcome"] == "UNMATCHED" and (r["file_id"], r["rec_no"]) not in broken_rec:
            breaks.append(f"O12 unmatched record {r['file_id']}/{r['rec_no']} without a break")
    return breaks


def check_reversals(txns, journal, records, rbreaks):
    breaks = []
    reversed_e2e = {r["e2e_id"] for r in records if r["rec_type"] == "REV" and r["outcome"] == "REVERSE"}
    live_refund_of = {t["refund_of"] for t in txns if t.get("refund_of") and t["state"] not in ("FAILED", "REJECTED")}
    confirmed = set()
    for r in journal:
        ev = r.get("evidence") or {}
        if r["to_state"] == "REVERSED" and r["entry_type"] == "MANUAL_RESOLUTION":
            confirmed.add(r["mx_txn_id"])
        if r["to_state"] == "REVERSED" and r["entry_type"] == "REVERSAL_CONFIRMED" and ev.get("operator"):
            if ev.get("operator") == ev.get("approver") or not ev.get("approver"):
                breaks.append(f"O13 REVERSAL_CONFIRMED on {r['mx_txn_id']} by one person")
            if not ev.get("ngb_letter") and ev.get("record_file_id") is None:
                breaks.append(f"O13 REVERSAL_CONFIRMED on {r['mx_txn_id']} without NGB's letter or REV record")
            confirmed.add(r["mx_txn_id"])
    for t in txns:
        if t["state"] == "REVERSED" and t["e2e_id"] not in reversed_e2e and t["mx_txn_id"] not in confirmed:
            breaks.append(f"O13 REVERSED {t['mx_txn_id']} without a REV record, NGB letter or mx_resolve")
        if t["mx_txn_id"] in live_refund_of and t["e2e_id"] in reversed_e2e:
            breaks.append(f"O13 {t['mx_txn_id']} reversed by NGB and refunded (needs REFUND_AND_REVERSAL, never REVERSE)")
    for r in journal:
        if r["entry_type"] in ("REVERSAL_REQUESTED", "REVERSAL_REFUSED"):
            ev = r.get("evidence") or {}
            op_, ap = ev.get("operator"), ev.get("approver")
            if not op_ or not ap or op_ == ap:
                breaks.append(f"O13 {r['entry_type']} on {r['mx_txn_id']} by {op_}/{ap} (four-eyes)")
        if r["entry_type"] == "REVERSAL_REQUESTED" and r["mx_txn_id"] in live_refund_of:
            breaks.append(f"O13 REVERSAL_REQUESTED on {r['mx_txn_id']} while a refund is linked")
        if r["entry_type"] == "REVERSAL_REFUSED" and r["to_state"] not in ("COMPLETED", "SETTLED"):
            breaks.append(f"O13 REVERSAL_REFUSED on {r['mx_txn_id']} went to {r['to_state']}")
    have = {(b.get("e2e_id"), b["break_type"]) for b in rbreaks}
    for r in records:
        o = r.get("outcome") or ""
        if o.startswith("BREAK_") and (r["e2e_id"], o[6:]) not in have:
            breaks.append(f"O13 record {r['file_id']}/{r['rec_no']} classified {o} without a {o[6:]} break")
    return breaks


BREAK_MOVES = {(None, "OPEN"), (None, "TIMING"), ("TIMING", "OPEN"), ("TIMING", "CLOSED"),
               ("OPEN", "INVESTIGATING"), ("OPEN", "ESCALATED"), ("INVESTIGATING", "ESCALATED"),
               ("BANK_QUERY", "ESCALATED"), ("ESCALATED", "INVESTIGATING"), ("INVESTIGATING", "BANK_QUERY"),
               ("BANK_QUERY", "INVESTIGATING"), ("INVESTIGATING", "PROPOSED"), ("PROPOSED", "CLOSED"),
               ("PROPOSED", "INVESTIGATING"), ("INVESTIGATING", "WRITE_OFF_PROPOSED"),
               ("WRITE_OFF_PROPOSED", "CLOSED"), ("WRITE_OFF_PROPOSED", "INVESTIGATING")}


def check_breaks(txns, journal, records, brks, events):
    breaks = []
    rec_by_key = {(r["file_id"], r["rec_no"]): r for r in records}
    by_id = {b["break_id"]: b for b in brks}
    chains = defaultdict(list)
    for e in events:
        chains[e["break_id"]].append(e)
    for b in brks:
        if b["status"] == "CLOSED":
            if b.get("resolution") == "AUTO_MATCHED" and b.get("break_type") == "LOST_WINDOW":
                if not (b.get("evidence") or {}).get("matched_file"):
                    breaks.append(f"O14 lost-window break {b['break_id']} AUTO_MATCHED without the file it cites")
            elif b.get("resolution") == "AUTO_MATCHED":
                m = (b.get("evidence") or {}).get("matched_record") or {}
                rec = rec_by_key.get((m.get("file_id"), m.get("rec_no")))
                if rec is None or rec["outcome"] != "MATCH" or rec["e2e_id"] != b.get("e2e_id"):
                    breaks.append(f"O14 break {b['break_id']} AUTO_MATCHED without a MATCH record of its payment")
            else:
                op_, ap, ap2 = b.get("operator"), b.get("approver"), b.get("approver2")
                if not op_ or not ap or op_ == ap:
                    breaks.append(f"O14 break {b['break_id']} CLOSED by {op_}/{ap} (two distinct names)")
                if b.get("resolution") == "WRITTEN_OFF" and (not ap2 or ap2 in (op_, ap)):
                    breaks.append(f"O14 break {b['break_id']} WRITTEN_OFF without a second distinct finance approver")
        chain = chains.get(b["break_id"], [])
        prev = None
        for i, e in enumerate(chain):
            auto_close = (b.get("break_type") == "LOST_WINDOW" and e["to_status"] == "CLOSED"
                          and e["actor"] == "reconciliation" and e["from_status"] not in (None, "CLOSED"))
            if (e["from_status"], e["to_status"]) not in BREAK_MOVES and not auto_close:
                breaks.append(f"O14 break {b['break_id']} moved {e['from_status']} -> {e['to_status']} (not in FIG-CH40-02)")
            if i > 0 and e["from_status"] != prev:
                breaks.append(f"O14 break {b['break_id']} event chain broken at {e['from_status']} (was {prev})")
            prev = e["to_status"]
        if not chain or prev != b["status"]:
            breaks.append(f"O14 break {b['break_id']} events end in {prev}, register says {b['status']}")
    for r in journal:
        leaves = r["from_state"] == "RECON_EXCEPTION" and r["to_state"] not in (None, "RECON_EXCEPTION")
        if leaves and r["entry_type"] != "MANUAL_RESOLUTION":
            breaks.append(f"O15 {r['mx_txn_id']} left RECON_EXCEPTION by {r['entry_type']}, not mx_resolve")
        if r["entry_type"] == "MANUAL_RESOLUTION":
            ev = r.get("evidence") or {}
            b = by_id.get(int(ev["break_id"])) if str(ev.get("break_id", "")).isdigit() else None
            if r["from_state"] != "RECON_EXCEPTION":
                breaks.append(f"O15 MANUAL_RESOLUTION on {r['mx_txn_id']} from {r['from_state']}")
            if b is None or b["status"] != "CLOSED" or b.get("mx_txn_id") != r["mx_txn_id"]:
                breaks.append(f"O15 MANUAL_RESOLUTION on {r['mx_txn_id']} without a CLOSED break of that payment")
            elif ev.get("operator") != b.get("operator") or ev.get("approver") != b.get("approver"):
                breaks.append(f"O15 MANUAL_RESOLUTION on {r['mx_txn_id']} names differ from break {b['break_id']}")
    return breaks


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--compose-dir", default="deploy/compose")
    ap.add_argument("--wiremock", default="http://localhost:8089")
    ap.add_argument("--orbitpay", default="http://localhost:8090", help="webhook receivers, separated by commas")
    ap.add_argument("--cpr", default="", help="CPR mock admin base URL; empty skips the CPR call check")
    ap.add_argument("--drain-seconds", type=int, default=120)
    ap.add_argument("--ngb-holidays", default="", help="NGB holidays (ISO dates, space or comma separated)")
    ap.add_argument("--dr-finality-hours", type=int, default=24, help="DR finality window (lab: 24)")
    ap.add_argument("--cpr-quote-bound-s", type=int, default=0, help="quote cut-off resolution bound in seconds (lab: 120)")
    ap.add_argument("--ngb-limit", type=int, default=0, help="NGB concurrency limit L for SubmitTransfer (O32; 0 skips; lab: 8)")
    ap.add_argument("--finality-s", type=int, default=600, help="inquiry finality window in seconds (default 10 min; nightly finality job: 90)")
    ap.add_argument("--pg-service", default="postgres", help="ledger database service (postgres-dc2 after the drill)")
    ap.add_argument("--pg-compose", default="", help="extra compose args to reach it, e.g. '--profile dr'")
    a = ap.parse_args()
    global PG_SERVICE, PG_COMPOSE
    PG_SERVICE = a.pg_service
    PG_COMPOSE = a.pg_compose.split()
    drain(a.compose_dir, a.drain_seconds)
    txns, journal, idem = load_ledger(a.compose_dir)
    calls = load_mock_calls(a.wiremock)
    deliveries = load_deliveries(a.compose_dir)
    attempts = load_webhooks(a.orbitpay)
    sagas, sjournal = load_saga(a.compose_dir)
    records, rbreaks = load_recon(a.compose_dir)
    brks, bevents = load_breaks(a.compose_dir)
    cpr_calls = load_cpr_calls(a.cpr)
    files, full_records, revals, uses = load_m8(a.compose_dir)
    dr_entries, dr_holds = load_dr(a.compose_dir)
    profiles = psql_json(a.compose_dir, """
        SELECT coalesce(json_agg(p), '[]') FROM (
          SELECT client_id, currency, max_accept_decimals FROM mx_partner_currency_profile) p""")
    currencies = psql_json(a.compose_dir, """
        SELECT coalesce(json_agg(c), '[]') FROM (SELECT code, max_accept_decimals FROM mx_currency) c""")
    outbox = load_outbox(a.compose_dir)
    cpr_windows = psql_json(a.compose_dir, """
        SELECT coalesce(json_agg(w), '[]') FROM (
          SELECT window_id, (extract(epoch FROM starts_at) * 1000)::bigint AS starts_ms,
                 (extract(epoch FROM least(ends_at, coalesce(cancelled_at, ends_at))) * 1000)::bigint AS ends_ms,
                 (extract(epoch FROM created_at) * 1000)::bigint AS created_ms,
                 (extract(epoch FROM cancelled_at) * 1000)::bigint AS cancel_ms
            FROM mx_cpr_window) w""")
    cpr_probes = psql_json(a.compose_dir, """
        SELECT coalesce(json_agg(p), '[]') FROM (
          SELECT probe_id, result, (extract(epoch FROM completed_at) * 1000)::bigint AS completed_ms FROM mx_cpr_probe) p""")
    quotes = psql_json(a.compose_dir, """
        SELECT coalesce(json_agg(q), '[]') FROM (
          SELECT quote_id, permit_id, (extract(epoch FROM created_at) * 1000)::bigint AS created_ms,
                 (extract(epoch FROM expires_at) * 1000)::bigint AS expires_ms FROM mx_quote) q""")
    runbook = psql_json(a.compose_dir, """
        SELECT coalesce(json_agg(r ORDER BY r.id), '[]') FROM (
          SELECT id, step, operator, approver FROM mx_dr_runbook) r""")
    holidays = [h for h in a.ngb_holidays.replace(",", " ").split() if h]
    breaks = (check(txns, journal, idem, calls) + check_webhooks(txns, journal, deliveries, attempts)
              + check_saga(txns, sagas, sjournal, cpr_calls) + check_recon(txns, journal, records, rbreaks)
              + check_reversals(txns, journal, records, rbreaks) + check_breaks(txns, journal, records, brks, bevents)
              + check_corrections(journal, files, full_records, rbreaks, revals)
              + check_approvals(journal, sjournal, brks, revals, uses, bevents)
              + check_lost_windows(files, brks, holidays=holidays)
              + check_dr(dr_entries, dr_holds, full_records, uses, a.dr_finality_hours * 3_600_000)
              + check_failover(txns, journal, calls, attempts, runbook)
              + check_profiles(txns, profiles, currencies) + check_outbox(outbox)
              + check_webhook_ops(journal, attempts) + check_cpr_windows(cpr_windows, sagas, sjournal)
              + check_cpr_release(cpr_windows, cpr_probes, quotes, sjournal)
              + check_quote_cutoff(cpr_windows, quotes, a.cpr_quote_bound_s * 1000)
              + check_cpr_signatures(cpr_calls) + check_finality(journal, a.finality_s)
              + check_ngb_concurrency(load_ngb_stats(a.wiremock) if a.ngb_limit else None, a.ngb_limit))
    states = Counter(t["state"] for t in txns)
    print(f"oracle: {len(txns)} transactions {dict(states)}, {len(journal)} journal rows, "
          f"{len(idem)} idempotency records, {len(calls)} SubmitTransfer calls at the mock, "
          f"{len(deliveries)} webhook deliveries {dict(Counter(d['status'] for d in deliveries))}, "
          f"{len(attempts)} webhook attempts at the partner, {len(sagas)} sagas "
          f"{dict(Counter(x['state'] for x in sagas))}, {len(records)} settlement records "
          f"{dict(Counter(r['outcome'] for r in records))}, {len(rbreaks)} recon breaks, "
          f"{sum(1 for f in files if f.get('replaces'))} correction files, {len(uses)} approver tokens used")
    for b in breaks:
        print("BREAK", b)
    print("oracle:", "PASS" if not breaks else f"FAIL ({len(breaks)} breaks)")
    return 1 if breaks else 0


if __name__ == "__main__":
    sys.exit(main())
