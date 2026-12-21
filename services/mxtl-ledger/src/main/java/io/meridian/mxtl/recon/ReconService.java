package io.meridian.mxtl.recon;

import io.meridian.mxtl.config.MxtlProperties;
import io.meridian.mxtl.domain.Json;
import io.meridian.mxtl.domain.TxnState;
import io.meridian.mxtl.repo.LedgerRepository;
import io.meridian.mxtl.repo.LedgerRepository.TxnRow;
import io.meridian.mxtl.service.SagaService;
import java.time.LocalDate;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * Matching (D-CH40-2): key e2e_id, every field equal; only a full match settles; only a contradiction, or a
 * COMPLETED row still missing past the tolerance, opens RECON_EXCEPTION on an unflagged row; absence is never a
 * failure. {@code classify} follows the handbook's mx_recon_classify (CH-40 §5.1) branch by branch (Java, not a
 * database function); actions follow TBL-CH40-04. One record per transaction; a run first re-reads every record whose
 * outcome is NULL (CARRY), so a crash costs one run. Labelled corrections (`replaces`) are reconciled after their
 * original ({@code withdrawals}); UNMATCHED records are re-read each run, so a row recreated from the DR lost-window
 * register (DrRunbookService) matches its waiting record.
 */
@Service
public class ReconService {

    private static final Logger log = LoggerFactory.getLogger(ReconService.class);
    private static final long RUN_LOCK = 0x4d58_5245_434f_4e31L;   // "MXRECON1"
    private static final Set<TxnState> BREAK_TO_EXCEPTION =
            Set.of(TxnState.UNKNOWN, TxnState.COMPLETED, TxnState.SETTLED, TxnState.FAILED);

    private final JdbcClient jdbc;
    private final LedgerRepository ledger;
    private final SagaService sagas;
    private final MxtlProperties props;
    private final TransactionTemplate tx;        // run lock (outer)
    private final TransactionTemplate own;       // one record, or the DONE + second pass, per transaction

    public ReconService(JdbcClient jdbc, LedgerRepository ledger, SagaService sagas, MxtlProperties props,
                        PlatformTransactionManager tm) {
        this.jdbc = jdbc;
        this.ledger = ledger;
        this.sagas = sagas;
        this.props = props;
        this.tx = new TransactionTemplate(tm);
        this.own = new TransactionTemplate(tm);
        this.own.setPropagationBehavior(org.springframework.transaction.TransactionDefinition.PROPAGATION_REQUIRES_NEW);
    }

    record Rec(long fileId, int recNo, String type, String e2e, String ngbRef, String origRef, long minor,
               String currency, String debit, String creditor) {}

    @Scheduled(fixedDelayString = "${mxtl.recon.interval}", initialDelay = 20_000)
    public void scheduledRun() {
        try {
            run();
            escalateOverdue();
        } catch (RuntimeException e) {
            log.error("reconciliation run failed; next run re-reads NULL outcomes", e);
        }
    }

    /** One run at a time (run lock); files by business date and sequence, records in order. */
    public void run() {
        // Unmatched records are re-read each run (CH-40 COR-065): once a row with that e2e_id exists (e.g. a DR entry
        // recreated under its mx_txn_id, TBL-CH40-07 row 1) the waiting record is matched. Re-read files skip the second
        // pass, which already ran when they were first reconciled.
        List<Long> reread = tx.execute(st -> jdbc.sql("""
                WITH r AS (
                  UPDATE mx_settlement_record s SET outcome = NULL
                   WHERE s.outcome = 'UNMATCHED' AND EXISTS (SELECT 1 FROM mx_transaction t WHERE t.e2e_id = s.e2e_id)
                  RETURNING s.file_id)
                UPDATE mx_settlement_file SET status = 'STAGED'
                 WHERE status = 'DONE' AND file_id IN (SELECT file_id FROM r) RETURNING file_id""")
                .query(Long.class).list());
        List<Long> files = jdbc.sql("""
                SELECT file_id FROM mx_settlement_file WHERE status = 'STAGED'
                 ORDER BY business_date, replaces IS NOT NULL, file_seq, file_id""")
                .query(Long.class).list();
        for (Long fileId : files) {
            if (!originalDone(fileId)) continue;   // a correction waits until its original is reconciled (§4.3)
            boolean secondPass = reread == null || !reread.contains(fileId);
            Boolean locked = tx.execute(st -> ledger.tryXactLock(RUN_LOCK) ? processFile(fileId, secondPass) : null);
            if (locked == null) return;   // another replica runs
        }
    }

