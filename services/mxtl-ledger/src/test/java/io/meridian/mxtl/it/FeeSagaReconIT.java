package io.meridian.mxtl.it;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.meridian.mxtl.domain.AcceptOutcome;
import io.meridian.mxtl.domain.DispatchOutcome;
import io.meridian.mxtl.domain.PaymentRequest;
import io.meridian.mxtl.recon.ReconService;
import io.meridian.mxtl.recon.SettlementIngest;
import io.meridian.mxtl.repo.LedgerRepository;
import io.meridian.mxtl.service.AcceptService;
import io.meridian.mxtl.service.DispatchService;
import io.meridian.mxtl.service.SagaService;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.LocalDate;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.HexFormat;
import java.util.Map;
import java.util.UUID;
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
 * CH-45 (T45-01..05, -09, -10, -11, -20) and CH-40 (T40-01, -03, -07, -08, -11, unmatched) on a real PostgreSQL.
 * Timers and the recon job are driven by hand (their schedules are pushed out).
 */
@Testcontainers
@SpringBootTest(properties = {
        "spring.flyway.enabled=true",
        "mxtl.outbox.poll-interval=1h",
        "mxtl.saga.timer-interval=1h",
        "mxtl.recon.interval=1h",
        "mxtl.saga.late-registration=true",
        "mxtl.saga.listed-refusal-codes=PERMIT_WITHDRAWN",
        "mxtl.saga.refund-creditor-account=NGB0099990001",
        "mxtl.recon.missing-tolerance-days=0"})
class FeeSagaReconIT {

    @Container @ServiceConnection
    static PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:18-alpine");

    @Container @ServiceConnection
    static RabbitMQContainer rabbit = new RabbitMQContainer("rabbitmq:4-management-alpine");

    @Autowired SagaService sagas;
    @Autowired AcceptService accept;
    @Autowired DispatchService dispatch;
    @Autowired LedgerRepository repo;
    @Autowired SettlementIngest ingest;
    @Autowired ReconService recon;
    @Autowired JdbcClient jdbc;

    private static final String CLIENT = "orbit-pay";

    private String quote(String permit, String ref, String amount) {
        SagaService.QuoteResult q = sagas.recordQuote(CLIENT, permit, ref, amount, "IQD",
                OffsetDateTime.now(ZoneOffset.UTC).plusMinutes(30), "<QuoteFeeResponse/>");
        assertEquals(201, q.status(), q.detail());
        return q.quote().quoteId();
    }

    private AcceptOutcome payFee(String quoteId, String amount) {
        return accept.accept(CLIENT, UUID.randomUUID(),
                new PaymentRequest("FEE-" + UUID.randomUUID(), amount, "IQD", "NGB0012345678", "PERMIT_FEE", quoteId), null);
    }

    private String sagaState(String sagaOrQuote) {
        return jdbc.sql("SELECT state FROM mx_saga WHERE saga_id = :s OR quote_id = :s").param("s", sagaOrQuote)
                .query(String.class).single();
    }

    private String sagaIdOf(String quoteId) {
        return jdbc.sql("SELECT saga_id FROM mx_saga WHERE quote_id = :q").param("q", quoteId).query(String.class).single();
    }

    private String txnState(String id) {
        return jdbc.sql("SELECT state FROM mx_transaction WHERE mx_txn_id = :id").param("id", id).query(String.class).single();
    }

    /** Dispatch the payment as MI would and complete it at NGB. */
    private void complete(String mxTxnId, String ngbRef) {
        LedgerRepository.Claim c = dispatch.claim(mxTxnId, null).claim().orElseThrow();
        assertEquals(DispatchService.Result.APPLIED,
                dispatch.recordOutcome(mxTxnId, c.claimVersion(), DispatchOutcome.COMPLETED, ngbRef, Map.of(), null));
    }

    private record Step(String id, long version) {}

    private Step liveStep(String sagaId) {
        return jdbc.sql("SELECT step_id, step_version FROM mx_saga_step WHERE saga_id = :s AND status IN ('DUE','OPEN')")
                .param("s", sagaId).query((rs, i) -> new Step(rs.getString(1), rs.getLong(2))).single();
    }

