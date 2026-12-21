package io.meridian.mxtl.it;

import static org.junit.jupiter.api.Assertions.assertEquals;

import io.meridian.mxtl.domain.AcceptOutcome;
import io.meridian.mxtl.domain.DispatchOutcome;
import io.meridian.mxtl.domain.PaymentRequest;
import io.meridian.mxtl.recon.ReconService;
import io.meridian.mxtl.recon.SettlementIngest;
import io.meridian.mxtl.repo.LedgerRepository;
import io.meridian.mxtl.reversal.ReversalService;
import io.meridian.mxtl.saga.SagaTimers;
import io.meridian.mxtl.service.AcceptService;
import io.meridian.mxtl.service.DispatchService;
import io.meridian.mxtl.service.SagaService;
import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.LocalDate;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.HexFormat;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.testcontainers.service.connection.ServiceConnection;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.postgresql.PostgreSQLContainer;
import org.testcontainers.rabbitmq.RabbitMQContainer;

/**
 * CH-40 reversals on a real PostgreSQL (T40-12, T40-17, T40-22, T40-23; D-CH40-3), profile
 * {@code reversal_mechanism: file}. Files get consecutive sequence numbers in creation order, whatever the test order.
 */
@Testcontainers
@SpringBootTest(properties = {
        "spring.flyway.enabled=true",
        "mxtl.outbox.poll-interval=1h",
        "mxtl.saga.timer-interval=1h",
        "mxtl.recon.interval=1h",
        "mxtl.recon.reversal-mechanism=file",
        "mxtl.saga.listed-refusal-codes=PERMIT_WITHDRAWN",
        "mxtl.saga.refund-creditor-account=NGB0099990001"})
class ReversalIT {

    @Container @ServiceConnection
    static PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:18-alpine");

    @Container @ServiceConnection
    static RabbitMQContainer rabbit = new RabbitMQContainer("rabbitmq:4-management-alpine");

    @Autowired AcceptService accept;
    @Autowired DispatchService dispatch;
    @Autowired LedgerRepository repo;
    @Autowired SettlementIngest ingest;
    @Autowired ReconService recon;
    @Autowired ReversalService reversals;
    @Autowired SagaService sagas;
    @Autowired SagaTimers timers;
    @Autowired JdbcClient jdbc;

    private static final String CLIENT = "orbit-pay";
    private static final AtomicInteger SEQ = new AtomicInteger();

    // ---------------------------------------------------------------- helpers

    private String settledTransfer(String amount, String ngbRef) throws Exception {
        AcceptOutcome a = accept.accept(CLIENT, UUID.randomUUID(),
                new PaymentRequest("TR-" + UUID.randomUUID(), amount, "IQD", "NGB0012345678", "TRANSFER"), null);
        complete(a.mxTxnId(), ngbRef);
        file(post(e2e(a.mxTxnId()), ngbRef, amount + ".000"));
        assertEquals("SETTLED", state(a.mxTxnId()));
        return a.mxTxnId();
    }

    private void complete(String mxTxnId, String ngbRef) {
        LedgerRepository.Claim c = dispatch.claim(mxTxnId, null).claim().orElseThrow();
        assertEquals(DispatchService.Result.APPLIED,
                dispatch.recordOutcome(mxTxnId, c.claimVersion(), DispatchOutcome.COMPLETED, ngbRef, Map.of(), null));
    }

    private String state(String id) {
        return jdbc.sql("SELECT state FROM mx_transaction WHERE mx_txn_id = :id").param("id", id).query(String.class).single();
    }

    private String partner(String id) {
        return repo.find(id).orElseThrow().partnerStatus();
    }

    private String outcomeOf(String e2e, String ngbRef) {
        return jdbc.sql("SELECT outcome FROM mx_settlement_record WHERE e2e_id = :e AND ngb_ref = :r ORDER BY file_id DESC LIMIT 1")
                .param("e", e2e).param("r", ngbRef).query(String.class).single();
    }

    private int breaks(String mxTxnId, String type) {
        return jdbc.sql("SELECT count(*) FROM mx_recon_break WHERE mx_txn_id = :id AND break_type = :t")
                .param("id", mxTxnId).param("t", type).query(Integer.class).single();
    }

