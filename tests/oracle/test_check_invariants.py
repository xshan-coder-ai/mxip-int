"""Proves each oracle check fires (python3 -m unittest discover tests/oracle)."""
import io
import json
import unittest
from unittest import mock
from check_invariants import (check, check_cpr_release, check_ngb_concurrency, check_finality, check_cpr_signatures, check_quote_cutoff, check_cpr_windows, check_webhook_ops, check_approvals, check_breaks, check_corrections, check_dr, check_failover, check_lost_windows, check_outbox, check_profiles, check_recon,
                              check_reversals, check_saga, check_webhooks, load_webhooks)

T = "01ARYZ6S41TSV4RRFFQ69G5FAV"
E = "MXE" + T


def j(i, typ, frm, to, ms, ev=None):
    return {"id": i, "mx_txn_id": T, "entry_type": typ, "from_state": frm, "to_state": to,
            "claim_version": 1, "evidence": ev or {}, "recorded_ms": ms}


GOOD_JOURNAL = [j(1, "ACCEPTED", None, "RECEIVED", 1000), j(2, "ATTEMPT_STARTED", "RECEIVED", "SUBMITTING", 2000),
                j(3, "OUTCOME_COMPLETED", "SUBMITTING", "COMPLETED", 3000)]
TXN = {"mx_txn_id": T, "e2e_id": E, "client_id": "c", "op_payment_ref": "R", "state": "COMPLETED"}
IDEM = [{"client_id": "c", "idem_key": "k", "mx_txn_id": T, "stored_status": 202}]
CALL = {"e2e_id": E, "status": 200, "logged_ms": 2500}


class OracleTest(unittest.TestCase):
    def test_clean_history_passes(self):
        self.assertEqual([], check([TXN], GOOD_JOURNAL, IDEM, [CALL]))

    def test_case_b_unknown_then_inquiry_passes(self):
        journal = GOOD_JOURNAL[:2] + [j(3, "OUTCOME_AMBIGUOUS", "SUBMITTING", "UNKNOWN", 3000),
                                      j(4, "INQUIRY_PROCESSING", "UNKNOWN", "UNKNOWN", 4000),
                                      j(5, "INQUIRY_RESOLVED", "UNKNOWN", "COMPLETED", 5000)]
        self.assertEqual([], check([TXN], journal, IDEM, [CALL]))

    def test_o1_double_posting(self):
        self.assertTrue(any(b.startswith("O1") for b in check([TXN], GOOD_JOURNAL, IDEM, [CALL, CALL])))

    def test_o1_call_before_attempt_started(self):
        early = dict(CALL, logged_ms=500)
        self.assertTrue(any("no ATTEMPT_STARTED" in b for b in check([TXN], GOOD_JOURNAL, IDEM, [early])))

    def test_o2_stored_202_for_rejected(self):
        self.assertTrue(any(b.startswith("O2") for b in check([dict(TXN, state="REJECTED")],
                        [j(1, "REJECTED_AT_ACCEPT", None, "REJECTED", 1)], IDEM, [])))

    def test_o4_failed_without_evidence_or_after_posting(self):
        failed = dict(TXN, state="FAILED")
        journal = GOOD_JOURNAL[:2] + [j(3, "OUTCOME_REJECTED_BY_BANK", "SUBMITTING", "FAILED", 3000,
                                        {"fault_code": "transport-101504"})]
        breaks = check([failed], journal, IDEM, [CALL])
        self.assertTrue(any("without definitive evidence" in b for b in breaks))
        self.assertTrue(any("but the mock posted" in b for b in breaks))

    def test_o5_completed_without_posting(self):
        self.assertTrue(any(b.startswith("O5") for b in check([TXN], GOOD_JOURNAL, IDEM, [])))

    def test_booked_behind_a_401_counts_as_posted_and_a_bare_401_does_not(self):
        self.assertEqual([], check([TXN], GOOD_JOURNAL, IDEM, [dict(CALL, status=401, booked=True)]))
        self.assertTrue(any(b.startswith("O5") for b in check([TXN], GOOD_JOURNAL, IDEM, [dict(CALL, status=401)])))
        failed = GOOD_JOURNAL[:2] + [j(3, "OUTCOME_REJECTED_BY_BANK", "SUBMITTING", "FAILED", 3000,
                                       {"fault_code": "ngb:AccountClosed"})]
        self.assertTrue(any("but the mock posted" in b for b in
                            check([dict(TXN, state="FAILED")], failed, IDEM, [dict(CALL, status=401, booked=True)])))

    def test_o10_gap_and_state_mismatch(self):
        gap = [GOOD_JOURNAL[0], GOOD_JOURNAL[2]]
        self.assertTrue(any("journal gap" in b for b in check([TXN], gap, IDEM, [dict(CALL, logged_ms=10)])))
        self.assertTrue(any("journal ends at" in b for b in check([dict(TXN, state="SETTLED")], GOOD_JOURNAL, IDEM, [CALL])))


DEL = {"mx_txn_id": T, "event_id": "evt-9", "sequence": 1, "status": "DELIVERED", "delivered_sequence": 1}
OK_HOOK = {"status": 200, "signature_ok": True, "event_id": "evt-9", "mx_txn_id": T, "payment_status": "COMPLETED",
           "body_event_id_matches_header": True}