    /** MI's TBL-CH45-04: claim, attempt, call (simulated), record. */
    private int runStep(String sagaId, String outcome, String code) {
        Step st = liveStep(sagaId);
        SagaService.StepClaim c = sagas.claimStep(st.id(), st.version());
        assertEquals(200, c.status());
        long v = ((Number) c.body().get("step_version")).longValue();
        assertEquals(200, sagas.openAttempt(st.id(), v));
        return sagas.recordOutcome(st.id(), v, outcome, code, "CPR-REG-1", null);
    }

    // ---------------------------------------------------------------- CH-45

    @Test
    void quoteIsStatedAtPartnerPrecision() {
        SagaService.QuoteResult ok = sagas.recordQuote(CLIENT, "P-PREC-1", "CPRQ-PREC-1", "12000.000", "IQD",
                OffsetDateTime.now(ZoneOffset.UTC).plusMinutes(30), "<QuoteFeeResponse/>");
        assertEquals(201, ok.status(), ok.detail());
        assertEquals("12000", ok.quote().amountText());                         // IQD: partners send 0 places
        SagaService.QuoteResult frac = sagas.recordQuote(CLIENT, "P-PREC-2", "CPRQ-PREC-2", "12000.500", "IQD",
                OffsetDateTime.now(ZoneOffset.UTC).plusMinutes(30), "<QuoteFeeResponse/>");
        assertEquals(422, frac.status());                                       // not payable: never recorded
    }

    @Test
    void quoteToRegistrationIsOneSagaAndOneCprCall() {
        String q = quote("P-OK-1", "CPRQ-OK-1", "25000.000");      // CPR states fils; the quote states 25000
        AcceptOutcome a = payFee(q, "25000");
        assertEquals(202, a.status());
        assertEquals("PAYMENT_PENDING", sagaState(q));
        complete(a.mxTxnId(), "NGB-OK-1");
        String saga = sagaIdOf(q);
        assertEquals("PAID", sagaState(saga));                                       // S7: same transaction
        assertEquals(1, jdbc.sql("SELECT count(*) FROM mx_outbox WHERE routing_key = 'saga.cpr_step' AND aggregate_id = :s")
                .param("s", saga).query(Integer.class).single());
        assertEquals(200, runStep(saga, "CPR_REGISTERED", null));
        assertEquals("REGISTERED", sagaState(saga));
        assertEquals(1, jdbc.sql("SELECT count(*) FROM mx_saga_journal WHERE saga_id = :s AND entry_type = 'CPR_ATTEMPT_STARTED'")
                .param("s", saga).query(Integer.class).single());
    }

    @Test
    void quoteChecksAtAcceptAreStored422() {
        String q = quote("P-CHK-1", "CPRQ-CHK-1", "1000");
        // T45-02/03: no quote for PERMIT_FEE; quote on TRANSFER; one minor unit off; another client's quote
        assertEquals(422, accept.accept(CLIENT, UUID.randomUUID(),
                new PaymentRequest("R1-" + UUID.randomUUID(), "1000", "IQD", "NGB0012345678", "PERMIT_FEE", null), null).status());
        assertEquals(422, accept.accept(CLIENT, UUID.randomUUID(),
                new PaymentRequest("R2-" + UUID.randomUUID(), "1000", "IQD", "NGB0012345678", "TRANSFER", q), null).status());
        assertEquals(422, accept.accept(CLIENT, UUID.randomUUID(),
                new PaymentRequest("R3-" + UUID.randomUUID(), "1001", "IQD", "NGB0012345678", "PERMIT_FEE", q), null).status());
        assertEquals(422, accept.accept("someone-else", UUID.randomUUID(),
                new PaymentRequest("R4-" + UUID.randomUUID(), "1000", "IQD", "NGB0012345678", "PERMIT_FEE", q), null).status());
        assertEquals("FEE_QUOTED", sagaState(q));                                    // REJECTED rows leave Q usable
        // T45-04: one quote, one payment
        assertEquals(202, payFee(q, "1000").status());
        assertEquals(422, payFee(q, "1000").status());
        // S9: a second quote for the same permit while the saga is live
        assertEquals(409, sagas.recordQuote(CLIENT, "P-CHK-1", "CPRQ-CHK-2", "1000", "IQD", null, "x").status());
    }

