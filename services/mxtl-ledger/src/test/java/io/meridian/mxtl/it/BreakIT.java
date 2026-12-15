package io.meridian.mxtl.it;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.meridian.mxtl.breaks.BreakService;
import io.meridian.mxtl.breaks.BreakService.Evidence;
import io.meridian.mxtl.domain.AcceptOutcome;
import io.meridian.mxtl.domain.DispatchOutcome;
import io.meridian.mxtl.domain.PaymentRequest;
import io.meridian.mxtl.recon.ReconService;
import io.meridian.mxtl.recon.SettlementIngest;
import io.meridian.mxtl.recon.SettlementPullMetrics;
import io.meridian.mxtl.repo.LedgerRepository;
import io.meridian.mxtl.reversal.ReversalService;
import io.meridian.mxtl.service.AcceptService;
import io.meridian.mxtl.service.DispatchService;
import io.micrometer.core.instrument.MeterRegistry;
import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.LocalDate;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.HexFormat;
import java.util.List;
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
 * CH-40 §6 break workflow on a real PostgreSQL: T40-20 (closure by its own operator; write-off with one approver),
 * TIMING auto-close, escalation, mx_resolve evidence rules, UNEXPECTED_REVERSAL -> REVERSAL_PENDING -> REVERSED.
 * Profile: tolerance 2 days (TIMING breaks), reversal_mechanism unknown (D-CH40-3: only NGB's REV or letter).
 */
@Testcontainers
@SpringBootTest(properties = {
        "spring.flyway.enabled=true",
        "mxtl.outbox.poll-interval=1h",
        "mxtl.saga.timer-interval=1h",
        "mxtl.recon.interval=1h",
        "mxtl.recon.missing-tolerance-days=2"})
class BreakIT {

    @Container @ServiceConnection
    static PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:18-alpine");

    @Container @ServiceConnection
    static RabbitMQContainer rabbit = new RabbitMQContainer("rabbitmq:4-management-alpine");

    @Autowired AcceptService accept;
    @Autowired DispatchService dispatch;
    @Autowired LedgerRepository repo;
    @Autowired SettlementIngest ingest;
    @Autowired ReconService recon;
    @Autowired BreakService breaks;
    @Autowired ReversalService reversals;
    @Autowired SettlementPullMetrics pullMetrics;
    @Autowired MeterRegistry registry;
    @Autowired JdbcClient jdbc;

    private static final AtomicInteger SEQ = new AtomicInteger();
    private static final Evidence NOTE = new Evidence(null, null, null, "lab note");

    // ---------------------------------------------------------------- helpers

    private String completed(String amount, String ngbRef) {
        AcceptOutcome a = accept.accept("orbit-pay", UUID.randomUUID(),
                new PaymentRequest("TR-" + UUID.randomUUID(), amount, "IQD", "NGB0012345678", "TRANSFER"), null);
        LedgerRepository.Claim c = dispatch.claim(a.mxTxnId(), null).claim().orElseThrow();
        assertEquals(DispatchService.Result.APPLIED,
                dispatch.recordOutcome(a.mxTxnId(), c.claimVersion(), DispatchOutcome.COMPLETED, ngbRef, Map.of(), null));
        return a.mxTxnId();
    }

    private String state(String id) {
        return jdbc.sql("SELECT state FROM mx_transaction WHERE mx_txn_id = :id").param("id", id).query(String.class).single();
    }

    private long breakOf(String id, String type) {
        return jdbc.sql("SELECT break_id FROM mx_recon_break WHERE mx_txn_id = :id AND break_type = :t")
                .param("id", id).param("t", type).query(Long.class).single();
    }

    private String breakStatus(long b) {
        return jdbc.sql("SELECT status FROM mx_recon_break WHERE break_id = :b").param("b", b).query(String.class).single();
    }

    private List<String> chain(long b) {
        return jdbc.sql("SELECT coalesce(from_status, '-') || '>' || to_status FROM mx_break_event WHERE break_id = :b ORDER BY id")
                .param("b", b).query(String.class).list();
    }

    private static String e2e(String id) {
        return "MXE" + id;
    }

    /** Ingests a TBL-CH40-03 file of "TYPE|e2e|ngb_ref|orig_ref|amount" items and reconciles; returns file_id. */
    private long file(String... items) throws Exception {
        int seq = SEQ.incrementAndGet();
        String bd = LocalDate.now(ZoneOffset.UTC).toString();
        StringBuilder sb = new StringBuilder();
        sb.append("H|NGB|MX|NGB-STL-BRK-").append(seq).append('|').append(bd).append('|').append(seq).append('|')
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
        SettlementIngest.Result r = ingest.ingest(raw, "brk-" + seq + ".csv", "m" + seq, sha);
        assertEquals(201, r.status(), r.reason());
        recon.run();
        return r.fileId();
    }

    private static String post(String id, String ref, String amount) {
        return "POST|" + e2e(id) + "|" + ref + "||" + amount;
    }

    private long fieldMismatch(String amount, String ngbRef) throws Exception {
        String id = completed(amount, ngbRef);
        file(post(id, ngbRef, amount + "1.000"));                        // the file shows another amount
        assertEquals("RECON_EXCEPTION", state(id));
        return breakOf(id, "FIELD_MISMATCH");
    }

    private String txnOf(long b) {
        return jdbc.sql("SELECT mx_txn_id FROM mx_recon_break WHERE break_id = :b").param("b", b).query(String.class).single();
    }

    // ---------------------------------------------------------------- tests

    @Test
    void timingBreakClosesWhenALaterRecordMatches() throws Exception {
        String late = completed("3100", "NGB-BK-1");
        String other = completed("3101", "NGB-BK-2");
        file(post(other, "NGB-BK-2", "3101.000"));                      // `late` missing, within tolerance
        long b = breakOf(late, "MISSING_IN_FILE");
        assertEquals("TIMING", breakStatus(b));
        assertEquals("COMPLETED", state(late));
        file(post(late, "NGB-BK-1", "3100.000"));                       // arrives in the next file
        assertEquals("SETTLED", state(late));
        assertEquals("CLOSED", breakStatus(b));
        assertEquals("AUTO_MATCHED", jdbc.sql("SELECT resolution FROM mx_recon_break WHERE break_id = :b").param("b", b)
                .query(String.class).single());
        assertEquals(List.of("->TIMING", "TIMING>CLOSED"), chain(b));
    }

    @Test
    void closureByItsOwnOperatorIsRefusedAndMxResolveSettles() throws Exception {      // T40-20
        long b = fieldMismatch("3200", "NGB-BK-3");
        String id = txnOf(b);
        assertEquals(409, breaks.propose(b, "ops.a", "MANUAL_RESOLUTION", "SETTLED", NOTE).status(), "OPEN: acknowledge first");
        assertEquals(200, breaks.acknowledge(b, "ops.a").status());
        assertEquals(200, breaks.propose(b, "ops.a", "MANUAL_RESOLUTION", "SETTLED",
                new Evidence("NGB letter: amount corrected to 3200", null, null, null)).status());
        BreakService.Result own = breaks.approve(b, "ops.a");
        assertEquals(422, own.status());
        assertEquals("four-eyes", own.problem());
        assertEquals("RECON_EXCEPTION", state(id), "a refused closure changes nothing");
        assertEquals(200, breaks.approve(b, "ops.b").status());
        assertEquals("CLOSED", breakStatus(b));
        assertEquals("SETTLED", state(id));
        assertEquals("COMPLETED", repo.find(id).orElseThrow().partnerStatus());
        assertEquals(1, jdbc.sql("""
                SELECT count(*) FROM mx_journal WHERE mx_txn_id = :id AND entry_type = 'MANUAL_RESOLUTION'
                   AND evidence ->> 'break_id' = :b AND evidence ->> 'operator' = 'ops.a' AND evidence ->> 'approver' = 'ops.b'""")
                .param("id", id).param("b", String.valueOf(b)).query(Integer.class).single());
        assertEquals(List.of("->OPEN", "OPEN>INVESTIGATING", "INVESTIGATING>PROPOSED", "PROPOSED>CLOSED"), chain(b));
    }

    @Test
    void writeOffNeedsTwoFinanceApproversDistinctFromTheOperator() throws Exception {  // T40-20
        long b = fieldMismatch("3300", "NGB-BK-4");
        breaks.acknowledge(b, "ops.a");
        assertEquals(200, breaks.proposeWriteOff(b, "ops.a", null, new Evidence(null, null, null, "recovery failed")).status());
        assertEquals(422, breaks.approveWriteOff(b, "fin.a", null).status());
        assertEquals(422, breaks.approveWriteOff(b, "fin.a", "fin.a").status());
        assertEquals(422, breaks.approveWriteOff(b, "fin.a", "ops.a").status());
        assertEquals(422, breaks.approveWriteOff(b, "ops.a", "fin.b").status());
        assertEquals(200, breaks.approveWriteOff(b, "fin.a", "fin.b").status());
        assertEquals("WRITTEN_OFF", jdbc.sql("SELECT resolution FROM mx_recon_break WHERE break_id = :b").param("b", b)
                .query(String.class).single());
        assertEquals("CLOSED", breakStatus(b));
    }

    @Test
    void resolutionsFollowTheEvidence() throws Exception {
        long b = fieldMismatch("3400", "NGB-BK-5");
        breaks.acknowledge(b, "ops.a");
        assertEquals(422, breaks.propose(b, "ops.a", "MANUAL_RESOLUTION", "SETTLED", new Evidence(null, null, null, null)).status());
        assertEquals(422, breaks.propose(b, "ops.a", "MANUAL_RESOLUTION", null, NOTE).status());
        assertEquals(422, breaks.propose(b, "ops.a", "MANUAL_RESOLUTION", "FAILED",
                new Evidence("NGB says not posted", null, null, null)).status(), "the file shows a posting: never FAILED");
        assertEquals(422, breaks.propose(b, "ops.a", "MANUAL_RESOLUTION", "REVERSAL_PENDING", NOTE).status(),
                "REVERSAL_PENDING needs NGB's REV or letter");
        assertEquals(422, breaks.propose(b, "ops.a", "MANUAL_RESOLUTION", "REVERSED",
                new Evidence(null, 999_999L, 1, null)).status(), "a record that is not this payment's");
        assertEquals("INVESTIGATING", breakStatus(b), "refused proposals leave the break where it was");
        // propose, reject (not by the operator), propose again
        assertEquals(200, breaks.propose(b, "ops.a", "NO_STATE_CHANGE", null, NOTE).status());
        assertEquals(422, breaks.reject(b, "ops.a", "own proposal").status());
        assertEquals(200, breaks.reject(b, "ops.b", "needs NGB's letter").status());
        assertEquals("INVESTIGATING", breakStatus(b));
    }

    @Test
    void unexpectedReversalResolvesToReversalPendingAndIsConfirmedByTheRecordOrALetter() throws Exception {
        String id = completed("3500", "NGB-BK-6");
        String id2 = completed("3501", "NGB-BK-7");
        file(post(id, "NGB-BK-6", "3500.000"), post(id2, "NGB-BK-7", "3501.000"));
        long revFile = file("REV|" + e2e(id) + "|NGB-BK-6R|NGB-BK-6|3500.000", "REV|" + e2e(id2) + "|NGB-BK-7R|NGB-BK-7|3501.000");
        assertEquals("RECON_EXCEPTION", state(id));
        long b = breakOf(id, "UNEXPECTED_REVERSAL");
        breaks.acknowledge(b, "ops.a");
        // the REV record (D-CH40-3: allowed even while reversal_mechanism is unknown)
        assertEquals(200, breaks.propose(b, "ops.a", "MANUAL_RESOLUTION", "REVERSAL_PENDING",
                new Evidence(null, revFile, 1, null)).status());
        assertEquals(200, breaks.approve(b, "ops.b").status());
        assertEquals("REVERSAL_PENDING", state(id));
        assertEquals("REVERSING", repo.find(id).orElseThrow().partnerStatus());
        assertEquals(422, reversals.confirm(id, "ops.a", "ops.b", null, null, null).status(), "evidence required");
        assertEquals(422, reversals.confirm(id, "ops.a", "ops.a", null, revFile, 1).status(), "four-eyes");
        assertEquals(422, reversals.confirm(id, "ops.a", "ops.b", null, revFile, 2).status(), "another payment's REV");
        assertEquals(200, reversals.confirm(id, "ops.a", "ops.b", null, revFile, 1).status());
        assertEquals("REVERSED", state(id));
        // the second payment: NGB's letter on both steps
        long b2 = breakOf(id2, "UNEXPECTED_REVERSAL");
        breaks.acknowledge(b2, "ops.a");
        breaks.bankQuery(b2, "ops.a", "NGB case 77");
        breaks.bankAnswer(b2, "ops.a", "NGB letter 2026-12-15: reversed at MX's request");
        assertEquals(200, breaks.propose(b2, "ops.a", "MANUAL_RESOLUTION", "REVERSAL_PENDING",
                new Evidence("NGB letter 2026-12-15", null, null, null)).status());
        assertEquals(200, breaks.approve(b2, "ops.b").status());
        assertEquals(200, reversals.confirm(id2, "ops.c", "ops.d", "NGB letter 2026-12-15", null, null).status());
        assertEquals("REVERSED", state(id2));
        assertTrue(chain(b2).contains("INVESTIGATING>BANK_QUERY") && chain(b2).contains("BANK_QUERY>INVESTIGATING"));
    }

    @Test
    void overdueBreaksEscalateAndTheLeadReassigns() throws Exception {
        long b = fieldMismatch("3600", "NGB-BK-8");
        jdbc.sql("UPDATE mx_recon_break SET due_at = now() - interval '1 minute' WHERE break_id = :b").param("b", b).update();
        assertTrue(recon.escalateOverdue() >= 1);
        assertEquals("ESCALATED", breakStatus(b));
        assertEquals(200, breaks.acknowledge(b, "lead.a").status());
        assertEquals("INVESTIGATING", breakStatus(b));
        assertEquals(List.of("->OPEN", "OPEN>ESCALATED", "ESCALATED>INVESTIGATING"), chain(b));
    }

    @Test
    void pullFaultsAreCountedPerCodeAndTheStreakResetsOnAListing() {
        pullMetrics.fault("700110", "LIST");
        pullMetrics.fault("700110", "LIST");
        pullMetrics.fault("<script>", "list; drop");                      // bounded labels
        assertEquals(2.0, registry.get("mx_settlement_pull_faults").tag("code", "700110").tag("phase", "LIST").counter().count());
        assertEquals(1.0, registry.get("mx_settlement_pull_faults").tag("code", "other").tag("phase", "OTHER").counter().count());
        assertEquals(3, pullMetrics.consecutive());
        pullMetrics.listed();
        assertEquals(0.0, registry.get("mx_settlement_pull_consecutive_faults").gauge().value());
    }
}
