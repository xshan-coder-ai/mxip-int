package io.meridian.mxtl.repo;

import java.time.Duration;
import java.util.List;
import java.util.Optional;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Repository;

/** SQL for quote Q and the fee saga (CH-45: D-026, D-CH45-1). Locking stays explicit and reviewable. */
@Repository
public class SagaRepository {

    private final JdbcClient jdbc;

    public SagaRepository(JdbcClient jdbc) {
        this.jdbc = jdbc;
    }

    private static String ms(Duration d) {
        return d.toMillis() + " milliseconds";
    }

    // ---------------------------------------------------------------- quotes

    public record QuoteView(String quoteId, String sagaId, String sagaState, String permitId, String clientId,
                            String cprQuoteRef, long amountMinor, String amountText, String currency,
                            String expiresAt, boolean expired) {}

    private static final String QUOTE_COLS = """
            q.quote_id, s.saga_id, s.state, q.permit_id, q.client_id, q.cpr_quote_ref, q.amount_minor, q.amount_text,
            q.currency, to_char(q.expires_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'), q.expires_at <= now()""";

    private static QuoteView quote(java.sql.ResultSet rs) throws java.sql.SQLException {
        return new QuoteView(rs.getString(1), rs.getString(2), rs.getString(3), rs.getString(4), rs.getString(5),
                rs.getString(6), rs.getLong(7), rs.getString(8), rs.getString(9), rs.getString(10), rs.getBoolean(11));
    }

    public Optional<QuoteView> findQuoteByRef(String clientId, String cprQuoteRef) {
        return jdbc.sql("SELECT " + QUOTE_COLS + " FROM mx_quote q JOIN mx_saga s ON s.quote_id = q.quote_id"
                        + " WHERE q.client_id = :c AND q.cpr_quote_ref = :r")
                .param("c", clientId).param("r", cprQuoteRef).query((rs, i) -> quote(rs)).optional();
    }

    /** The live saga for a permit (S9), whatever its client. */
    public Optional<QuoteView> findLiveForPermit(String permitId) {
        return jdbc.sql("SELECT " + QUOTE_COLS + " FROM mx_quote q JOIN mx_saga s ON s.quote_id = q.quote_id"
                        + " WHERE s.permit_id = :p AND s.state NOT IN ('ABANDONED','CLOSED','REFUNDED','REGISTERED')")
                .param("p", permitId).query((rs, i) -> quote(rs)).optional();
    }

    /** Locks the saga of a quote for accept (TBL-CH45-03): a concurrent accept waits, then sees PAYMENT_PENDING. */
    public Optional<QuoteView> lockQuoteForAccept(String quoteId) {
        return jdbc.sql("SELECT " + QUOTE_COLS + " FROM mx_quote q JOIN mx_saga s ON s.quote_id = q.quote_id"
                        + " WHERE q.quote_id = :q FOR UPDATE OF s")
                .param("q", quoteId).query((rs, i) -> quote(rs)).optional();
    }

    /** S9 first closes an expired FEE_QUOTED saga for the permit. */
    public int closeExpiredQuotedForPermit(String permitId) {
        return jdbc.sql("""
                WITH closed AS (
                  UPDATE mx_saga s SET state = 'CLOSED', saga_version = saga_version + 1, due_at = NULL,
                         state_entered_at = now()
                    FROM mx_quote q
                   WHERE q.quote_id = s.quote_id AND s.permit_id = :p AND s.state = 'FEE_QUOTED' AND q.expires_at <= now()
                  RETURNING s.saga_id)
                INSERT INTO mx_saga_journal (saga_id, entry_type, from_state, to_state, actor)
                SELECT saga_id, 'QUOTE_EXPIRED', 'FEE_QUOTED', 'CLOSED', 'mxtl' FROM closed""")
                .param("p", permitId).update();
    }