    @Test
    void sameKeyReplayOfAFeePaymentIsByteIdentical() {
        String q = quote("P-RPL-1", "CPRQ-RPL-1", "500");
        UUID key = UUID.randomUUID();
        PaymentRequest r = new PaymentRequest("RPL-" + key, "500", "IQD", "NGB0012345678", "PERMIT_FEE", q);
        AcceptOutcome first = accept.accept(CLIENT, key, r, null);
        AcceptOutcome again = accept.accept(CLIENT, key, r, null);
        assertEquals(202, again.status());
        assertTrue(again.replayed());
        assertEquals(new String(first.body()), new String(again.body()));
    }

    @Test
    void expiredQuoteBeforeDispatchCancelsTheUnsentRow() {
        String q = quote("P-EXP-1", "CPRQ-EXP-1", "700");
        AcceptOutcome a = payFee(q, "700");
        jdbc.sql("UPDATE mx_quote SET expires_at = now() - interval '1 second' WHERE quote_id = :q").param("q", q).update();
        DispatchService.ClaimResult c = dispatch.claim(a.mxTxnId(), null);          // T45-05: claim after expiry
        assertTrue(c.claim().isEmpty());
        assertTrue(c.quoteExpired());
        assertEquals("FAILED", txnState(a.mxTxnId()));
        assertEquals("ABANDONED", sagaState(q));
        assertEquals(1, repo.countJournal(a.mxTxnId(), "CANCELLED_BEFORE_DISPATCH"));
        assertFalse(dispatch.claim(a.mxTxnId(), null).quoteExpired(), "acts once");
    }

    @Test
    void ambiguousCprAnswerNeverRefunds() {
        String q = quote("P-AMB-1", "CPRQ-AMB-1", "900");
        AcceptOutcome a = payFee(q, "900");
        complete(a.mxTxnId(), "NGB-AMB-1");
        String saga = sagaIdOf(q);
        assertEquals(200, runStep(saga, "CPR_AMBIGUOUS", null));                    // T45-09
        assertEquals("CPR_UNKNOWN", sagaState(saga));
        // An unlisted refusal code is ambiguous too (Q-069)
        String q2 = quote("P-AMB-2", "CPRQ-AMB-2", "900");
        AcceptOutcome a2 = payFee(q2, "900");
        complete(a2.mxTxnId(), "NGB-AMB-2");
        assertEquals(200, runStep(sagaIdOf(q2), "CPR_REFUSED", "SOMETHING_UNLISTED"));
        assertEquals("CPR_UNKNOWN", sagaState(q2));
        assertEquals(409, sagas.releaseRefund(saga, "op1", "op2").status());        // S1: not COMPENSATING
        assertEquals(0, jdbc.sql("SELECT count(*) FROM mx_transaction WHERE refund_of IN (:a, :b)")
                .param("a", a.mxTxnId()).param("b", a2.mxTxnId()).query(Integer.class).single());
    }

    @Test
    void expiredAtCprGoesToLateRegistrationThenRegistered() {
        String q = quote("P-LATE-1", "CPRQ-LATE-1", "1200");
        AcceptOutcome a = payFee(q, "1200");
        complete(a.mxTxnId(), "NGB-LATE-1");
        String saga = sagaIdOf(q);
        assertEquals(200, runStep(saga, "CPR_QUOTE_EXPIRED", "QUOTE_EXPIRED"));
        assertEquals("LATE_REG_REQUESTED", sagaState(saga));
        assertEquals(200, runStep(saga, "CPR_REGISTERED", null));
        assertEquals("REGISTERED", sagaState(saga));
    }