    /** Processes NULL-outcome records of one file (each in its own transaction); DONE + second pass when none left. */
    private boolean processFile(long fileId, boolean secondPassAllowed) {
        List<Rec> recs = jdbc.sql("""
                SELECT file_id, rec_no, rec_type, e2e_id, ngb_ref, orig_ngb_ref, amount_minor, currency, debit_account,
                       creditor_account FROM mx_settlement_record WHERE file_id = :f AND outcome IS NULL ORDER BY rec_no""")
                .param("f", fileId)
                .query((rs, i) -> new Rec(rs.getLong(1), rs.getInt(2), rs.getString(3), rs.getString(4), rs.getString(5),
                        rs.getString(6), rs.getLong(7), rs.getString(8), rs.getString(9), rs.getString(10)))
                .list();
        for (Rec r : recs) {
            own.executeWithoutResult(st -> apply(r));
        }
        Integer open = jdbc.sql("SELECT count(*) FROM mx_settlement_record WHERE file_id = :f AND outcome IS NULL")
                .param("f", fileId).query(Integer.class).single();
        if (open == 0) {
            own.executeWithoutResult(st -> {
                jdbc.sql("UPDATE mx_settlement_file SET status = 'DONE' WHERE file_id = :f AND status = 'STAGED'")
                        .param("f", fileId).update();
                String replaces = jdbc.sql("SELECT replaces FROM mx_settlement_file WHERE file_id = :f")
                        .param("f", fileId).query(String.class).optional().orElse(null);
                if (replaces == null && secondPassAllowed) secondPass(fileId);
                else withdrawals(fileId, replaces);       // a correction says nothing about absent payments
            });
        }
        return true;
    }

    // ---------------------------------------------------------------- classify (mx_recon_classify)

    /** Takes the NGB settlement poll slot if the last poll is at least {@code minSeconds} old. */
    public boolean takePollSlot(int minSeconds) {
        return jdbc.sql("""
                UPDATE mx_poll_slot SET last_at = now()
                 WHERE name = 'ngb-settlement' AND last_at <= now() - make_interval(secs => :s)""")
                .param("s", minSeconds).update() == 1;
    }