class O9Test(unittest.TestCase):
    def test_delivered_and_accepted_passes(self):
        self.assertEqual([], check_webhooks([TXN], GOOD_JOURNAL, [DEL], [dict(OK_HOOK, status=503), OK_HOOK]))

    def test_undeliverable_with_journal_row_passes(self):
        j_und = GOOD_JOURNAL + [j(4, "WEBHOOK_UNDELIVERABLE", None, None, 4000)]
        self.assertEqual([], check_webhooks([TXN], j_und, [dict(DEL, status="UNDELIVERABLE")], []))

    def test_contradicting_status(self):
        self.assertTrue(any("said FAILED" in b for b in check_webhooks(
            [TXN], GOOD_JOURNAL, [DEL], [dict(OK_HOOK, payment_status="FAILED")])))

    def test_signature_rejected(self):
        self.assertTrue(any("rejected by the partner" in b for b in check_webhooks(
            [TXN], GOOD_JOURNAL, [DEL], [OK_HOOK, dict(OK_HOOK, status=401, signature_ok=False, reason="bad-signature")])))

    def test_delivered_without_partner_acceptance(self):
        self.assertTrue(any("never accepted" in b for b in check_webhooks([TXN], GOOD_JOURNAL, [DEL], [])))

    def test_final_state_without_outcome(self):
        self.assertTrue(any("still PENDING" in b for b in check_webhooks([TXN], GOOD_JOURNAL, [dict(DEL, status="PENDING")], [])))
        self.assertTrue(any("no webhook delivery record" in b for b in check_webhooks([TXN], GOOD_JOURNAL, [], [])))
        self.assertTrue(any("without a WEBHOOK_UNDELIVERABLE" in b for b in check_webhooks(
            [TXN], GOOD_JOURNAL, [dict(DEL, status="UNDELIVERABLE")], [])))


S = "01ARYZ6S41TSV4RRFFQ69G5SAG"
R = "01ARYZ6S41TSV4RRFFQ69G5REF"


def sj(i, typ, frm, to, actor="mxtl"):
    return {"id": i, "saga_id": S, "entry_type": typ, "from_state": frm, "to_state": to, "actor": actor, "evidence": {}}


REFUND = {"mx_txn_id": R, "e2e_id": "MXE" + R, "client_id": "mx-saga", "op_payment_ref": "RF-" + S,
          "state": "COMPLETED", "refund_of": T}
REFUNDED_SAGA = {"saga_id": S, "state": "REFUNDED", "mx_txn_id": T, "refund_txn_id": R}
REFUND_JOURNAL = [sj(1, "CPR_ATTEMPT_STARTED", None, None), sj(2, "CPR_DEFINITIVE_REFUSAL", "PAID", "COMPENSATING"),
                  sj(3, "REFUND_RELEASED", "COMPENSATING", "COMPENSATING", "ops.a+ops.b"),
                  sj(4, "REFUND_COMPLETED", "COMPENSATING", "REFUNDED")]
CPR_CALL = {"op": "RegisterFeePaid", "business_ref": S}


class SagaOracleTest(unittest.TestCase):
    def test_refund_path_passes(self):
        self.assertEqual([], check_saga([TXN, REFUND], [REFUNDED_SAGA], REFUND_JOURNAL, [CPR_CALL]))

    def test_registered_and_refunded(self):
        b = check_saga([TXN, REFUND], [dict(REFUNDED_SAGA, state="REGISTERED")], REFUND_JOURNAL, [])
        self.assertTrue(any("REGISTERED and refunded" in x for x in b))

    def test_two_live_refunds(self):
        b = check_saga([TXN, REFUND, dict(REFUND, mx_txn_id="X" * 26)], [REFUNDED_SAGA], REFUND_JOURNAL, [])
        self.assertTrue(any("live refunds" in x for x in b))

    def test_cpr_call_without_attempt_record(self):
        b = check_saga([TXN, REFUND], [REFUNDED_SAGA], REFUND_JOURNAL, [CPR_CALL, CPR_CALL])
        self.assertTrue(any("attempt records" in x for x in b))

    def test_compensation_on_unknown(self):
        j2 = [sj(1, "CPR_ATTEMPT_STARTED", None, None), sj(2, "CPR_AMBIGUOUS", "PAID", "COMPENSATING")]
        b = check_saga([TXN], [dict(REFUNDED_SAGA, state="COMPENSATING", refund_txn_id=None)], j2, [])
        self.assertTrue(any("entered COMPENSATING on CPR_AMBIGUOUS" in x for x in b))

    def test_refund_by_one_person(self):
        j2 = [dict(r, actor="ops.a+ops.a") if r["entry_type"] == "REFUND_RELEASED" else r for r in REFUND_JOURNAL]
        self.assertTrue(any("four-eyes" in x for x in check_saga([TXN, REFUND], [REFUNDED_SAGA], j2, [])))

    def test_refunded_before_refund_completes(self):
        b = check_saga([TXN, dict(REFUND, state="SUBMITTING")], [REFUNDED_SAGA], REFUND_JOURNAL, [])
        self.assertTrue(any("REFUNDED but refund" in x for x in b))


