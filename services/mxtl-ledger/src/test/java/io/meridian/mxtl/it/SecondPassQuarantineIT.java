package io.meridian.mxtl.it;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.meridian.mxtl.domain.AcceptOutcome;
import io.meridian.mxtl.domain.DispatchOutcome;
import io.meridian.mxtl.domain.PaymentRequest;
import io.meridian.mxtl.recon.ReconService;
import io.meridian.mxtl.recon.SettlementIngest;
import io.meridian.mxtl.service.AcceptService;
import io.meridian.mxtl.service.DispatchService;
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
 * The second pass (CH-40 §5.2) and an earlier QUARANTINED file: the quarantined file blocks missing-in-file detection
 * while its date plus the missing tolerance is after the reconciled file's business date, and stops blocking once the
 * tolerance has passed (a file nobody fixes must not stop detection for good). Tolerance 2 days; the quarantined file's
 * date is the day it was received (no parsed business date), moved by hand to each side of the boundary.
 */
@Testcontainers
@SpringBootTest(properties = {
        "spring.flyway.enabled=true",
        "mxtl.outbox.poll-interval=1h",
        "mxtl.saga.timer-interval=1h",
        "mxtl.recon.interval=1h",
        "mxtl.recon.missing-tolerance-days=2"})
class SecondPassQuarantineIT {

    @Container @ServiceConnection
    static PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:18-alpine");

    @Container @ServiceConnection
    static RabbitMQContainer rabbit = new RabbitMQContainer("rabbitmq:4-management-alpine");

    @Autowired AcceptService accept;
    @Autowired DispatchService dispatch;
    @Autowired SettlementIngest ingest;
    @Autowired ReconService recon;
    @Autowired JdbcClient jdbc;

    private static final String CLIENT = "orbit-pay";
    private static final int TOLERANCE = 2;

    @Test
    void quarantinedFileBlocksTheSecondPassOnlyWithinTheTolerance() throws Exception {
        // A COMPLETED payment that NGB's files do not show.
        AcceptOutcome missing = accept.accept(CLIENT, UUID.randomUUID(),
                new PaymentRequest("TR-" + UUID.randomUUID(), "4000", "IQD", "NGB0012345678", "TRANSFER"), null);
        var claim = dispatch.claim(missing.mxTxnId(), null).claim().orElseThrow();
        assertEquals(DispatchService.Result.APPLIED, dispatch.recordOutcome(missing.mxTxnId(), claim.claimVersion(),
                DispatchOutcome.COMPLETED, "NGB-QP-1", Map.of(), null));

        // An earlier file NGB sent truncated: QUARANTINED, no business date.
        String truncated = fileText(90, post(1, "MXE01" + "Q".repeat(24), "NGB-QP-9", "10.000"));
        byte[] bad = truncated.substring(0, truncated.lastIndexOf("T|")).getBytes(StandardCharsets.UTF_8);
        SettlementIngest.Result q = ingest.ingest(bad, "q.csv", "mq", sha(bad));
        assertEquals("quarantined", q.outcome());

        // Inside the tolerance: received TOLERANCE - 1 days before today's business date -> blocks.
        receivedDaysAgo(q.fileId(), TOLERANCE - 1);
        reconcile(1);
        assertEquals("COMPLETED", txnState(missing.mxTxnId()));
        assertEquals(0, missingBreaks(missing.mxTxnId()), "quarantined file within the tolerance blocks the second pass");

        // Tolerance passed: received exactly TOLERANCE days before -> no longer blocks; the payment is detected missing.
        receivedDaysAgo(q.fileId(), TOLERANCE);
        reconcile(2);
        assertEquals(1, missingBreaks(missing.mxTxnId()), "quarantined file past the tolerance no longer blocks");
        // Completed today with a 2-day tolerance: a TIMING break, the payment keeps its state (absence is not failure).
        assertEquals("TIMING", jdbc.sql("SELECT status FROM mx_recon_break WHERE mx_txn_id = :id AND break_type = 'MISSING_IN_FILE'")
                .param("id", missing.mxTxnId()).query(String.class).single());
        assertEquals("COMPLETED", txnState(missing.mxTxnId()));
        assertEquals("QUARANTINED", jdbc.sql("SELECT status FROM mx_settlement_file WHERE file_id = :f")
                .param("f", q.fileId()).query(String.class).single());
    }

    /** Ingests and reconciles a regular file for today's business date that does not show the payment. */
    private void reconcile(int seq) throws Exception {
        byte[] raw = fileText(seq, post(1, "MXE01" + String.valueOf((char) ('A' + seq)).repeat(24), "NGB-QP-U" + seq, "5.000"))
                .getBytes(StandardCharsets.UTF_8);
        SettlementIngest.Result r = ingest.ingest(raw, "f" + seq + ".csv", "m" + seq, sha(raw));
        assertEquals(201, r.status(), r.reason());
        recon.run();
        assertEquals("DONE", jdbc.sql("SELECT status FROM mx_settlement_file WHERE file_id = :f")
                .param("f", r.fileId()).query(String.class).single());
        assertTrue(recon.breaksJson().contains("UNMATCHED_BANK_RECORD"));
    }

    private void receivedDaysAgo(long fileId, int days) {
        jdbc.sql("UPDATE mx_settlement_file SET received_at = now() - make_interval(days => :d) WHERE file_id = :f")
                .param("d", days).param("f", fileId).update();
    }

    private int missingBreaks(String mxTxnId) {
        return jdbc.sql("SELECT count(*) FROM mx_recon_break WHERE mx_txn_id = :id AND break_type = 'MISSING_IN_FILE'")
                .param("id", mxTxnId).query(Integer.class).single();
    }

    private String txnState(String id) {
        return jdbc.sql("SELECT state FROM mx_transaction WHERE mx_txn_id = :id").param("id", id).query(String.class).single();
    }

    private static String fileText(int seq, String... details) {
        StringBuilder sb = new StringBuilder();
        String bd = LocalDate.now(ZoneOffset.UTC).toString();
        sb.append("H|NGB|MX|NGB-STL-").append(bd).append('-').append(seq).append('|').append(bd).append('|').append(seq)
                .append('|').append(OffsetDateTime.now(ZoneOffset.UTC).plusMinutes(1)).append("|1.0|\n");
        long postSum = 0;
        for (String d : details) {
            sb.append(d).append('\n');
            postSum += new java.math.BigDecimal(d.split("\\|")[6]).movePointRight(3).longValueExact();
        }
        sb.append("T|").append(details.length).append('|').append(details.length).append('|')
                .append(java.math.BigDecimal.valueOf(postSum, 3).toPlainString()).append("|0|0.000\n");
        return sb.toString();
    }

    private static String post(int n, String e2e, String ref, String amount) {
        String d = LocalDate.now(ZoneOffset.UTC).toString();
        return "D|" + n + "|POST|" + e2e + "|" + ref + "||" + amount + "|IQD|OPSETTLE01|NGB0012345678|" + d + "|" + d;
    }

    private static String sha(byte[] b) throws Exception {
        return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(b));
    }
}
