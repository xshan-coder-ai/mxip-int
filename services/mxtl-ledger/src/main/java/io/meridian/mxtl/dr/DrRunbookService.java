package io.meridian.mxtl.dr;

import io.meridian.mxtl.domain.TxnState;
import io.meridian.mxtl.repo.LedgerRepository;
import java.time.Duration;
import java.util.List;
import java.util.Optional;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.context.event.ApplicationReadyEvent;
import org.springframework.context.event.EventListener;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * The DR runbook in MXTL (CH-33 FIG-CH33-02 stages A-C, D-CH33-1/2/3; CH-36 TBL-CH36-09). Every step needs a verified
 * operator and approver (the controller) and is logged append-only in {@code mx_dr_runbook}:
 * <ol>
 *   <li>HOLD_ON_START: a site started as the DR site comes up with the site hold on (claims refused, D-021 extended),
 *       before any dispatch can happen;</li>
 *   <li>DECLARE: the disaster declaration and its recovery mode (FULL, or FAST when the dispatch gate was active all
 *       window);</li>
 *   <li>EPOCH ({@code DR_EPOCH}): adds E to the claim_version of every non-final row, raises the webhook sequence floor
 *       to E and moves the outbox identity past E, before any webhook-capable write, so no later claim, sequence or
 *       event id can collide with or regress below one DC1 issued in the lost window;</li>
 *   <li>FULL_MODE: every RECEIVED or SUBMITTING row gets a {@code DR_RUNBOOK} attempt (reason DR_LOST_WINDOW,
 *       SUBMITTING, version bump) and goes to UNKNOWN; NGB's inquiry decides, nothing is re-sent;</li>
 *   <li>RECREATE: a Present lost-window entry becomes a row under its mx_txn_id (listed, or NGB's e2e_id for a
 *       candidate) with the same DR attempt, so inquiry or the waiting settlement record resolves it;</li>
 *   <li>RESUME: the site hold ends (needs the epoch, and FULL_MODE in full mode); held rows, keys and references stay
 *       held until their entries end.</li>
 * </ol>
 */
@Service
public class DrRunbookService {

    private static final Logger log = LoggerFactory.getLogger(DrRunbookService.class);
    /** Placeholder E (CH-36 TBL-CH36-09: 10^6), well above any claim or webhook sequence a row reaches. */
    public static final int EPOCH = 1_000_000;

    private final JdbcClient jdbc;
    private final LedgerRepository ledger;
    private final boolean holdOnStart;

    public DrRunbookService(JdbcClient jdbc, LedgerRepository ledger,
                            @Value("${mxtl.dr.site-hold-on-start:false}") boolean holdOnStart) {
        this.jdbc = jdbc;
        this.ledger = ledger;
        this.holdOnStart = holdOnStart;
    }

    public record Result(int status, String problem, String detail, String json) {
        static Result ok(String json) { return new Result(200, null, null, json); }
        static Result fail(int status, String problem, String detail) { return new Result(status, problem, detail, null); }
    }

    record Site(String mode, String declarationId, String recoveryMode, int epoch, boolean fullModeApplied, boolean resumed) {}

    private Site site(boolean lock) {
        return jdbc.sql("SELECT mode, declaration_id, recovery_mode, epoch, full_mode_applied, resumed_at IS NOT NULL"
                        + " FROM mx_dr_site WHERE id = 1" + (lock ? " FOR UPDATE" : ""))
                .query((rs, i) -> new Site(rs.getString(1), rs.getString(2), rs.getString(3), rs.getInt(4), rs.getBoolean(5),
                        rs.getBoolean(6)))
                .single();
    }

    /** Stage A: the DR site starts with the hold on, before dispatch could claim anything. */
    @EventListener(ApplicationReadyEvent.class)
    @Transactional
    public void holdOnStart() {
        if (!holdOnStart) return;
        int n = jdbc.sql("""
                UPDATE mx_dr_site SET mode = 'DR_HOLD', held_at = now(), updated_at = now()
                 WHERE id = 1 AND mode = 'NORMAL' AND declaration_id IS NULL AND resumed_at IS NULL""").update();
        if (n == 1) {
            log("HOLD_ON_START", null, "startup", null, "{}");
            log.warn("DR site started: site hold on, claims refused until the runbook resumes dispatch");
        }
    }