class ReconOracleTest(unittest.TestCase):
    REC = {"file_id": 1, "rec_no": 1, "rec_type": "POST", "e2e_id": E, "outcome": "MATCH"}

    def test_settled_with_match_passes(self):
        self.assertEqual([], check_recon([dict(TXN, state="SETTLED")], GOOD_JOURNAL, [self.REC], []))

    def test_settled_without_match(self):
        b = check_recon([dict(TXN, state="SETTLED")], GOOD_JOURNAL, [dict(self.REC, outcome="BREAK_FIELD_MISMATCH")], [])
        self.assertTrue(any(x.startswith("O12 SETTLED") for x in b))

    def test_exception_without_break(self):
        b = check_recon([dict(TXN, state="RECON_EXCEPTION")], GOOD_JOURNAL, [], [])
        self.assertTrue(any("without an open break" in x for x in b))
        closed = [{"break_type": "MISSING_IN_FILE", "mx_txn_id": T, "e2e_id": E, "file_id": 1, "rec_no": None,
                   "status": "CLOSED"}]
        b = check_recon([dict(TXN, state="RECON_EXCEPTION")], GOOD_JOURNAL, [], closed)   # re-flagged after closure
        self.assertTrue(any("without an open break" in x for x in b))

    def test_failed_from_absence(self):
        jr = GOOD_JOURNAL + [j(4, "SETTLEMENT_MISSING", "COMPLETED", "FAILED", 4000)]
        self.assertTrue(any("made FAILED" in x for x in check_recon([TXN], jr, [], [])))

    def test_unmatched_without_break(self):
        b = check_recon([], [], [dict(self.REC, e2e_id="MXE" + "Z" * 26, outcome="UNMATCHED")], [])
        self.assertTrue(any("unmatched record" in x for x in b))

    def test_webhook_under_exception_keeps_status(self):
        t = dict(TXN, state="RECON_EXCEPTION", status_before_exception="COMPLETED")
        att = [{"status": 200, "mx_txn_id": T, "payment_status": "COMPLETED", "event_id": "e1"}]
        self.assertEqual([], check_webhooks([t], GOOD_JOURNAL, [], att))


class ReversalOracleTest(unittest.TestCase):
    REV = {"file_id": 2, "rec_no": 1, "rec_type": "REV", "e2e_id": E, "outcome": "REVERSE"}
    REQ = j(4, "REVERSAL_REQUESTED", "SETTLED", "REVERSAL_PENDING", 4000, {"operator": "ops.a", "approver": "ops.b"})

    def test_confirmed_reversal_passes(self):
        t = dict(TXN, state="REVERSED")
        self.assertEqual([], check_reversals([t], GOOD_JOURNAL + [self.REQ], [self.REV], []))

    def test_reversed_without_rev_record(self):
        b = check_reversals([dict(TXN, state="REVERSED")], GOOD_JOURNAL, [], [])
        self.assertTrue(any("without a REV record" in x for x in b))

    def test_one_person_request(self):
        req = j(4, "REVERSAL_REQUESTED", "SETTLED", "REVERSAL_PENDING", 4000, {"operator": "ops.a", "approver": "ops.a"})
        self.assertTrue(any("four-eyes" in x for x in check_reversals([TXN], GOOD_JOURNAL + [req], [], [])))

    def test_refusal_must_return_to_a_posted_state(self):
        bad = j(5, "REVERSAL_REFUSED", "REVERSAL_PENDING", "FAILED", 5000, {"operator": "a", "approver": "b"})
        self.assertTrue(any("went to FAILED" in x for x in check_reversals([TXN], GOOD_JOURNAL + [bad], [], [])))

    def test_reversal_and_refund_never_both(self):
        refund = {"mx_txn_id": "R" * 26, "e2e_id": "MXE" + "R" * 26, "client_id": "mx-saga", "op_payment_ref": "RF",
                  "state": "COMPLETED", "refund_of": T}
        b = check_reversals([dict(TXN, state="REVERSED"), refund], GOOD_JOURNAL + [self.REQ], [self.REV], [])
        self.assertTrue(any("reversed by NGB and refunded" in x for x in b))
        self.assertTrue(any("while a refund is linked" in x for x in b))

    def test_break_outcome_needs_its_break(self):
        rec = dict(self.REV, outcome="BREAK_DUPLICATE_REVERSAL")
        self.assertTrue(any("without a DUPLICATE_REVERSAL break" in x for x in check_reversals([TXN], [], [rec], [])))
        self.assertEqual([], check_reversals([TXN], [], [rec], [{"e2e_id": E, "break_type": "DUPLICATE_REVERSAL"}]))

    def test_only_the_latest_webhook_must_match(self):
        t = dict(TXN, state="REVERSED")
        att = [{"status": 200, "mx_txn_id": T, "payment_status": "COMPLETED", "event_id": "e1", "sequence": 1},
               {"status": 200, "mx_txn_id": T, "payment_status": "REVERSING", "event_id": "e2", "sequence": 2},
               {"status": 200, "mx_txn_id": T, "payment_status": "REVERSED", "event_id": "e3", "sequence": 3}]
        dl = [{"mx_txn_id": T, "status": "DELIVERED", "event_id": "e3"}]
        self.assertEqual([], check_webhooks([t], GOOD_JOURNAL, dl, att))
        b = check_webhooks([t], GOOD_JOURNAL, dl, att[:2])
        self.assertTrue(any("latest webhook" in x and "REVERSING" in x for x in b))