    public void insertQuote(String quoteId, String clientId, String permitId, String cprQuoteRef, long amountMinor,
                            String amountText, String currency, java.time.OffsetDateTime expiresAt, byte[] sha256) {
        jdbc.sql("""
                INSERT INTO mx_quote (quote_id, client_id, permit_id, cpr_quote_ref, amount_minor, amount_text, currency,
                                      expires_at, response_sha256)
                VALUES (:id, :c, :p, :r, :m, :t, :cur, :exp, :h)""")
                .param("id", quoteId).param("c", clientId).param("p", permitId).param("r", cprQuoteRef)
                .param("m", amountMinor).param("t", amountText).param("cur", currency).param("exp", expiresAt)
                .param("h", sha256).update();
    }

    public void insertSaga(String sagaId, String quoteId, String permitId, String clientId,
                           java.time.OffsetDateTime dueAt) {
        jdbc.sql("""
                INSERT INTO mx_saga (saga_id, quote_id, permit_id, client_id, state, due_at)
                VALUES (:s, :q, :p, :c, 'FEE_QUOTED', :due)""")
                .param("s", sagaId).param("q", quoteId).param("p", permitId).param("c", clientId).param("due", dueAt)
                .update();
    }

    /** Decimal places this partner may send for the currency (D-CH35-1 profile, else the default; -1 if unknown). */
    public int maxAcceptDecimals(String clientId, String currency) {
        return jdbc.sql("""
                SELECT coalesce(p.max_accept_decimals, c.max_accept_decimals) FROM mx_currency c
                  LEFT JOIN mx_partner_currency_profile p ON p.currency = c.code AND p.client_id = :cl
                 WHERE c.code = :c""").param("c", currency).param("cl", clientId)
                .query(Integer.class).optional().orElse(-1);
    }

    public int currencyExponent(String currency) {
        return jdbc.sql("SELECT iso_minor_units FROM mx_currency WHERE code = :c").param("c", currency)
                .query(Integer.class).optional().orElse(-1);
    }

    // ---------------------------------------------------------------- saga rows

    public record SagaRow(String sagaId, String quoteId, String permitId, String clientId, String mxTxnId,
                          String refundTxnId, String state, long sagaVersion, String cprQuoteRef, long amountMinor,
                          String amountText, String currency, boolean quoteExpired, boolean reviewDue) {}

    private static final String SAGA_COLS = """
            s.saga_id, s.quote_id, s.permit_id, s.client_id, s.mx_txn_id, s.refund_txn_id, s.state, s.saga_version,
            q.cpr_quote_ref, q.amount_minor, q.amount_text, q.currency, q.expires_at <= now(),
            coalesce(s.paid_at + s.clock_paused_total <= now() - CAST(:review AS interval), false)""";

    private static SagaRow saga(java.sql.ResultSet rs) throws java.sql.SQLException {
        return new SagaRow(rs.getString(1), rs.getString(2), rs.getString(3), rs.getString(4), rs.getString(5),
                rs.getString(6), rs.getString(7), rs.getLong(8), rs.getString(9), rs.getLong(10), rs.getString(11),
                rs.getString(12), rs.getBoolean(13), rs.getBoolean(14));
    }

    private Optional<SagaRow> lockSagaWhere(String where, String name, String value, Duration review) {
        return jdbc.sql("SELECT " + SAGA_COLS + " FROM mx_saga s JOIN mx_quote q ON q.quote_id = s.quote_id WHERE "
                        + where + " FOR UPDATE OF s")
                .param(name, value).param("review", ms(review)).query((rs, i) -> saga(rs)).optional();
    }

    public Optional<SagaRow> lockSaga(String sagaId, Duration review) {
        return lockSagaWhere("s.saga_id = :v", "v", sagaId, review);
    }

    public Optional<SagaRow> lockByPayment(String mxTxnId, Duration review) {
        return lockSagaWhere("s.mx_txn_id = :v", "v", mxTxnId, review);
    }

    public Optional<SagaRow> lockByRefund(String mxTxnId, Duration review) {
        return lockSagaWhere("s.refund_txn_id = :v", "v", mxTxnId, review);
    }