    String classify(Rec r, Optional<TxnRow> row) {
        if (row.isEmpty()) return "UNMATCHED";
        TxnRow t = row.get();
        if (t.flagged() != null) return "NOTE_FLAGGED";
        List<Boolean> seenRow = jdbc.sql("""
                SELECT bool_or(p.orig_ngb_ref IS NOT DISTINCT FROM :o AND p.amount_minor = :a AND p.currency = :c
                               AND p.debit_account = :d AND p.creditor_account = :cr)
                  FROM mx_settlement_record p
                 WHERE p.e2e_id = :e AND p.ngb_ref = :r AND p.rec_type = :t AND p.outcome IS NOT NULL
                   AND NOT (p.file_id = :f AND p.rec_no = :n)""")
                .param("o", r.origRef()).param("a", r.minor()).param("c", r.currency()).param("d", r.debit())
                .param("cr", r.creditor()).param("e", r.e2e()).param("r", r.ngbRef()).param("t", r.type())
                .param("f", r.fileId()).param("n", r.recNo()).query(Boolean.class).list();
        Boolean seen = seenRow.isEmpty() ? null : seenRow.getFirst();   // NULL aggregate: never seen before
        if (seen != null) return seen ? "REPEAT" : "BREAK_CORRECTION";
        TxnState s = t.state();
        if (s == TxnState.REJECTED) return "BREAK_POSTED_UNSENT";
        if (s == TxnState.RECEIVED || (s == TxnState.SUBMITTING && "REV".equals(r.type()))) return "FLAG_POSTED_UNSENT";
        if ("REV".equals(r.type())) {
            if (t.ngbRef() == null || !t.ngbRef().equals(r.origRef())) return "BREAK_EVIDENCE";
            if (ledger.hasLiveRefund(t.mxTxnId())) return "BREAK_REFUND_AND_REVERSAL";
            if (s == TxnState.REVERSAL_PENDING) {
                return r.minor() == minor(t) && r.currency().equals(t.currency()) ? "REVERSE" : "BREAK_FIELD_MISMATCH";
            }
            if (s == TxnState.REVERSED) {
                // A second REV (another ngb_ref) for one reversed posting: NGB reversed it twice (T40-22).
                boolean other = jdbc.sql("""
                        SELECT EXISTS (SELECT 1 FROM mx_settlement_record p WHERE p.e2e_id = :e AND p.rec_type = 'REV'
                                         AND p.ngb_ref <> :r AND p.outcome IS NOT NULL)""")
                        .param("e", r.e2e()).param("r", r.ngbRef()).query(Boolean.class).single();
                return other ? "BREAK_DUPLICATE_REVERSAL" : "NOTE";
            }
            return "BREAK_UNEXPECTED_REVERSAL";
        }
        if (s == TxnState.SUBMITTING) return "CARRY";
        if (s == TxnState.FAILED) return "BREAK_FOUND_AFTER_FAILED";
        if (t.ngbRef() != null && !t.ngbRef().equals(r.ngbRef())) return "BREAK_DUPLICATE_POSTING";
        String debit = props.recon().debitAccount();
        if (r.minor() != minor(t) || !r.currency().equals(t.currency()) || !r.creditor().equals(t.creditor())
                || (debit != null && !debit.isBlank() && !debit.equals(r.debit()))) {
            return "BREAK_FIELD_MISMATCH";
        }
        if (s == TxnState.UNKNOWN || s == TxnState.COMPLETED) return "MATCH";
        if (Set.of(TxnState.SETTLED, TxnState.REVERSAL_PENDING, TxnState.REVERSED, TxnState.RECON_EXCEPTION).contains(s)) {
            return "NOTE";
        }
        return "BREAK_STATE";
    }

    private long minor(TxnRow t) {
        return t.amount().movePointRight(ledger.currencyExponent(t.currency())).longValueExact();
    }

    // ---------------------------------------------------------------- act (TBL-CH40-04)

    private void apply(Rec r) {
        Optional<TxnRow> row = ledger.lockTxnByE2e(r.e2e());
        String outcome = classify(r, row);
        Map<String, Object> ev = evidence(r, outcome);
        String stored = outcome;
        switch (outcome) {
            case "MATCH" -> settle(row.get(), r, ev);
            case "REVERSE" -> {
                TxnRow t = row.get();
                if (ledger.transition(t.mxTxnId(), t.claimVersion(), TxnState.REVERSAL_PENDING, TxnState.REVERSED, null, null)) {
                    ledger.journal(t.mxTxnId(), "REVERSAL_CONFIRMED", TxnState.REVERSAL_PENDING, TxnState.REVERSED,
                            t.claimVersion(), Json.objectString(ev), null);
                    ledger.emitPaymentFinal(t.mxTxnId(), TxnState.REVERSED);     // customer status REVERSED
                    sagas.onPaymentState(t.mxTxnId(), TxnState.REVERSED);
                }
            }
            case "FLAG_POSTED_UNSENT" -> {
                TxnRow t = row.get();
                ledger.flag(t.mxTxnId(), "CONFLICTING_EVIDENCE");      // claims and re-drive stop; P1
                ledger.journal(t.mxTxnId(), "SETTLEMENT_NOTE", t.state(), t.state(), t.claimVersion(), Json.objectString(ev), null);
                openBreak("POSTED_UNSENT", r, t.mxTxnId(), true);
            }
            case "CARRY" -> {
                ledger.setPostedHint(row.get().mxTxnId());               // no automatic FAILED; re-read next run
                stored = null;
            }
            case "UNMATCHED" -> openBreak("UNMATCHED_BANK_RECORD", r, null, false);   // never a new row or re-send
            case "NOTE_FLAGGED", "REPEAT", "NOTE" -> {
                TxnRow t = row.get();
                ledger.journal(t.mxTxnId(), "SETTLEMENT_NOTE", t.state(), t.state(), t.claimVersion(), Json.objectString(ev), null);
            }
            default -> {   // BREAK_*
                TxnRow t = row.get();
                String type = outcome.startsWith("BREAK_") ? outcome.substring(6) : outcome;
                boolean p1 = Set.of("DUPLICATE_POSTING", "FOUND_AFTER_FAILED", "POSTED_UNSENT", "REFUND_AND_REVERSAL",
                        "DUPLICATE_REVERSAL").contains(type);
                if (BREAK_TO_EXCEPTION.contains(t.state()) && !"EVIDENCE".equals(type)) {
                    if (ledger.transition(t.mxTxnId(), t.claimVersion(), t.state(), TxnState.RECON_EXCEPTION, null, null)) {
                        ledger.journal(t.mxTxnId(), "SETTLEMENT_BREAK", t.state(), TxnState.RECON_EXCEPTION, t.claimVersion(),
                                Json.objectString(ev), null);
                        sagas.onPaymentState(t.mxTxnId(), TxnState.RECON_EXCEPTION);
                    }
                } else {
                    ledger.journal(t.mxTxnId(), "SETTLEMENT_NOTE", t.state(), t.state(), t.claimVersion(), Json.objectString(ev), null);
                }
                openBreak(type, r, t.mxTxnId(), p1);
            }
        }
        jdbc.sql("UPDATE mx_settlement_record SET outcome = :o WHERE file_id = :f AND rec_no = :n")
                .param("o", stored).param("f", r.fileId()).param("n", r.recNo()).update();
    }