class BreakOracleTest(unittest.TestCase):
    BRK = {"break_id": 7, "break_type": "FIELD_MISMATCH", "status": "CLOSED", "mx_txn_id": T, "e2e_id": E,
           "resolution": "MANUAL_RESOLUTION", "operator": "ops.a", "approver": "ops.b", "approver2": None, "evidence": {}}
    EVENTS = [{"id": 1, "break_id": 7, "from_status": None, "to_status": "OPEN", "actor": "r"},
              {"id": 2, "break_id": 7, "from_status": "OPEN", "to_status": "INVESTIGATING", "actor": "ops.a"},
              {"id": 3, "break_id": 7, "from_status": "INVESTIGATING", "to_status": "PROPOSED", "actor": "ops.a"},
              {"id": 4, "break_id": 7, "from_status": "PROPOSED", "to_status": "CLOSED", "actor": "ops.b"}]
    RES = j(5, "MANUAL_RESOLUTION", "RECON_EXCEPTION", "SETTLED", 5000,
            {"break_id": 7, "operator": "ops.a", "approver": "ops.b"})

    def test_four_eyes_closure_passes(self):
        self.assertEqual([], check_breaks([TXN], [self.RES], [], [self.BRK], self.EVENTS))

    def test_closed_by_one_name(self):
        b = check_breaks([TXN], [], [], [dict(self.BRK, approver="ops.a")], self.EVENTS)
        self.assertTrue(any("two distinct names" in x for x in b))

    def test_write_off_needs_a_third_name(self):
        b = check_breaks([TXN], [], [], [dict(self.BRK, resolution="WRITTEN_OFF", approver2="ops.a")], self.EVENTS)
        self.assertTrue(any("second distinct finance approver" in x for x in b))

    def test_auto_matched_needs_a_match_record(self):
        auto = dict(self.BRK, resolution="AUTO_MATCHED", operator=None, approver=None,
                    evidence={"matched_record": {"file_id": 2, "rec_no": 1}})
        ev = [{"id": 1, "break_id": 7, "from_status": None, "to_status": "TIMING", "actor": "r"},
              {"id": 2, "break_id": 7, "from_status": "TIMING", "to_status": "CLOSED", "actor": "r"}]
        rec = {"file_id": 2, "rec_no": 1, "rec_type": "POST", "e2e_id": E, "outcome": "MATCH"}
        self.assertEqual([], check_breaks([TXN], [], [rec], [auto], ev))
        self.assertTrue(any("AUTO_MATCHED" in x for x in check_breaks([TXN], [], [dict(rec, outcome="NOTE")], [auto], ev)))

    def test_event_chain_must_follow_the_lifecycle(self):
        bad = self.EVENTS[:1] + [{"id": 2, "break_id": 7, "from_status": "OPEN", "to_status": "CLOSED", "actor": "x"}]
        self.assertTrue(any("not in FIG-CH40-02" in x for x in check_breaks([TXN], [], [], [self.BRK], bad)))
        self.assertTrue(any("events end in" in x for x in check_breaks([TXN], [], [], [self.BRK], self.EVENTS[:3])))

    def test_leaving_exception_outside_mx_resolve(self):
        sneaky = j(5, "SETTLEMENT_MATCH", "RECON_EXCEPTION", "SETTLED", 5000)
        self.assertTrue(any("not mx_resolve" in x for x in check_breaks([TXN], [sneaky], [], [self.BRK], self.EVENTS)))

    def test_resolution_must_name_the_closing_pair(self):
        other = j(5, "MANUAL_RESOLUTION", "RECON_EXCEPTION", "SETTLED", 5000, {"break_id": 7, "operator": "x", "approver": "y"})
        self.assertTrue(any("names differ" in x for x in check_breaks([TXN], [other], [], [self.BRK], self.EVENTS)))
        orphan = j(5, "MANUAL_RESOLUTION", "RECON_EXCEPTION", "SETTLED", 5000, {"break_id": 99})
        self.assertTrue(any("without a CLOSED break" in x for x in check_breaks([TXN], [orphan], [], [self.BRK], self.EVENTS)))