    /** Compare-and-set on saga_version (D-CH45-1). paid/refund/registration columns only when given. */
    public boolean setState(String sagaId, long version, String to, boolean markPaid, java.time.OffsetDateTime dueAt,
                            String registrationRef) {
        return jdbc.sql("""
                UPDATE mx_saga SET state = :to, saga_version = saga_version + 1, state_entered_at = now(), due_at = :due,
                       paid_at = CASE WHEN :paid THEN now() ELSE paid_at END,
                       registration_ref = coalesce(:reg, registration_ref)
                 WHERE saga_id = :id AND saga_version = :v""")
                .param("to", to).param("due", dueAt).param("paid", markPaid).param("reg", registrationRef)
                .param("id", sagaId).param("v", version).update() == 1;
    }

    public boolean attachPayment(String sagaId, long version, String mxTxnId, java.time.OffsetDateTime dueAt) {
        return jdbc.sql("""
                UPDATE mx_saga SET state = 'PAYMENT_PENDING', mx_txn_id = :t, saga_version = saga_version + 1,
                       state_entered_at = now(), due_at = :due
                 WHERE saga_id = :id AND saga_version = :v AND state = 'FEE_QUOTED'""")
                .param("t", mxTxnId).param("due", dueAt).param("id", sagaId).param("v", version).update() == 1;
    }

    public void setRefund(String sagaId, String refundTxnId) {
        jdbc.sql("UPDATE mx_saga SET refund_txn_id = :r, saga_version = saga_version + 1 WHERE saga_id = :id")
                .param("r", refundTxnId).param("id", sagaId).update();
    }

    public void clearDue(String sagaId) {
        jdbc.sql("UPDATE mx_saga SET due_at = NULL WHERE saga_id = :id").param("id", sagaId).update();
    }

    public void journal(String sagaId, String type, String from, String to, String stepId, String purpose,
                        String actor, String evidenceJson) {
        jdbc.sql("""
                INSERT INTO mx_saga_journal (saga_id, entry_type, from_state, to_state, step_id, purpose, actor, evidence)
                VALUES (:s, :t, :f, :to, :st, :p, :a, CAST(:e AS jsonb))""")
                .param("s", sagaId).param("t", type).param("f", from).param("to", to).param("st", stepId)
                .param("p", purpose).param("a", actor).param("e", evidenceJson == null ? "{}" : evidenceJson).update();
    }

    // ---------------------------------------------------------------- steps

    public void holdStep(String stepId, String reason) {
        jdbc.sql("UPDATE mx_saga_step SET status = 'HELD', held_reason = :r, deadline_at = NULL WHERE step_id = :id AND status = 'DUE'")
                .param("r", reason).param("id", stepId).update();
    }

    public void insertStep(String stepId, String sagaId, String kind, int attemptNo, Duration eventDeadline) {
        jdbc.sql("""
                INSERT INTO mx_saga_step (step_id, saga_id, kind, attempt_no, status, deadline_at)
                VALUES (:id, :s, :k, :n, 'DUE', now() + CAST(:d AS interval))""")
                .param("id", stepId).param("s", sagaId).param("k", kind).param("n", attemptNo)
                .param("d", ms(eventDeadline)).update();
    }

    public int nextAttemptNo(String sagaId, String kind) {
        return jdbc.sql("SELECT coalesce(max(attempt_no), 0) + 1 FROM mx_saga_step WHERE saga_id = :s AND kind = :k")
                .param("s", sagaId).param("k", kind).query(Integer.class).single();
    }

    public Optional<String> lastStepKind(String sagaId) {
        return jdbc.sql("SELECT kind FROM mx_saga_step WHERE saga_id = :s ORDER BY attempt_no DESC, kind DESC LIMIT 1")
                .param("s", sagaId).query(String.class).optional();
    }

    public record StepRow(String stepId, String sagaId, String kind, int attemptNo, String status, long stepVersion,
                          String outcome) {}