    /** SETTLEMENT_MATCH: UNKNOWN -> COMPLETED -> SETTLED (one webhook), or COMPLETED -> SETTLED. */
    private void settle(TxnRow t, Rec r, Map<String, Object> ev) {
        TxnState from = t.state();
        if (from == TxnState.UNKNOWN) {
            if (!ledger.transition(t.mxTxnId(), t.claimVersion(), TxnState.UNKNOWN, TxnState.COMPLETED, r.ngbRef(), null)) return;
            ledger.journal(t.mxTxnId(), "SETTLEMENT_MATCH", TxnState.UNKNOWN, TxnState.COMPLETED, t.claimVersion(),
                    Json.objectString(ev), null);
            ledger.emitPaymentFinal(t.mxTxnId(), TxnState.COMPLETED);
            sagas.onPaymentState(t.mxTxnId(), TxnState.COMPLETED);
            from = TxnState.COMPLETED;
        }
        if (ledger.transition(t.mxTxnId(), t.claimVersion(), from, TxnState.SETTLED, r.ngbRef(), null)) {
            ledger.journal(t.mxTxnId(), "SETTLEMENT_MATCH", from, TxnState.SETTLED, t.claimVersion(), Json.objectString(ev), null);
            sagas.onPaymentState(t.mxTxnId(), TxnState.SETTLED);
            closeTimingBreaks(t.mxTxnId(), r);
        }
    }

    // ---------------------------------------------------------------- what the file does not show (§5.2)