class CorrectionApprovalTest(unittest.TestCase):
    FILES = [{"file_id": 4, "ngb_file_id": "NGB-STL-4", "replaces": None, "status": "DONE"},
             {"file_id": 5, "ngb_file_id": "NGB-STL-4-C1", "replaces": "NGB-STL-4", "status": "DONE"}]
    ORIG = [{"file_id": 4, "rec_no": 1, "rec_type": "POST", "e2e_id": E, "ngb_ref": "N1", "outcome": "REPEAT"},
            {"file_id": 4, "rec_no": 2, "rec_type": "POST", "e2e_id": "MXE2", "ngb_ref": "N2", "outcome": "REPEAT"}]
    CORR = [{"file_id": 5, "rec_no": 1, "rec_type": "POST", "e2e_id": E, "ngb_ref": "N1", "outcome": "BREAK_CORRECTION"}]
    WD = [{"break_type": "WITHDRAWN_IN_CORRECTION", "mx_txn_id": "T2", "e2e_id": "MXE2", "file_id": 4, "rec_no": 2,
           "status": "OPEN"}]

    def test_clean_correction_passes(self):
        self.assertEqual([], check_corrections([], self.FILES, self.ORIG + self.CORR, self.WD, []))

    def test_dropped_record_needs_withdrawn_break(self):
        b = check_corrections([], self.FILES, self.ORIG + self.CORR, [], [])
        self.assertTrue(any("WITHDRAWN_IN_CORRECTION" in x for x in b))

    def test_correction_never_applies_or_undoes(self):
        b = check_corrections([], self.FILES, self.ORIG + [dict(self.CORR[0], outcome="MATCH")], self.WD, [])
        self.assertTrue(any("applied as MATCH" in x for x in b))
        undo = j(9, "SETTLEMENT_BREAK", "SETTLED", "COMPLETED", 9000, {"break_type": "WITHDRAWN_IN_CORRECTION"})
        self.assertTrue(any("by a correction" in x for x in check_corrections([undo], self.FILES, self.ORIG + self.CORR, self.WD, [])))

    def test_one_correction_per_file(self):
        two = self.FILES + [{"file_id": 6, "ngb_file_id": "NGB-STL-4-C2", "replaces": "NGB-STL-4", "status": "STAGED"}]
        self.assertTrue(any("2 accepted corrections" in x for x in check_corrections([], two, self.ORIG + self.CORR, self.WD, [])))

    BRK = {"break_id": 7, "status": "CLOSED", "resolution": "MANUAL_RESOLUTION", "operator": "ops.a", "approver": "ops.b"}
    USE = {"jti": "j1", "subject": "ops.b", "action": "break.approve", "target": "7"}

    def test_closure_needs_a_verified_token(self):
        self.assertEqual([], check_approvals([], [], [self.BRK], [], [self.USE]))
        self.assertTrue(any("presented no verified" in x for x in check_approvals([], [], [self.BRK], [], [])))
        other = dict(self.USE, subject="ops.c")
        self.assertTrue(any("presented no verified" in x for x in check_approvals([], [], [self.BRK], [], [other])))

    def test_reversal_refund_and_revalidation_tokens(self):
        req = j(3, "REVERSAL_REQUESTED", "SETTLED", "REVERSAL_PENDING", 3000, {"operator": "ops.a", "approver": "ops.b"})
        self.assertTrue(any("reversal.request" in x for x in check_approvals([req], [], [], [], [])))
        rel = {"saga_id": "S1", "entry_type": "REFUND_RELEASED", "actor": "fin.a+fin.b", "evidence": {}}
        self.assertTrue(any("refund.release" in x for x in check_approvals([], [rel], [], [], [])))
        ok = {"jti": "r1", "subject": "fin.b", "action": "refund.release", "target": "S1"}
        opu = {"jti": "o1", "subject": "fin.a", "action": "refund.release", "target": "S1", "kind": "operator"}
        self.assertTrue(any("operator fin.a presented no verified" in x for x in check_approvals([], [rel], [], [], [ok])))
        self.assertEqual([], check_approvals([], [rel], [], [], [ok, opu]))
        rv = {"file_id": 2, "operator": "ops.a", "approver": "ops.b", "approval_jti": "x", "outcome": "STILL_QUARANTINED"}
        self.assertTrue(any("revalidation of file 2" in x for x in check_approvals([], [], [], [rv], [])))
        fine = {"jti": "x", "subject": "ops.b", "action": "file.revalidate", "target": "2"}
        fop = {"jti": "y", "subject": "ops.a", "action": "file.revalidate", "target": "2", "kind": "operator"}
        self.assertEqual([], check_approvals([], [], [], [rv], [fine, fop]))

    def test_operator_events_need_operator_tokens(self):
        ev = [{"id": 1, "break_id": 7, "from_status": None, "to_status": "OPEN", "actor": "reconciliation"},
              {"id": 2, "break_id": 7, "from_status": "OPEN", "to_status": "INVESTIGATING", "actor": "ops.a"}]
        self.assertTrue(any("break.acknowledge" in x for x in check_approvals([], [], [], [], [], ev)))
        use = {"jti": "a", "subject": "ops.a", "action": "break.acknowledge", "target": "7", "kind": "operator"}
        self.assertEqual([], check_approvals([], [], [], [], [use], ev))
        asap = dict(use, kind="approver")                    # an approver-use token never counts for the operator
        self.assertTrue(any("break.acknowledge" in x for x in check_approvals([], [], [], [], [asap], ev)))

    def test_lost_windows(self):
        import datetime as dt
        now = dt.datetime(2026, 12, 15, 9, 0, tzinfo=dt.timezone.utc)          # Tuesday 12:00 +03:00
        files = [{"file_id": 1, "replaces": None, "status": "DONE", "business_date": "2026-12-06", "file_seq": 1},
                 {"file_id": 2, "replaces": None, "status": "DONE", "business_date": "2026-12-14", "file_seq": 2}]
        days = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-13"]     # Mon-Thu, Sun
        lw = [{"break_id": i, "break_key": "LOST_WINDOW:DAY:" + d, "status": "OPEN", "break_type": "LOST_WINDOW"}
              for i, d in enumerate(days)]
        self.assertEqual([], check_lost_windows(files, lw, now))
        b = check_lost_windows(files, lw[:-1], now)
        self.assertTrue(any("2026-12-13" in x for x in b))                   # Sunday missing
        closed = lw[:-1] + [dict(lw[-1], status="CLOSED")]
        self.assertTrue(any("2026-12-13" in x for x in check_lost_windows(files, closed, now)))
        fri = lw + [{"break_id": 9, "break_key": "LOST_WINDOW:DAY:2026-12-11", "status": "OPEN", "break_type": "LOST_WINDOW"}]
        self.assertTrue(any("non-business day" in x for x in check_lost_windows(files, fri, now)))
        dup = files + [{"file_id": 3, "replaces": None, "status": "DONE", "business_date": "2026-12-14", "file_seq": 2}]
        self.assertTrue(any("sequence 2 of 2026" in x for x in check_lost_windows(dup, lw, now)))
        early = dt.datetime(2026, 12, 15, 2, 0, tzinfo=dt.timezone.utc)      # 05:00 +03: Monday's file not due yet
        self.assertEqual([], check_lost_windows(files[:1], lw, early))