    private static StepRow step(java.sql.ResultSet rs) throws java.sql.SQLException {
        return new StepRow(rs.getString(1), rs.getString(2), rs.getString(3), rs.getInt(4), rs.getString(5),
                rs.getLong(6), rs.getString(7));
    }

    private static final String STEP_COLS = "step_id, saga_id, kind, attempt_no, status, step_version, outcome";

    public Optional<StepRow> lockStep(String stepId) {
        return jdbc.sql("SELECT " + STEP_COLS + " FROM mx_saga_step WHERE step_id = :id FOR UPDATE")
                .param("id", stepId).query((rs, i) -> step(rs)).optional();
    }

    /** Claim: compare-and-set on (DUE, step_version), bumping it (TBL-CH45-04 step 1). */
    public boolean claimStep(String stepId, long version, Duration eventDeadline) {
        return jdbc.sql("""
                UPDATE mx_saga_step SET step_version = step_version + 1, claimed_at = now(),
                       deadline_at = now() + CAST(:d AS interval)
                 WHERE step_id = :id AND status = 'DUE' AND step_version = :v""")
                .param("d", ms(eventDeadline)).param("id", stepId).param("v", version).update() == 1;
    }

    /** cpr_attempt_started: OPEN, fenced on step_version (CH-13 §4 rule 8). */
    public boolean openAttempt(String stepId, long version, Duration attemptDeadline) {
        return jdbc.sql("""
                UPDATE mx_saga_step SET status = 'OPEN', deadline_at = now() + CAST(:d AS interval)
                 WHERE step_id = :id AND status = 'DUE' AND step_version = :v AND claimed_at IS NOT NULL""")
                .param("d", ms(attemptDeadline)).param("id", stepId).param("v", version).update() == 1;
    }

    public boolean closeStep(String stepId, long version, String fromStatus, String toStatus, String outcome) {
        return jdbc.sql("""
                UPDATE mx_saga_step SET status = :to, outcome = :o, step_version = step_version + 1, deadline_at = NULL
                 WHERE step_id = :id AND status = :from AND step_version = :v""")
                .param("to", toStatus).param("o", outcome).param("id", stepId).param("from", fromStatus)
                .param("v", version).update() == 1;
    }

    public int holdLiveSteps(String sagaId, String reason) {
        return jdbc.sql("""
                UPDATE mx_saga_step SET status = 'HELD', held_reason = :r, step_version = step_version + 1, deadline_at = NULL
                 WHERE saga_id = :s AND status = 'DUE'""")
                .param("r", reason).param("s", sagaId).update();
    }

    /**
     * Four-eyes resolve (P-018): the operators' decision supersedes every live step not yet sent to CPR (DUE or HELD,
     * whatever held it), so it is closed DONE with the decision as outcome. Frees the one-live-step index for the step
     * a NOT_RECORDED resolution creates. OPEN attempts are refused before this (attempt-open).
     */
    public java.util.List<String> retireUnsentSteps(String sagaId, String outcome) {
        return jdbc.sql("""
                UPDATE mx_saga_step SET status = 'DONE', outcome = :o, step_version = step_version + 1, deadline_at = NULL
                 WHERE saga_id = :s AND status IN ('DUE','HELD') RETURNING step_id""")
                .param("o", outcome).param("s", sagaId).query(String.class).list();
    }

    public boolean hasOpenStep(String sagaId) {
        return jdbc.sql("SELECT EXISTS (SELECT 1 FROM mx_saga_step WHERE saga_id = :s AND status = 'OPEN')")
                .param("s", sagaId).query(Boolean.class).single();
    }

    // ---------------------------------------------------------------- timers (SKIP LOCKED, D-CH45-1)

    public List<String> dueSagas(String state, int limit) {
        return jdbc.sql("""
                SELECT saga_id FROM mx_saga WHERE state = :st AND due_at <= now() AND clock_paused_at IS NULL
                 ORDER BY due_at LIMIT :n FOR UPDATE SKIP LOCKED""")
                .param("st", state).param("n", limit).query(String.class).list();
    }