    @Transactional
    public Result declare(String declarationId, String mode, String operator, String approver) {
        if (!List.of("FULL", "FAST").contains(mode)) return Result.fail(422, "validation", "mode FULL or FAST");
        Site s = site(true);
        if (s.declarationId() != null && !s.resumed()) return Result.fail(409, "dr-declared", s.declarationId());
        jdbc.sql("""
                UPDATE mx_dr_site SET held_at = CASE WHEN mode = 'DR_HOLD' AND held_at IS NOT NULL THEN held_at ELSE now() END,
                       mode = 'DR_HOLD', declaration_id = :d, recovery_mode = :m, declared_at = now(),
                       full_mode_applied = false, resumed_at = NULL, updated_at = now() WHERE id = 1""")
                .param("d", declarationId).param("m", mode).update();
        log("DECLARE", declarationId, operator, approver, "{\"mode\":\"" + mode + "\"}");
        return Result.ok(view());
    }

    @Transactional
    public Result epoch(String declarationId, String operator, String approver) {
        Site s = site(true);
        Optional<Result> wrong = declared(s, declarationId);
        if (wrong.isPresent()) return wrong.get();
        if (s.epoch() != 0) return Result.fail(409, "epoch-applied", "DR_EPOCH already applied");
        int rows = jdbc.sql("""
                WITH b AS (
                  UPDATE mx_transaction SET claim_version = claim_version + :e, updated_at = now()
                   WHERE state NOT IN ('REJECTED', 'FAILED', 'SETTLED', 'REVERSED')
                  RETURNING mx_txn_id, state, claim_version)
                INSERT INTO mx_journal (mx_txn_id, entry_type, from_state, to_state, claim_version, evidence)
                SELECT mx_txn_id, 'DR_EPOCH', state, state, claim_version,
                       jsonb_build_object('declaration_id', CAST(:d AS text), 'epoch', :e) FROM b""")
                .param("e", EPOCH).param("d", declarationId).update();
        Long outbox = jdbc.sql("SELECT setval(pg_get_serial_sequence('mx_outbox', 'id'), "
                        + "greatest(coalesce((SELECT max(id) FROM mx_outbox), 0), (SELECT last_value FROM mx_outbox_id_seq)) + :e)")
                .param("e", (long) EPOCH).query(Long.class).single();
        jdbc.sql("UPDATE mx_dr_site SET epoch = :e, webhook_floor = :e, updated_at = now() WHERE id = 1")
                .param("e", EPOCH).update();
        log("EPOCH", declarationId, operator, approver, "{\"epoch\":" + EPOCH + ",\"rows\":" + rows + ",\"outbox_id\":" + outbox + "}");
        return Result.ok(view());
    }

    @Transactional
    public Result fullMode(String declarationId, String operator, String approver) {
        Site s = site(true);
        Optional<Result> wrong = declared(s, declarationId);
        if (wrong.isPresent()) return wrong.get();
        if (!"FULL".equals(s.recoveryMode())) return Result.fail(409, "not-full-mode", "declared " + s.recoveryMode());
        if (s.epoch() == 0) return Result.fail(409, "epoch-required", "apply DR_EPOCH first");
        if (s.fullModeApplied()) return Result.fail(409, "full-mode-applied", null);
        List<String[]> rows = jdbc.sql("""
                SELECT mx_txn_id, state FROM mx_transaction
                 WHERE state IN ('RECEIVED', 'SUBMITTING')
                   -- only rows from before the site hold may be in DC1's lost window; later accepts are new
                   AND created_at < (SELECT held_at FROM mx_dr_site WHERE id = 1)
                 ORDER BY mx_txn_id FOR UPDATE""")
                .query((rs, i) -> new String[] {rs.getString(1), rs.getString(2)}).list();
        int moved = 0;
        for (String[] r : rows) {
            if (drAttempt(r[0], TxnState.valueOf(r[1]), declarationId)) moved++;
        }
        jdbc.sql("UPDATE mx_dr_site SET full_mode_applied = true, updated_at = now() WHERE id = 1").update();
        log("FULL_MODE", declarationId, operator, approver, "{\"rows\":" + moved + "}");
        return Result.ok(view());
    }