class DrRegisterTest(unittest.TestCase):
    REC = {"file_id": 9, "rec_no": 1, "rec_type": "POST", "e2e_id": "MXE" + T, "ngb_ref": "N", "outcome": "UNMATCHED",
           "amount_minor": 75000, "currency": "IQD", "creditor_account": "C75"}
    PRES = {"entry_id": 1, "listed_mx_txn_id": T, "status": "PRESENT", "amount_minor": 75000, "currency": "IQD",
            "creditor_account": "C75", "record_file_id": 9, "record_no": 1, "e2e_id": "MXE" + T, "evidence": {},
            "operator": "ops.a", "approver": "ops.b", "accepted_ms": 0, "closed_ms": 1000}
    HOLD = {"hold_id": 1, "entry_id": 1, "kind": "ROW", "status": "RELEASED", "outcome": "PRESENT", "evidence": {"x": 1},
            "operator": "ops.a", "approver": "ops.b"}
    USES = [{"action": "dr.present", "target": "1", "subject": "ops.a", "kind": "operator"},
            {"action": "dr.present", "target": "1", "subject": "ops.b", "kind": "approver"}]

    def test_present_with_tokens_passes(self):
        self.assertEqual([], check_dr([self.PRES], [self.HOLD], [self.REC], self.USES))

    def test_present_needs_both_tokens_and_the_payments_record(self):
        self.assertTrue(any("operator ops.a presented no" in x for x in check_dr([self.PRES], [self.HOLD], [self.REC], self.USES[1:])))
        other = dict(self.REC, e2e_id="MXE" + "Z" * 26)
        self.assertTrue(any("another payment" in x for x in check_dr([self.PRES], [self.HOLD], [other], self.USES)))

    def test_absent_rules(self):
        ab = dict(self.PRES, status="ABSENT", evidence={"ngb_letter": "x"}, closed_ms=86_400_000 + 1)
        uses = [dict(u, action="dr.absent") for u in self.USES]
        hold = dict(self.HOLD, outcome="ABSENT")
        b = check_dr([ab], [hold], [self.REC], uses)                       # file holds its record
        self.assertTrue(any("although the file holds" in x for x in b))
        self.assertEqual([], check_dr([ab], [hold], [], uses))
        early = dict(ab, closed_ms=1000)
        self.assertTrue(any("finality window" in x for x in check_dr([early], [hold], [], uses)))
        noletter = dict(ab, evidence={})
        self.assertTrue(any("letter" in x for x in check_dr([noletter], [hold], [], uses)))

    def test_holds_end_with_entries(self):
        held = dict(self.HOLD, status="HELD", outcome=None)
        self.assertTrue(any("still HELD" in x for x in check_dr([self.PRES], [held], [self.REC], self.USES)))
        apart = dict(self.HOLD, outcome="ABSENT")
        self.assertTrue(any("apart from its entry" in x for x in check_dr([self.PRES], [apart], [self.REC], self.USES)))

    def test_holiday_never_a_lost_window(self):
        import datetime as dt
        now = dt.datetime(2026, 12, 15, 9, 0, tzinfo=dt.timezone.utc)
        files = [{"file_id": 1, "replaces": None, "status": "DONE", "business_date": "2026-12-13", "file_seq": 1},
                 {"file_id": 2, "replaces": None, "status": "DONE", "business_date": "2026-12-14", "file_seq": 2}]
        hol = [{"break_id": 1, "break_key": "LOST_WINDOW:DAY:2026-12-10", "status": "OPEN", "break_type": "LOST_WINDOW"}]
        self.assertTrue(any("NGB holiday" in x for x in check_lost_windows(files, hol, now, holidays=["2026-12-10"])))
        self.assertEqual([], check_lost_windows(files, [], now, holidays=["2026-12-10"]))


class FailoverTest(unittest.TestCase):
    def test_sent_twice_and_recreated_postings(self):
        txn = dict(TXN)
        jr = [j(1, "DR_RECREATED", None, "RECEIVED", 1, {}), j(2, "DR_RUNBOOK_ATTEMPT", "RECEIVED", "SUBMITTING", 2, {})]
        jr[0]["claim_version"] = 1_000_000
        jr[1]["claim_version"] = 1_000_001
        one = [{"e2e_id": E, "status": 200, "logged_ms": 1}]
        self.assertEqual([], check_failover([txn], jr, one, [], []))
        self.assertTrue(any("sent 2 times" in x for x in check_failover([txn], jr, one * 2, [], [])))
        self.assertTrue(any("0 postings" in x for x in check_failover([txn], jr, [], [], [])))
        low = [dict(jr[0], claim_version=5)]
        self.assertTrue(any("below E" in x for x in check_failover([txn], low, one, [], [])))

    def test_webhook_sequences_never_regress(self):
        a = [{"status": 200, "sequence": 1_000_001, "mx_txn_id": T}, {"status": 200, "sequence": 2, "mx_txn_id": T}]
        self.assertTrue(any("regressed" in x for x in check_failover([], [], [], a, [])))
        ok = [{"status": 200, "sequence": 1, "mx_txn_id": T}, {"status": 503, "sequence": 0, "mx_txn_id": T},
              {"status": 200, "sequence": 1_000_000, "mx_txn_id": T}, {"status": 200, "sequence": 1, "mx_txn_id": T,
                                                                       "reason": "duplicate"}]
        self.assertEqual([], check_failover([], [], [], ok, []))

    def test_runbook_four_eyes_and_order(self):
        rb = [{"step": "HOLD_ON_START", "operator": "startup", "approver": None},
              {"step": "DECLARE", "operator": "ops.a", "approver": "ops.b"},
              {"step": "RESUME", "operator": "ops.a", "approver": "ops.b"}]
        self.assertTrue(any("before DR_EPOCH" in x for x in check_failover([], [], [], [], rb)))
        rb2 = rb[:2] + [{"step": "EPOCH", "operator": "ops.a", "approver": "ops.a"}] + rb[2:]
        self.assertTrue(any("four-eyes" in x for x in check_failover([], [], [], [], rb2)))