    private void secondPass(long fileId) {
        Map<String, Object> f = jdbc.sql("SELECT business_date, ngb_created_at FROM mx_settlement_file WHERE file_id = :f")
                .param("f", fileId).query((rs, i) -> {
                    Map<String, Object> m = new java.util.HashMap<>();
                    m.put("bd", rs.getObject(1, LocalDate.class));
                    m.put("created", rs.getObject(2, java.time.OffsetDateTime.class));
                    return m;
                }).single();
        if (f.get("bd") == null || f.get("created") == null) return;
        LocalDate bd = (LocalDate) f.get("bd");
        // An earlier file still HELD blocks the second pass. So does an earlier QUARANTINED file, but only until the
        // missing tolerance has passed since its date: its payments may be in it, yet a file nobody fixes must not stop
        // missing-in-file detection for good. A quarantined file has no parsed business date (the parse failed), so its
        // date is the day it was received (UTC); a fixed file is revalidated and staged under its real business date.
        int tolerance = props.recon().missingToleranceDays();
        boolean blocked = jdbc.sql("""
                SELECT EXISTS (SELECT 1 FROM mx_settlement_file
                                WHERE (status = 'HELD' AND business_date <= :bd)
                                   OR (status = 'QUARANTINED'
                                       AND coalesce(business_date, CAST(received_at AT TIME ZONE 'UTC' AS date)) <= :bd
                                       AND coalesce(business_date, CAST(received_at AT TIME ZONE 'UTC' AS date)) + :tol > :bd))""")
                .param("bd", bd).param("tol", tolerance).query(Boolean.class).single();
        if (blocked) return;
        List<String[]> missing = jdbc.sql("""
                SELECT t.mx_txn_id, t.e2e_id, CAST(t.completed_at AT TIME ZONE 'UTC' AS date)
                  FROM mx_transaction t
                 WHERE t.state = 'COMPLETED' AND t.flagged IS NULL AND date_trunc('second', t.completed_at) < :created
                   AND CAST(t.completed_at AT TIME ZONE 'UTC' AS date) <= :bd
                   AND NOT EXISTS (SELECT 1 FROM mx_settlement_record r WHERE r.e2e_id = t.e2e_id AND r.rec_type = 'POST')
                   AND NOT EXISTS (SELECT 1 FROM mx_recon_break b         -- people closed it on NGB's evidence (M7)
                                    WHERE b.break_key = 'MISSING_IN_FILE:' || t.e2e_id AND b.status = 'CLOSED')
                 FOR UPDATE OF t""")
                .param("created", f.get("created")).param("bd", bd)
                .query((rs, i) -> new String[] {rs.getString(1), rs.getString(2), rs.getString(3)}).list();
        for (String[] m : missing) {
            LocalDate expected = LocalDate.parse(m[2]);
            boolean past = !expected.plusDays(tolerance).isAfter(bd);
            Map<String, Object> ev = new LinkedHashMap<>();
            ev.put("evidence_type", "SETTLEMENT_BREAK");
            ev.put("break_type", "MISSING_IN_FILE");
            ev.put("file_id", fileId);
            ev.put("business_date", bd.toString());
            if (past) {
                TxnRow t = ledger.lockTxn(m[0]).orElseThrow();
                if (ledger.transition(t.mxTxnId(), t.claimVersion(), TxnState.COMPLETED, TxnState.RECON_EXCEPTION, null, null)) {
                    ledger.journal(t.mxTxnId(), "SETTLEMENT_BREAK", TxnState.COMPLETED, TxnState.RECON_EXCEPTION,
                            t.claimVersion(), Json.objectString(ev), null);
                    sagas.onPaymentState(t.mxTxnId(), TxnState.RECON_EXCEPTION);
                }
            }
            insertBreak("MISSING_IN_FILE:" + m[1], "MISSING_IN_FILE", m[0], m[1], fileId, null, null, past ? "OPEN" : "TIMING", false);
        }
        // NGB's creation time has second precision: a payment completed within that second is expected in the
        // next file, not flagged now. UNKNOWN rows without a record stay UNKNOWN (absence is not failure, CH-26 §5.3).
    }

    // ---------------------------------------------------------------- labelled corrections (§4.3, T40-05)

    private boolean originalDone(long fileId) {
        return jdbc.sql("""
                SELECT f.replaces IS NULL OR EXISTS (SELECT 1 FROM mx_settlement_file o
                                                      WHERE o.ngb_file_id = f.replaces AND o.status = 'DONE')
                  FROM mx_settlement_file f WHERE f.file_id = :f""")
                .param("f", fileId).query(Boolean.class).single();
    }