    public List<String> sagasForReview(Duration review, int limit) {
        return jdbc.sql("""
                SELECT saga_id FROM mx_saga s
                 WHERE state IN ('PAID','LATE_REG_REQUESTED','CPR_UNKNOWN')
                   AND paid_at + clock_paused_total <= now() - CAST(:r AS interval)   -- paused CPR windows excluded
                   AND clock_paused_at IS NULL
                   AND NOT EXISTS (SELECT 1 FROM mx_saga_step st WHERE st.saga_id = s.saga_id AND st.status = 'OPEN')
                 LIMIT :n FOR UPDATE SKIP LOCKED""")
                .param("r", ms(review)).param("n", limit).query(String.class).list();
    }

    public List<StepRow> stepsPastDeadline(String status, int limit) {
        return jdbc.sql("SELECT " + STEP_COLS + " FROM mx_saga_step WHERE status = :st AND deadline_at <= now()"
                        + " ORDER BY deadline_at LIMIT :n FOR UPDATE SKIP LOCKED")
                .param("st", status).param("n", limit).query((rs, i) -> step(rs)).list();
    }

    public void resetStepDeadline(String stepId, Duration eventDeadline) {
        jdbc.sql("UPDATE mx_saga_step SET deadline_at = now() + CAST(:d AS interval) WHERE step_id = :id")
                .param("d", ms(eventDeadline)).param("id", stepId).update();
    }

    // ---------------------------------------------------------------- reads for operators and tests

    public Optional<String> sagaJson(String sagaId) {
        return jdbc.sql("""
                SELECT json_build_object('saga_id', s.saga_id, 'state', s.state, 'permit_id', s.permit_id,
                         'quote_id', s.quote_id, 'mx_txn_id', s.mx_txn_id, 'refund_txn_id', s.refund_txn_id,
                         'registration_ref', s.registration_ref, 'saga_version', s.saga_version,
                         'steps', coalesce((SELECT json_agg(json_build_object('step_id', st.step_id, 'kind', st.kind,
                                   'attempt_no', st.attempt_no, 'status', st.status, 'outcome', st.outcome,
                                   'step_version', st.step_version) ORDER BY st.attempt_no, st.kind)
                                 FROM mx_saga_step st WHERE st.saga_id = s.saga_id), '[]'::json),
                         'cpr_calls', (SELECT count(*) FROM mx_saga_journal j WHERE j.saga_id = s.saga_id
                                        AND j.entry_type = 'CPR_ATTEMPT_STARTED'))::text
                  FROM mx_saga s WHERE s.saga_id = :id""")
                .param("id", sagaId).query(String.class).optional();
    }

    public Optional<String> sagaIdForPayment(String mxTxnId) {
        return jdbc.sql("SELECT saga_id FROM mx_saga WHERE mx_txn_id = :t OR quote_id = (SELECT quote_id FROM mx_transaction WHERE mx_txn_id = :t)")
                .param("t", mxTxnId).query(String.class).optional();
    }

    public String allSagasJson() {
        return jdbc.sql("""
                SELECT coalesce(json_agg(json_build_object('saga_id', s.saga_id, 'state', s.state, 'mx_txn_id', s.mx_txn_id,
                         'refund_txn_id', s.refund_txn_id, 'permit_id', s.permit_id,
                         'cpr_calls', (SELECT count(*) FROM mx_saga_journal j WHERE j.saga_id = s.saga_id
                                        AND j.entry_type = 'CPR_ATTEMPT_STARTED'),
                         'compensation_evidence', (SELECT j.evidence FROM mx_saga_journal j WHERE j.saga_id = s.saga_id
                                        AND j.to_state = 'COMPENSATING' ORDER BY j.id LIMIT 1)) ORDER BY s.saga_id), '[]'::json)::text
                  FROM mx_saga s""").query(String.class).single();
    }
}