    @Test
    void definitiveRefusalCompensatesOnceWithFourEyes() {
        String q = quote("P-REF-1", "CPRQ-REF-1", "1500");
        AcceptOutcome a = payFee(q, "1500");
        complete(a.mxTxnId(), "NGB-REF-1");
        String saga = sagaIdOf(q);
        assertEquals(200, runStep(saga, "CPR_REFUSED", "PERMIT_WITHDRAWN"));        // listed: definitive
        assertEquals("COMPENSATING", sagaState(saga));
        assertEquals(422, sagas.releaseRefund(saga, "op1", "op1").status());        // one person is not four eyes
        SagaService.OpResult r1 = sagas.releaseRefund(saga, "op1", "fin1");
        assertEquals(201, r1.status());
        SagaService.OpResult r2 = sagas.releaseRefund(saga, "op1", "fin1");          // T45-11: restart finds it
        assertEquals(r1.refundTxnId(), r2.refundTxnId());
        assertEquals(1, jdbc.sql("SELECT count(*) FROM mx_transaction WHERE refund_of = :o").param("o", a.mxTxnId())
                .query(Integer.class).single());
        assertEquals("REFUND", jdbc.sql("SELECT purpose FROM mx_transaction WHERE mx_txn_id = :r")
                .param("r", r1.refundTxnId()).query(String.class).single());
        complete(r1.refundTxnId(), "NGB-RF-1");
        assertEquals("REFUNDED", sagaState(saga));
        assertEquals("COMPLETED", txnState(a.mxTxnId()), "the original stays COMPLETED (D-CH40-3)");
    }

    @Test
    void alreadyPaidWithMatchingFieldsIsRegisteredNeverARefusal() {
        String q = quote("P-ALR-1", "CPRQ-ALR-1", "300");
        AcceptOutcome a = payFee(q, "300");
        complete(a.mxTxnId(), "NGB-ALR-1");
        String saga = sagaIdOf(q);
        Step st = liveStep(saga);
        long v = ((Number) sagas.claimStep(st.id(), st.version()).body().get("step_version")).longValue();
        sagas.openAttempt(st.id(), v);
        assertEquals(200, sagas.recordOutcome(st.id(), v, "CPR_ALREADY", "ALREADY_PAID", null,
                new SagaService.Mapped(saga, "P-ALR-1", "300", "IQD")));             // T45-20
        assertEquals("REGISTERED", sagaState(saga));
    }

    @Test
    void openAttemptPastDeadlineIsUnknownAndFencesTheLateAnswer() {
        String q = quote("P-DL-1", "CPRQ-DL-1", "400");
        AcceptOutcome a = payFee(q, "400");
        complete(a.mxTxnId(), "NGB-DL-1");
        String saga = sagaIdOf(q);
        Step st = liveStep(saga);
        long v = ((Number) sagas.claimStep(st.id(), st.version()).body().get("step_version")).longValue();
        sagas.openAttempt(st.id(), v);
        jdbc.sql("UPDATE mx_saga_step SET deadline_at = now() - interval '1 second' WHERE step_id = :s").param("s", st.id()).update();
        assertTrue(sagas.closeOpenAttemptsPastDeadline() >= 1);
        assertEquals("CPR_UNKNOWN", sagaState(saga));
        // A late "registered" for that attempt (version + 1 after the deadline) moves CPR_UNKNOWN -> REGISTERED.
        assertEquals(200, sagas.recordOutcome(st.id(), v, "CPR_REGISTERED", null, "CPR-LATE", null));
        assertEquals("REGISTERED", sagaState(saga));
    }

    // ---------------------------------------------------------------- CH-40