    /**
     * Each record of the replaced file that the correction drops (no record with the same e2e_id, ngb_ref and type)
     * opens WITHDRAWN_IN_CORRECTION; its row goes to RECON_EXCEPTION through SETTLEMENT_BREAK when its state allows,
     * else a note. Never an automatic undo: no row returns to an earlier state; a person closes the break (mx_resolve).
     */
    private void withdrawals(long fileId, String replaces) {
        List<Rec> dropped = jdbc.sql("""
                SELECT o.file_id, o.rec_no, o.rec_type, o.e2e_id, o.ngb_ref, o.orig_ngb_ref, o.amount_minor, o.currency,
                       o.debit_account, o.creditor_account
                  FROM mx_settlement_record o JOIN mx_settlement_file f ON f.file_id = o.file_id
                 WHERE f.ngb_file_id = :r AND f.status = 'DONE'
                   AND NOT EXISTS (SELECT 1 FROM mx_settlement_record c
                                    WHERE c.file_id = :f AND c.e2e_id = o.e2e_id AND c.ngb_ref = o.ngb_ref
                                      AND c.rec_type = o.rec_type)
                 ORDER BY o.rec_no""")
                .param("r", replaces).param("f", fileId)
                .query((rs, i) -> new Rec(rs.getLong(1), rs.getInt(2), rs.getString(3), rs.getString(4), rs.getString(5),
                        rs.getString(6), rs.getLong(7), rs.getString(8), rs.getString(9), rs.getString(10)))
                .list();
        for (Rec r : dropped) {
            Optional<TxnRow> row = ledger.lockTxnByE2e(r.e2e());
            Map<String, Object> ev = new LinkedHashMap<>();
            ev.put("evidence_type", "SETTLEMENT_BREAK");
            ev.put("break_type", "WITHDRAWN_IN_CORRECTION");
            ev.put("file_id", r.fileId());
            ev.put("rec_no", r.recNo());
            ev.put("correction_file_id", fileId);
            ev.put("replaces", replaces);
            ev.put("ngb_ref", r.ngbRef());
            ev.put("rec_type", r.type());
            String mxTxnId = null;
            if (row.isPresent()) {
                TxnRow t = row.get();
                mxTxnId = t.mxTxnId();
                if (t.flagged() == null && BREAK_TO_EXCEPTION.contains(t.state())
                        && ledger.transition(t.mxTxnId(), t.claimVersion(), t.state(), TxnState.RECON_EXCEPTION, null, null)) {
                    ledger.journal(t.mxTxnId(), "SETTLEMENT_BREAK", t.state(), TxnState.RECON_EXCEPTION, t.claimVersion(),
                            Json.objectString(ev), null);
                    sagas.onPaymentState(t.mxTxnId(), TxnState.RECON_EXCEPTION);
                } else {
                    ev.put("evidence_type", "SETTLEMENT_NOTE");
                    ledger.journal(t.mxTxnId(), "SETTLEMENT_NOTE", t.state(), t.state(), t.claimVersion(), Json.objectString(ev), null);
                }
            }
            insertBreak("WITHDRAWN_IN_CORRECTION:" + replaces + ":" + r.e2e() + ":" + r.ngbRef() + ":" + r.type(),
                    "WITHDRAWN_IN_CORRECTION", mxTxnId, r.e2e(), r.fileId(), r.recNo(), r.minor(), "OPEN", true);
        }
    }

    // ---------------------------------------------------------------- break register

    private void openBreak(String type, Rec r, String mxTxnId, boolean p1) {
        insertBreak(type + ":" + r.e2e() + ":" + r.ngbRef() + ":" + r.type(), type, mxTxnId, r.e2e(), r.fileId(),
                r.recNo(), r.minor(), "OPEN", p1);
    }

    private void insertBreak(String key, String type, String mxTxnId, String e2e, Long fileId, Integer recNo,
                             Long minor, String status, boolean p1) {
        // Re-detection is a no-op; a new break gets its opening event in the same statement (append-only register).
        jdbc.sql("""
                WITH b AS (
                  INSERT INTO mx_recon_break (break_key, break_type, mx_txn_id, e2e_id, file_id, rec_no, amount_minor,
                                              owner, due_at, status)
                  VALUES (:k, :t, :id, :e, :f, :n, :a, :o, now() + CAST(:due AS interval), :st)
                  ON CONFLICT (break_key) DO NOTHING RETURNING break_id, status)
                INSERT INTO mx_break_event (break_id, from_status, to_status, actor)
                SELECT break_id, NULL, status, 'reconciliation' FROM b""")
                .param("k", key).param("t", type).param("id", mxTxnId).param("e", e2e).param("f", fileId)
                .param("n", recNo).param("a", minor).param("o", p1 ? "reconciliation-p1" : "reconciliation")
                .param("due", p1 ? "1 hour" : "1 day").param("st", status).update();
        if ("OPEN".equals(status)) {
            // TIMING -> OPEN: the tolerance passed without a record (FIG-CH40-02).
            jdbc.sql("""
                    WITH b AS (UPDATE mx_recon_break SET status = 'OPEN', due_at = now() + interval '1 day'
                                WHERE break_key = :k AND status = 'TIMING' RETURNING break_id)
                    INSERT INTO mx_break_event (break_id, from_status, to_status, actor, note)
                    SELECT break_id, 'TIMING', 'OPEN', 'reconciliation', '{"reason":"tolerance passed"}'::jsonb FROM b""")
                    .param("k", key).update();
        }
    }