class ProfileOutboxTest(unittest.TestCase):
    CUR = [{"code": "IQD", "max_accept_decimals": 0}, {"code": "USD", "max_accept_decimals": 2}]

    def test_profile_or_default(self):
        t = dict(TXN, client_id="partner-b", amount_text="10.500", currency="IQD")
        prof = [{"client_id": "partner-b", "currency": "IQD", "max_accept_decimals": 3}]
        self.assertEqual([], check_profiles([t], prof, self.CUR))
        self.assertTrue(any("O23" in x for x in check_profiles([t], [], self.CUR)))           # default 0
        self.assertEqual([], check_profiles([dict(t, state="REJECTED")], [], self.CUR))     # refused: fine

    def test_outbox_lost_and_order(self):
        rows = [{"id": 1, "aggregate_id": T, "routing_key": "payment.received", "published_us": 10},
                {"id": 2, "aggregate_id": T, "routing_key": "payment.final", "published_us": 20}]
        self.assertEqual([], check_outbox(rows))
        self.assertTrue(any("never published" in x for x in check_outbox(rows + [dict(rows[1], id=3, published_us=None)])))
        swapped = [dict(rows[0], published_us=30), rows[1]]
        self.assertTrue(any("before earlier row" in x for x in check_outbox(swapped)))


class M13OracleTest(unittest.TestCase):
    def test_redelivery_keeps_event_and_sequence(self):
        j = [{"mx_txn_id": "T1", "entry_type": "WEBHOOK_REDELIVERY_MARKED", "recorded_ms": 1000,
              "evidence": {"event_id": "evt-1", "sequence": 2}}]
        ok = [{"event_id": "evt-1", "sequence": 2, "status": 200, "received_ms": 1500}]
        self.assertEqual([], check_webhook_ops(j, ok))
        self.assertTrue(any("O25" in x for x in check_webhook_ops(j, [dict(ok[0], sequence=3)])))   # new sequence
        self.assertTrue(any("O25" in x for x in check_webhook_ops(j, [dict(ok[0], event_id="evt-9")])))

    def test_not_before_honoured(self):
        j = [{"mx_txn_id": "T1", "entry_type": "WEBHOOK_NOT_BEFORE", "recorded_ms": 1000,
              "evidence": {"event_id": "evt-1", "sequence": 1, "not_before_ms": 21000}}]
        first = {"event_id": "evt-1", "sequence": 1, "status": 503, "received_ms": 900}
        done = {"event_id": "evt-1", "sequence": 1, "status": 200, "received_ms": 21500}
        self.assertEqual([], check_webhook_ops(j, [first, done]))
        early = dict(done, status=503, received_ms=8000)
        self.assertTrue(any("before its not-before" in x for x in check_webhook_ops(j, [first, early, done])))
        self.assertTrue(any("never delivered" in x for x in check_webhook_ops(j, [first])))

    def test_cpr_window_pauses_clocks(self):
        w = [{"window_id": 1, "starts_ms": 10_000, "ends_ms": 70_000}]
        sg = [{"saga_id": "S1", "paid_ms": 20_000, "paused_ms": 50_000, "paused_now": False}]
        j = [{"saga_id": "S1", "entry_type": "CLOCK_PAUSED", "recorded_ms": 20_100},
             {"saga_id": "S1", "entry_type": "CLOCK_RESUMED", "recorded_ms": 70_100},
             {"saga_id": "S1", "entry_type": "CPR_ATTEMPT_STARTED", "recorded_ms": 71_000}]
        self.assertEqual([], check_cpr_windows(w, sg, j, review_ms=100_000, now_ms=200_000))
        inside = j + [{"saga_id": "S1", "entry_type": "CPR_ATTEMPT_STARTED", "recorded_ms": 30_000}]
        self.assertTrue(any("inside a CPR window" in x for x in check_cpr_windows(w, sg, inside, now_ms=200_000)))
        review = j + [{"saga_id": "S1", "entry_type": "STEP_CLOCK_REVIEW", "recorded_ms": 130_000}]   # 110 s gross, 60 s net
        self.assertTrue(any("review" in x for x in check_cpr_windows(w, sg, review, review_ms=100_000, now_ms=200_000)))
        self.assertEqual([], check_cpr_windows(w, sg, j + [{"saga_id": "S1", "entry_type": "STEP_CLOCK_REVIEW",
                                                             "recorded_ms": 171_000}], review_ms=100_000, now_ms=200_000))
        self.assertTrue(any("still paused" in x for x in check_cpr_windows(w, [dict(sg[0], paused_now=True)], j[:1], now_ms=200_000)))
        self.assertEqual([], check_cpr_windows(w, [dict(sg[0], paused_now=True)], j[:1], now_ms=40_000))   # window open


class M14OracleTest(unittest.TestCase):
    W = [{"window_id": 1, "starts_ms": 10_000, "ends_ms": 40_000}]   # effective end (cancelled at 40 s)

    def test_no_quote_inside_window(self):
        q = [{"quote_id": "Q1", "permit_id": "P", "created_ms": 5_000}]
        self.assertEqual([], check_cpr_release(self.W, [], q, []))
        self.assertTrue(any("O27" in x for x in check_cpr_release(self.W, [], [dict(q[0], created_ms=20_000)], [])))

    def test_release_after_ok_probe(self):
        probes = [{"probe_id": 1, "result": "FAILED", "completed_ms": 45_000},
                  {"probe_id": 2, "result": "OK", "completed_ms": 60_000}]
        rel = {"saga_id": "S1", "entry_type": "STEP_RELEASED", "recorded_ms": 61_000, "evidence": {"reason": "CPR_PROBE_OK", "probe_id": 2}}
        self.assertEqual([], check_cpr_release(self.W, probes, [], [rel]))
        self.assertTrue(any("O28" in x for x in check_cpr_release(self.W, probes, [], [dict(rel, evidence={"probe_id": 1})])))
        self.assertTrue(any("O28" in x for x in check_cpr_release(self.W, probes, [], [dict(rel, recorded_ms=50_000)])))
        stale = [{"probe_id": 3, "result": "OK", "completed_ms": 5_000}]                    # before the window
        self.assertTrue(any("O28" in x for x in check_cpr_release(self.W, stale, [], [dict(rel, evidence={"probe_id": 3})])))
        self.assertEqual([], check_cpr_release(self.W, [], [], [dict(rel, evidence={"reason": "NO_TEST_PERMIT"})]))
        self.assertTrue(any("inside" in x for x in check_cpr_release(self.W, probes, [], [dict(rel, recorded_ms=20_000)])))