    /**
     * The DR_RUNBOOK attempt (TBL-CH36-09): RECEIVED -> SUBMITTING (version bump, reason DR_LOST_WINDOW), then the open
     * attempt -> UNKNOWN with an immediate inquiry. Allowed under the site hold; never sends anything.
     */
    private boolean drAttempt(String mxTxnId, TxnState state, String declarationId) {
        String evidence = "{\"reason\":\"DR_LOST_WINDOW\",\"declaration_id\":\"" + declarationId.replace("\"", "") + "\"}";
        Integer cv;
        if (state == TxnState.RECEIVED) {
            cv = jdbc.sql("""
                    UPDATE mx_transaction SET state = 'SUBMITTING', claim_version = claim_version + 1, updated_at = now()
                     WHERE mx_txn_id = :id AND state = 'RECEIVED' RETURNING claim_version""")
                    .param("id", mxTxnId).query(Integer.class).optional().orElse(null);
            if (cv == null) return false;
            ledger.journal(mxTxnId, "DR_RUNBOOK_ATTEMPT", TxnState.RECEIVED, TxnState.SUBMITTING, cv, evidence, null);
        } else {
            cv = jdbc.sql("SELECT claim_version FROM mx_transaction WHERE mx_txn_id = :id AND state = 'SUBMITTING'")
                    .param("id", mxTxnId).query(Integer.class).optional().orElse(null);
            if (cv == null) return false;
        }
        if (!ledger.transition(mxTxnId, cv, TxnState.SUBMITTING, TxnState.UNKNOWN, null, Duration.ZERO)) return false;
        ledger.journal(mxTxnId, "DR_ATTEMPT_UNKNOWN", TxnState.SUBMITTING, TxnState.UNKNOWN, cv,
                "{\"evidence_type\":\"DR_LOST_WINDOW\",\"declaration_id\":\"" + declarationId.replace("\"", "") + "\"}", null);
        return true;
    }

    /** TBL-CH40-07 row 1/2: a Present entry becomes a row under its mx_txn_id, then the DR attempt. */
    @Transactional
    public Result recreate(long entryId, String operator, String approver) {
        Site s = site(false);
        if (s.declarationId() == null || s.epoch() == 0) return Result.fail(409, "epoch-required", "declare and apply DR_EPOCH first");
        Optional<String[]> e = jdbc.sql("""
                SELECT coalesce(listed_mx_txn_id, resolved_mx_txn_id), client_id, op_payment_ref, amount_minor, currency,
                       creditor_account, status
                  FROM mx_lost_window WHERE entry_id = :id FOR UPDATE""").param("id", entryId)
                .query((rs, i) -> new String[] {rs.getString(1), rs.getString(2), rs.getString(3), rs.getString(4),
                        rs.getString(5), rs.getString(6), rs.getString(7)})
                .optional();
        if (e.isEmpty()) return Result.fail(404, "not-found", null);
        String[] x = e.get();
        if (!"PRESENT".equals(x[6]) || x[0] == null) return Result.fail(409, "entry-state", "only a Present entry is recreated");
        String id = x[0].trim();
        boolean exists = jdbc.sql("SELECT EXISTS (SELECT 1 FROM mx_transaction WHERE mx_txn_id = :id OR (client_id = :c AND op_payment_ref = :r))")
                .param("id", id).param("c", x[1]).param("r", x[2]).query(Boolean.class).single();
        if (exists) return Result.fail(409, "row-exists", id);
        String amount = new java.math.BigDecimal(x[3]).movePointLeft(ledger.currencyExponent(x[4])).stripTrailingZeros().toPlainString();
        jdbc.sql("""
                INSERT INTO mx_transaction (mx_txn_id, e2e_id, client_id, op_payment_ref, amount, amount_text, currency,
                                            creditor_ngb_account, purpose, state, claim_version)
                VALUES (:id, 'MXE' || :id, :c, :r, CAST(:a AS numeric), :a, :cur, :cr, 'TRANSFER', 'RECEIVED', :e)""")
                .param("id", id).param("c", x[1]).param("r", x[2]).param("a", amount).param("cur", x[4])
                .param("cr", x[5]).param("e", s.epoch()).update();
        ledger.journal(id, "DR_RECREATED", null, TxnState.RECEIVED, s.epoch(),
                "{\"entry_id\":" + entryId + ",\"declaration_id\":\"" + s.declarationId().replace("\"", "") + "\",\"operator\":\""
                        + operator.replace("\"", "") + "\",\"approver\":\"" + approver.replace("\"", "") + "\"}", null);
        ledger.setPostedHint(id);                      // NGB's record exists (CH-39 §6.3): never re-sent
        drAttempt(id, TxnState.RECEIVED, s.declarationId());
        log("RECREATE", s.declarationId(), operator, approver, "{\"entry_id\":" + entryId + ",\"mx_txn_id\":\"" + id + "\"}");
        return Result.ok("{\"entry_id\":" + entryId + ",\"mx_txn_id\":\"" + id + "\",\"state\":\"UNKNOWN\"}");
    }