    private static String e2e(String mxTxnId) {
        return "MXE" + mxTxnId;
    }

    private static String post(String e2e, String ref, String amount) {
        return "POST|" + e2e + "|" + ref + "||" + amount;
    }

    private static String rev(String e2e, String ref, String origRef, String amount) {
        return "REV|" + e2e + "|" + ref + "|" + origRef + "|" + amount;
    }

    /** Builds a TBL-CH40-03 file from "TYPE|e2e|ngb_ref|orig_ref|amount" items, ingests it and runs reconciliation. */
    private void file(String... items) throws Exception {
        int seq = SEQ.incrementAndGet();
        String bd = LocalDate.now(ZoneOffset.UTC).toString();
        StringBuilder sb = new StringBuilder();
        sb.append("H|NGB|MX|NGB-STL-REV-").append(seq).append('|').append(bd).append('|').append(seq).append('|')
                .append(OffsetDateTime.now(ZoneOffset.UTC).plusMinutes(1)).append("|1.0|\n");
        long posts = 0, postSum = 0, revs = 0, revSum = 0;
        int n = 0;
        for (String it : items) {
            String[] f = it.split("\\|", -1);
            long minor = new BigDecimal(f[4]).movePointRight(3).longValueExact();
            if ("POST".equals(f[0])) { posts++; postSum += minor; } else { revs++; revSum += minor; }
            sb.append("D|").append(++n).append('|').append(f[0]).append('|').append(f[1]).append('|').append(f[2])
                    .append('|').append(f[3]).append('|').append(f[4]).append("|IQD|OPSETTLE01|NGB0012345678|")
                    .append(bd).append('|').append(bd).append('\n');
        }
        sb.append("T|").append(items.length).append('|').append(posts).append('|')
                .append(BigDecimal.valueOf(postSum, 3).toPlainString()).append('|').append(revs).append('|')
                .append(BigDecimal.valueOf(revSum, 3).toPlainString()).append('\n');
        byte[] raw = sb.toString().getBytes(StandardCharsets.UTF_8);
        String sha = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(raw));
        SettlementIngest.Result r = ingest.ingest(raw, "rev-" + seq + ".csv", "m" + seq, sha);
        assertEquals(201, r.status(), r.reason());
        recon.run();
    }

    // ---------------------------------------------------------------- tests

    @Test
    void requestedReversalIsConfirmedByNgbsRevAndASecondRevIsADuplicate() throws Exception {
        String id = settledTransfer("2100", "NGB-RV-1");
        assertEquals(422, reversals.request(id, "ops.a", "ops.a", "duplicate posting").status());   // four-eyes
        ReversalService.Result r = reversals.request(id, "ops.a", "ops.b", "posted twice by error");
        assertEquals(200, r.status(), r.detail());
        assertEquals("REVERSAL_PENDING", state(id));
        assertEquals("REVERSING", partner(id));                                        // CH-06 §7C
        file(rev(e2e(id), "NGB-RV-1R", "NGB-RV-1", "2100.000"));                      // T40-12: REV on REVERSAL_PENDING
        assertEquals("REVERSED", state(id));
        assertEquals("REVERSE", outcomeOf(e2e(id), "NGB-RV-1R"));
        assertEquals("REVERSED", partner(id));
        file(rev(e2e(id), "NGB-RV-1R", "NGB-RV-1", "2100.000"),                       // same REV re-sent
             rev(e2e(id), "NGB-RV-1S", "NGB-RV-1", "2100.000"));                      // T40-22: second REV
        assertEquals("REPEAT", outcomeOf(e2e(id), "NGB-RV-1R"));
        assertEquals("BREAK_DUPLICATE_REVERSAL", outcomeOf(e2e(id), "NGB-RV-1S"));
        assertEquals("REVERSED", state(id), "a break on REVERSED is a note, never a state change");
        assertEquals(1, breaks(id, "DUPLICATE_REVERSAL"));
    }

    @Test
    void reversalOfAnotherAmountIsAMismatchNoteWhilePending() throws Exception {
        String id = settledTransfer("2200", "NGB-RV-2");
        assertEquals(200, reversals.request(id, "ops.a", "ops.b", "wrong amount").status());
        file(rev(e2e(id), "NGB-RV-2R", "NGB-RV-2", "2000.000"));
        assertEquals("BREAK_FIELD_MISMATCH", outcomeOf(e2e(id), "NGB-RV-2R"));
        assertEquals("REVERSAL_PENDING", state(id));
        assertEquals(1, breaks(id, "FIELD_MISMATCH"));
    }

    @Test
    void unrequestedReversalOnSettledIsAnExceptionAndKeepsTheCustomerStatus() throws Exception {
        String id = settledTransfer("2300", "NGB-RV-3");
        file(rev(e2e(id), "NGB-RV-3R", "NGB-RV-3", "2300.000"));                      // T40-12: unrequested
        assertEquals("RECON_EXCEPTION", state(id));
        assertEquals("COMPLETED", partner(id));
        assertEquals(1, breaks(id, "UNEXPECTED_REVERSAL"));
    }

    @Test
    void reversalOfAnotherPostingIsEvidenceOnly() throws Exception {
        String id = settledTransfer("2400", "NGB-RV-4");
        file(rev(e2e(id), "NGB-RV-4R", "NGB-RV-OTHER", "2400.000"));                  // T40-12: extra posting's REV
        assertEquals("BREAK_EVIDENCE", outcomeOf(e2e(id), "NGB-RV-4R"));
        assertEquals("SETTLED", state(id));
    }

    @Test
    void ngbsRefusalReturnsTheRowToItsStateBeforeTheRequest() throws Exception {
        String id = settledTransfer("2500", "NGB-RV-5");
        assertEquals(200, reversals.request(id, "ops.a", "ops.b", "duplicate").status());
        assertEquals(422, reversals.refuse(id, "ops.a", "ops.b", " ").status());          // NGB's word required
        ReversalService.Result r = reversals.refuse(id, "ops.a", "ops.b", "NGB letter 2026-12-15: posting is valid");
        assertEquals(200, r.status(), r.detail());
        assertEquals("SETTLED", state(id));
        assertEquals("COMPLETED", partner(id));
        assertEquals(409, reversals.refuse(id, "ops.a", "ops.b", "again").status());
    }

    @Test
    void onlyCompletedOrSettledRowsMayBeReversed() {
        AcceptOutcome a = accept.accept(CLIENT, UUID.randomUUID(),
                new PaymentRequest("TR-" + UUID.randomUUID(), "2600", "IQD", "NGB0012345678", "TRANSFER"), null);
        assertEquals(409, reversals.request(a.mxTxnId(), "ops.a", "ops.b", "x").status());      // RECEIVED
        assertEquals(404, reversals.request("01" + "Z".repeat(24), "ops.a", "ops.b", "x").status());
    }

    @Test
    void refundAndReversalNeverBoth() throws Exception {
        // A fee payment refused by CPR is compensated by a refund (D-CH45-2) ...
        SagaService.QuoteResult q = sagas.recordQuote(CLIENT, "P-RAR-1", "CPRQ-RAR-1", "2700", "IQD",
                OffsetDateTime.now(ZoneOffset.UTC).plusMinutes(30), "<QuoteFeeResponse/>");
        assertEquals(201, q.status(), q.detail());
        AcceptOutcome pay = accept.accept(CLIENT, UUID.randomUUID(), new PaymentRequest("FEE-" + UUID.randomUUID(),
                "2700", "IQD", "NGB0012345678", "PERMIT_FEE", q.quote().quoteId()), null);
        assertEquals(202, pay.status());
        complete(pay.mxTxnId(), "NGB-RV-7");
        String sagaId = jdbc.sql("SELECT saga_id FROM mx_saga WHERE quote_id = :q").param("q", q.quote().quoteId())
                .query(String.class).single();
        String stepId = jdbc.sql("SELECT step_id FROM mx_saga_step WHERE saga_id = :s").param("s", sagaId)
                .query(String.class).single();
        long v0 = jdbc.sql("SELECT step_version FROM mx_saga_step WHERE step_id = :s").param("s", stepId)
                .query(Long.class).single();
        SagaService.StepClaim c = sagas.claimStep(stepId, v0);
        long v = ((Number) c.body().get("step_version")).longValue();
        assertEquals(200, sagas.openAttempt(stepId, v));
        sagas.recordOutcome(stepId, v, "CPR_REFUSED", "PERMIT_WITHDRAWN", null, null);
        SagaService.OpResult refund = sagas.releaseRefund(sagaId, "fin.a", "fin.b");
        assertEquals(201, refund.status(), refund.detail());
        // ... so a reversal of the original is refused (T40-23) ...
        ReversalService.Result r = reversals.request(pay.mxTxnId(), "ops.a", "ops.b", "duplicate");
        assertEquals(409, r.status());
        assertEquals("refund-linked", r.problem());
        // ... and NGB's own reversal of it opens a P1 REFUND_AND_REVERSAL break (COR-065 (1)).
        file(rev(e2e(pay.mxTxnId()), "NGB-RV-7R", "NGB-RV-7", "2700.000"));
        assertEquals("BREAK_REFUND_AND_REVERSAL", outcomeOf(e2e(pay.mxTxnId()), "NGB-RV-7R"));
        assertEquals("RECON_EXCEPTION", state(pay.mxTxnId()));
        assertEquals(1, breaks(pay.mxTxnId(), "REFUND_AND_REVERSAL"));
        assertEquals("reconciliation-p1", jdbc.sql(
                "SELECT owner FROM mx_recon_break WHERE mx_txn_id = :id AND break_type = 'REFUND_AND_REVERSAL'")
                .param("id", pay.mxTxnId()).query(String.class).single());                      // P1
    }

    /**
     * P-018: a reversal request on a fee payment moves a PAID saga to MANUAL_REVIEW with its step held
     * (PAYMENT_CORRECTION); NGB's refusal returns the payment but leaves the saga there, steps still held, through the
     * timers too; only the four-eyes resolve on CPR's written answer (NOT_RECORDED) takes it out: the held step is retired
     * (DONE, RESOLVED_NOT_RECORDED) and the saga is PAID with a new step.
     */
    @Test
    void refusedReversalLeavesTheFeeSagaInManualReviewUntilResolved() throws Exception {
        SagaService.QuoteResult q = sagas.recordQuote(CLIENT, "P-RVS-1", "CPRQ-RVS-1", "3100", "IQD",
                OffsetDateTime.now(ZoneOffset.UTC).plusMinutes(30), "<QuoteFeeResponse/>");
        assertEquals(201, q.status(), q.detail());
        AcceptOutcome pay = accept.accept(CLIENT, UUID.randomUUID(), new PaymentRequest("FEE-" + UUID.randomUUID(),
                "3100", "IQD", "NGB0012345678", "PERMIT_FEE", q.quote().quoteId()), null);
        assertEquals(202, pay.status());
        complete(pay.mxTxnId(), "NGB-RVS-1");
        String sagaId = jdbc.sql("SELECT saga_id FROM mx_saga WHERE quote_id = :q").param("q", q.quote().quoteId())
                .query(String.class).single();
        String step1 = jdbc.sql("SELECT step_id FROM mx_saga_step WHERE saga_id = :s").param("s", sagaId)
                .query(String.class).single();
        assertEquals("PAID", sagaState(sagaId));
        assertEquals("DUE", stepStatus(step1));

        // Reversal requested (four-eyes): the payment is corrected, the saga goes to MANUAL_REVIEW, its step is held.
        assertEquals(200, reversals.request(pay.mxTxnId(), "ops.a", "ops.b", "duplicate posting").status());
        assertEquals("REVERSAL_PENDING", state(pay.mxTxnId()));
        assertEquals("MANUAL_REVIEW", sagaState(sagaId));
        assertEquals("HELD", stepStatus(step1));
        assertEquals("PAYMENT_CORRECTION", heldReason(step1));
        assertEquals("saga-not-runnable", sagas.claimStep(step1, stepVersion(step1)).problem());

        // NGB refuses: the payment returns to COMPLETED, the saga stays in MANUAL_REVIEW with its step held (P-018) ...
        ReversalService.Result r = reversals.refuse(pay.mxTxnId(), "ops.a", "ops.b", "NGB letter: posting is valid");
        assertEquals(200, r.status());
        assertEquals("COMPLETED", state(pay.mxTxnId()));
        assertEquals("MANUAL_REVIEW", sagaState(sagaId));
        assertEquals("HELD", stepStatus(step1));
        assertEquals("PAYMENT_CORRECTION", heldReason(step1));
        // ... the timers (CPR window release, re-drive, review) release nothing ...
        timers.tick();
        assertEquals("MANUAL_REVIEW", sagaState(sagaId));
        assertEquals("HELD", stepStatus(step1));
        assertEquals(409, sagas.claimStep(step1, stepVersion(step1)).status());
        assertEquals(1, steps(sagaId));

        // ... and only the four-eyes resolve on CPR's written answer takes it out.
        assertEquals(422, sagas.resolve(sagaId, "NOT_RECORDED", "ops.a", "ops.a", "CPR letter").status());   // two people
        assertEquals(422, sagas.resolve(sagaId, "NOT_RECORDED", "ops.a", "ops.b", " ").status());            // evidence
        assertEquals("MANUAL_REVIEW", sagaState(sagaId));
        SagaService.OpResult resolved = sagas.resolve(sagaId, "NOT_RECORDED", "ops.a", "ops.b",
                "CPR letter 2026-12-21: no registration recorded for this business reference");
        assertEquals(200, resolved.status(), resolved.detail());
        assertEquals("PAID", sagaState(sagaId));
        assertEquals("DONE", stepStatus(step1));                // the held step is retired by the decision, not reused
        assertEquals("RESOLVED_NOT_RECORDED", jdbc.sql("SELECT outcome FROM mx_saga_step WHERE step_id = :s")
                .param("s", step1).query(String.class).single());
        assertEquals(1, jdbc.sql("SELECT count(*) FROM mx_saga_journal WHERE saga_id = :s AND step_id = :st AND entry_type = 'STEP_RETIRED'")
                .param("s", sagaId).param("st", step1).query(Integer.class).single());
        String step2 = jdbc.sql("SELECT step_id FROM mx_saga_step WHERE saga_id = :s AND step_id <> :old")
                .param("s", sagaId).param("old", step1).query(String.class).single();
        assertEquals("DUE", stepStatus(step2));
        assertEquals(2, jdbc.sql("SELECT attempt_no FROM mx_saga_step WHERE step_id = :s").param("s", step2)
                .query(Integer.class).single());
        assertEquals("REGISTER", jdbc.sql("SELECT kind FROM mx_saga_step WHERE step_id = :s").param("s", step2)
                .query(String.class).single());
        assertEquals(1, jdbc.sql("SELECT count(*) FROM mx_outbox WHERE routing_key = 'saga.cpr_step' AND payload->>'step_id' = :s")
                .param("s", step2).query(Integer.class).single());
        assertEquals(200, sagas.claimStep(step2, stepVersion(step2)).status());   // the new step runs
        assertEquals(1, jdbc.sql("SELECT count(*) FROM mx_saga_journal WHERE saga_id = :s AND entry_type = 'RESOLVED_NOT_RECORDED' AND from_state = 'MANUAL_REVIEW' AND to_state = 'PAID'")
                .param("s", sagaId).query(Integer.class).single());
    }

    private String sagaState(String sagaId) {
        return jdbc.sql("SELECT state FROM mx_saga WHERE saga_id = :s").param("s", sagaId).query(String.class).single();
    }

    private String stepStatus(String stepId) {
        return jdbc.sql("SELECT status FROM mx_saga_step WHERE step_id = :s").param("s", stepId).query(String.class).single();
    }

    private String heldReason(String stepId) {
        return jdbc.sql("SELECT held_reason FROM mx_saga_step WHERE step_id = :s").param("s", stepId).query(String.class).single();
    }

    private long stepVersion(String stepId) {
        return jdbc.sql("SELECT step_version FROM mx_saga_step WHERE step_id = :s").param("s", stepId).query(Long.class).single();
    }

    private int steps(String sagaId) {
        return jdbc.sql("SELECT count(*) FROM mx_saga_step WHERE saga_id = :s").param("s", sagaId).query(Integer.class).single();
    }
}