    /** TIMING -> CLOSED (AUTO_MATCHED): a later file's record matched the row; the record is the evidence. */
    private void closeTimingBreaks(String mxTxnId, Rec r) {
        jdbc.sql("""
                WITH b AS (
                  UPDATE mx_recon_break
                     SET status = 'CLOSED', resolution = 'AUTO_MATCHED', closed_at = now(),
                         evidence = coalesce(evidence, '{}'::jsonb)
                                    || jsonb_build_object('matched_record', jsonb_build_object('file_id', :f, 'rec_no', :n))
                   WHERE mx_txn_id = :id AND break_type = 'MISSING_IN_FILE' AND status = 'TIMING'
                  RETURNING break_id)
                INSERT INTO mx_break_event (break_id, from_status, to_status, actor, note)
                SELECT break_id, 'TIMING', 'CLOSED', 'reconciliation',
                       jsonb_build_object('matched_record', jsonb_build_object('file_id', :f, 'rec_no', :n)) FROM b""")
                .param("id", mxTxnId).param("f", r.fileId()).param("n", r.recNo()).update();
    }

    /** OPEN, INVESTIGATING or BANK_QUERY past its due time -> ESCALATED (FIG-CH40-02); the lead reassigns. */
    public int escalateOverdue() {
        return jdbc.sql("""
                WITH b AS (
                  UPDATE mx_recon_break SET status = 'ESCALATED', escalated_at = now()
                   WHERE status IN ('OPEN', 'INVESTIGATING', 'BANK_QUERY') AND due_at < now()
                  RETURNING break_id, (SELECT x.status FROM mx_recon_break x WHERE x.break_id = mx_recon_break.break_id) AS was)
                INSERT INTO mx_break_event (break_id, from_status, to_status, actor, note)
                SELECT break_id, was, 'ESCALATED', 'reconciliation', '{"reason":"due time passed"}'::jsonb FROM b""")
                .update();
    }

    private static Map<String, Object> evidence(Rec r, String outcome) {
        Map<String, Object> ev = new LinkedHashMap<>();
        ev.put("evidence_type", outcome.equals("MATCH") ? "SETTLEMENT_MATCH" : outcome.startsWith("BREAK") ? "SETTLEMENT_BREAK" : "SETTLEMENT_NOTE");
        ev.put("outcome", outcome);
        ev.put("file_id", r.fileId());
        ev.put("rec_no", r.recNo());
        ev.put("rec_type", r.type());
        ev.put("ngb_ref", r.ngbRef());
        ev.put("amount_minor", r.minor());
        ev.put("currency", r.currency());
        return ev;
    }

    // ---------------------------------------------------------------- reads (tests, oracle, operations)

    public String breaksJson() {
        return jdbc.sql("""
                SELECT coalesce(json_agg(json_build_object('break_type', break_type, 'mx_txn_id', mx_txn_id, 'e2e_id', e2e_id,
                         'status', status, 'owner', owner, 'file_id', file_id, 'rec_no', rec_no) ORDER BY break_id), '[]'::json)::text
                  FROM mx_recon_break""").query(String.class).single();
    }

    public String filesJson() {
        return jdbc.sql("""
                SELECT coalesce(json_agg(json_build_object('file_id', f.file_id, 'name', f.name, 'status', f.status,
                         'reason', f.reason, 'ngb_file_id', f.ngb_file_id, 'file_seq', f.file_seq,
                         'business_date', f.business_date,
                         'outcomes', (SELECT json_object_agg(coalesce(o, 'NULL'), c) FROM (SELECT outcome o, count(*) c
                                        FROM mx_settlement_record r WHERE r.file_id = f.file_id GROUP BY outcome) x))
                         ORDER BY f.file_id), '[]'::json)::text
                  FROM mx_settlement_file f""").query(String.class).single();
    }
}