    @Transactional
    public Result resume(String declarationId, String operator, String approver) {
        Site s = site(true);
        Optional<Result> wrong = declared(s, declarationId);
        if (wrong.isPresent()) return wrong.get();
        if (s.epoch() == 0) return Result.fail(409, "epoch-required", "apply DR_EPOCH first");
        if ("FULL".equals(s.recoveryMode()) && !s.fullModeApplied()) return Result.fail(409, "full-mode-required", null);
        jdbc.sql("UPDATE mx_dr_site SET mode = 'NORMAL', resumed_at = now(), updated_at = now() WHERE id = 1").update();
        // Stage C: activate dispatch and re-drive RECEIVED rows accepted under the hold (the claim CAS fences any
        // duplicate, D-021); held rows stay held.
        List<String> received = jdbc.sql("""
                SELECT t.mx_txn_id FROM mx_transaction t
                 WHERE t.state = 'RECEIVED'
                   AND NOT EXISTS (SELECT 1 FROM mx_dr_hold h WHERE h.kind = 'ROW' AND h.hold_value = t.mx_txn_id
                                     AND h.status = 'HELD')""").query(String.class).list();
        for (String id : received) {
            ledger.outbox(id, "payment.received", "{\"mx_txn_id\":\"" + id + "\",\"correlation_id\":\"dr-resume\"}");
        }
        log("RESUME", declarationId, operator, approver, "{\"redriven\":" + received.size() + "}");
        return Result.ok(view());
    }

    private Optional<Result> declared(Site s, String declarationId) {
        if (s.declarationId() == null || s.resumed()) return Optional.of(Result.fail(409, "not-declared", "no open DR declaration"));
        if (!s.declarationId().equals(declarationId)) return Optional.of(Result.fail(409, "other-declaration", s.declarationId()));
        return Optional.empty();
    }

    public String view() {
        return jdbc.sql("""
                SELECT json_build_object('mode', mode, 'declaration_id', declaration_id, 'recovery_mode', recovery_mode,
                         'epoch', epoch, 'webhook_floor', webhook_floor, 'full_mode_applied', full_mode_applied,
                         'declared_at', declared_at, 'resumed_at', resumed_at)::text FROM mx_dr_site WHERE id = 1""")
                .query(String.class).single();
    }

    private void log(String step, String declarationId, String operator, String approver, String detail) {
        jdbc.sql("""
                INSERT INTO mx_dr_runbook (declaration_id, step, operator, approver, detail)
                VALUES (:d, :s, :o, :a, CAST(:x AS jsonb))""")
                .param("d", declarationId).param("s", step).param("o", operator).param("a", approver).param("x", detail).update();
    }
}