class M15OracleTest(unittest.TestCase):
    def test_quote_cutoff(self):
        w = [{"window_id": 1, "created_ms": 1_000, "starts_ms": 100_000, "ends_ms": 200_000, "cancel_ms": None}]
        q = {"quote_id": "Q1", "permit_id": "P", "created_ms": 2_000, "expires_ms": 50_000}
        self.assertEqual([], check_quote_cutoff(w, [q], bound_ms=40_000))                       # 90 s < 100 s
        self.assertTrue(any("O29" in x for x in check_quote_cutoff(w, [q], bound_ms=60_000)))    # 110 s >= 100 s
        self.assertEqual([], check_quote_cutoff(w, [dict(q, created_ms=500)], bound_ms=60_000))  # window announced later
        self.assertEqual([], check_quote_cutoff([dict(w[0], cancel_ms=1_500)], [q], bound_ms=60_000))   # cancelled first
        self.assertEqual([], check_quote_cutoff(w, [dict(q, created_ms=250_000, expires_ms=300_000)], bound_ms=60_000))  # over


class M16OracleTest(unittest.TestCase):
    def test_every_cpr_call_signed_by_mx(self):
        ok = {"op": "RegisterFeePaid", "business_ref": "S1", "signature": "valid", "signature_valid": True}
        self.assertEqual([], check_cpr_signatures([ok]))
        untrusted = dict(ok, signature="untrusted", signature_valid=True)      # CPR holds another key: MX still signed
        self.assertEqual([], check_cpr_signatures([untrusted]))
        self.assertTrue(any("O30" in x for x in check_cpr_signatures([dict(ok, signature="missing", signature_valid=False)])))
        self.assertTrue(any("O30" in x for x in check_cpr_signatures([dict(ok, signature_valid=None)])))
        self.assertEqual([], check_cpr_signatures([dict(ok, signature="invalid", signature_valid=False, lab_direct=True)]))


class M18OracleTest(unittest.TestCase):
    def rows(self, failed_ms=200_000, ev=None):
        return [
            {"id": 1, "mx_txn_id": "T", "entry_type": "OUTCOME_AMBIGUOUS", "from_state": "SUBMITTING", "to_state": "UNKNOWN", "recorded_ms": 100_000},
            {"id": 2, "mx_txn_id": "T", "entry_type": "INQUIRY_NOT_FOUND", "from_state": "UNKNOWN", "to_state": "UNKNOWN", "recorded_ms": 120_000},
            {"id": 3, "mx_txn_id": "T", "entry_type": "INQUIRY_RESOLVED", "from_state": "UNKNOWN", "to_state": "FAILED", "recorded_ms": failed_ms,
             "evidence": ev or {"evidence_type": "NGB_NOT_FOUND_AFTER_FINALITY", "unknown_for_s": 95}},
        ]

    def test_finality(self):
        self.assertEqual([], check_finality(self.rows(), finality_s=90))
        self.assertTrue(any("O31" in x for x in check_finality(self.rows(failed_ms=150_000), finality_s=90)))   # 50 s
        self.assertTrue(any("O31" in x for x in check_finality(self.rows(ev={"evidence_type": "NGB_NOT_FOUND_AFTER_FINALITY", "unknown_for_s": 30}), finality_s=90)))
        self.assertTrue(any("O31" in x for x in check_finality(self.rows(ev={"evidence_type": "OTHER"}), finality_s=90)))
        posted = self.rows()[:2] + [dict(self.rows()[2], to_state="COMPLETED", evidence={"evidence_type": "NGB_INQUIRY_POSTED"})]
        self.assertEqual([], check_finality(posted, finality_s=90))


class M20OracleTest(unittest.TestCase):
    def test_ngb_concurrency(self):
        self.assertEqual([], check_ngb_concurrency({"max_in_flight": 8}, 8))
        self.assertTrue(any("O32" in x for x in check_ngb_concurrency({"max_in_flight": 9}, 8)))
        self.assertEqual([], check_ngb_concurrency({"max_in_flight": 99}, 0))     # limit not configured
        self.assertEqual([], check_ngb_concurrency(None, 8))                      # mock without stats


class WebhookReceiversTest(unittest.TestCase):
    def test_attempts_of_every_receiver_are_read(self):
        def answer(url, timeout):
            return io.BytesIO(json.dumps({"attempts": [url]}).encode())
        with mock.patch("urllib.request.urlopen", answer):
            self.assertEqual(["http://a/__admin/webhooks"], load_webhooks("http://a"))
            self.assertEqual(["http://a/__admin/webhooks", "http://b/__admin/webhooks"], load_webhooks("http://a, http://b"))


if __name__ == "__main__":
    unittest.main()