    private static String sha(byte[] b) throws Exception {
        return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(b));
    }

    private String e2e(String mxTxnId) {
        return "MXE" + mxTxnId;
    }

    private AcceptOutcome transfer(String amount) {
        return accept.accept(CLIENT, UUID.randomUUID(),
                new PaymentRequest("TR-" + UUID.randomUUID(), amount, "IQD", "NGB0012345678", "TRANSFER"), null);
    }

    private static String fileText(int seq, String... details) {
        StringBuilder sb = new StringBuilder();
        String bd = LocalDate.now(ZoneOffset.UTC).toString();
        sb.append("H|NGB|MX|NGB-STL-").append(bd).append('-').append(seq).append('|').append(bd).append('|').append(seq)
                .append('|').append(OffsetDateTime.now(ZoneOffset.UTC).plusMinutes(1)).append("|1.0|\n");
        long posts = 0, postSum = 0;
        for (String d : details) {
            sb.append(d).append('\n');
            posts++;
            postSum += new java.math.BigDecimal(d.split("\\|")[6]).movePointRight(3).longValueExact();
        }
        sb.append("T|").append(details.length).append('|').append(posts).append('|')
                .append(java.math.BigDecimal.valueOf(postSum, 3).toPlainString()).append("|0|0.000\n");
        return sb.toString();
    }

    private static String post(int n, String e2e, String ref, String amount) {
        String d = LocalDate.now(ZoneOffset.UTC).toString();
        return "D|" + n + "|POST|" + e2e + "|" + ref + "||" + amount + "|IQD|OPSETTLE01|NGB0012345678|" + d + "|" + d;
    }

    @Test
    void settlementFileMatchesBreaksAndMissing() throws Exception {
        AcceptOutcome ok = transfer("2000");
        AcceptOutcome bad = transfer("3000");
        AcceptOutcome miss = transfer("4000");
        complete(ok.mxTxnId(), "NGB-S-1");
        complete(bad.mxTxnId(), "NGB-S-2");
        complete(miss.mxTxnId(), "NGB-S-3");
        String text = fileText(1,
                post(1, e2e(ok.mxTxnId()), "NGB-S-1", "2000.000"),
                post(2, e2e(bad.mxTxnId()), "NGB-S-2", "3001.000"),                          // amount mismatch
                post(3, "MXE01" + "Z".repeat(24), "NGB-S-9", "50.000"));               // unknown in file
        byte[] raw = text.getBytes(StandardCharsets.UTF_8);
        assertEquals(422, ingest.ingest(raw, "f1.csv", "m1", "deadbeef").status());   // T40-03: marker hash wrong
        SettlementIngest.Result r = ingest.ingest(raw, "f1.csv", "m1", sha(raw) + "  f1.csv");
        assertEquals(201, r.status(), r.reason());
        assertEquals(200, ingest.ingest(raw, "f1.csv", "m1", sha(raw)).status());     // T40-02: duplicate
        recon.run();
        assertEquals("SETTLED", txnState(ok.mxTxnId()));                               // T40-07
        assertEquals("RECON_EXCEPTION", txnState(bad.mxTxnId()));                      // T40-08
        assertEquals("COMPLETED", repo.find(bad.mxTxnId()).orElseThrow().partnerStatus(), "customer status kept");
        assertEquals("RECON_EXCEPTION", txnState(miss.mxTxnId()));                     // T40-11 (tolerance 0 in this test)
        String breaks = recon.breaksJson();
        assertTrue(breaks.contains("FIELD_MISMATCH") && breaks.contains("UNMATCHED_BANK_RECORD")
                && breaks.contains("MISSING_IN_FILE"), breaks);
        assertEquals("DONE", jdbc.sql("SELECT status FROM mx_settlement_file WHERE file_id = :f").param("f", r.fileId())
                .query(String.class).single());
    }

    @Test
    void truncatedFileIsQuarantinedWithNoRecords() throws Exception {
        String text = fileText(50, post(1, "MXE01" + "Y".repeat(24), "NGB-Q-1", "10.000"));
        String truncated = text.substring(0, text.lastIndexOf("T|"));                 // T40-01: no trailer
        byte[] raw = truncated.getBytes(StandardCharsets.UTF_8);
        SettlementIngest.Result r = ingest.ingest(raw, "t.csv", "m", sha(raw));
        assertEquals("quarantined", r.outcome());
        assertNotNull(r.reason());
        assertEquals(0, jdbc.sql("SELECT count(*) FROM mx_settlement_record WHERE file_id = :f").param("f", r.fileId())
                .query(Integer.class).single());
    }
}
