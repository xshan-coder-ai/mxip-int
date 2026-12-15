package io.meridian.mxtl.it;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.meridian.mxtl.domain.AcceptOutcome;
import io.meridian.mxtl.domain.DispatchOutcome;
import io.meridian.mxtl.domain.PaymentRequest;
import io.meridian.mxtl.recon.ReconService;
import io.meridian.mxtl.recon.SettlementIngest;
import io.meridian.mxtl.repo.LedgerRepository;
import io.meridian.mxtl.service.AcceptService;
import io.meridian.mxtl.service.DispatchService;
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
 * CH-40 §4.3 labelled corrections on a real PostgreSQL: identical records REPEAT, a changed one BREAK_CORRECTION, a
 * dropped one WITHDRAWN_IN_CORRECTION with SETTLEMENT_BREAK on its row, never an automatic undo (T40-05); corrections
 * outside the sequence; four-eyes revalidation of a quarantined file, staged once (T40-24).
 * Tests share one database and one file sequence, so each builds on the sequence it finds.
 */
@Testcontainers
@SpringBootTest(properties = {
        "spring.flyway.enabled=true",
        "mxtl.outbox.poll-interval=1h",
        "mxtl.saga.timer-interval=1h",
        "mxtl.recon.interval=1h",
        "mxtl.recon.missing-tolerance-days=2"})
class CorrectionIT {

    @Container @ServiceConnection
    static PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:18-alpine");

    @Container @ServiceConnection
    static RabbitMQContainer rabbit = new RabbitMQContainer("rabbitmq:4-management-alpine");

    @Autowired AcceptService accept;
    @Autowired DispatchService dispatch;
    @Autowired SettlementIngest ingest;
    @Autowired ReconService recon;
    @Autowired JdbcClient jdbc;

    private static final AtomicInteger NAME = new AtomicInteger();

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

    private int breaks(String id, String type) {
        return jdbc.sql("SELECT count(*) FROM mx_recon_break WHERE mx_txn_id = :id AND break_type = :t")
                .param("id", id).param("t", type).query(Integer.class).single();
    }

    private String fileStatus(long f) {
        return jdbc.sql("SELECT status FROM mx_settlement_file WHERE file_id = :f").param("f", f).query(String.class).single();
    }

    private String outcome(long f, String id) {
        return jdbc.sql("SELECT outcome FROM mx_settlement_record WHERE file_id = :f AND e2e_id = :e")
                .param("f", f).param("e", "MXE" + id).query(String.class).single();
    }

    private int nextSeq() {
        Integer last = jdbc.sql("SELECT max(file_seq) FROM mx_settlement_file WHERE status IN ('STAGED','DONE') AND replaces IS NULL")
                .query(Integer.class).optional().orElse(null);
        return last == null ? 1 : last + 1;
    }

    private static String post(String id, String ref, String amount) {
        return "POST|MXE" + id + "|" + ref + "||" + amount;
    }

    /** A TBL-CH40-03 file; {@code replaces} non-null makes it a labelled correction (header field 9). */
    private static byte[] raw(String ngbId, int seq, String replaces, boolean truncate, String... items) {
        String bd = LocalDate.now(ZoneOffset.UTC).toString();
        StringBuilder sb = new StringBuilder();
        sb.append("H|NGB|MX|").append(ngbId).append('|').append(bd).append('|').append(seq).append('|')
                .append(OffsetDateTime.now(ZoneOffset.UTC).plusMinutes(1)).append("|1.0|")
                .append(replaces == null ? "" : replaces).append('\n');
        long posts = 0, postSum = 0;
        int n = 0;
        for (String it : items) {
            String[] f = it.split("\\|", -1);
            long minor = new BigDecimal(f[4]).movePointRight(3).longValueExact();
            posts++;
            postSum += minor;
            sb.append("D|").append(++n).append('|').append(f[0]).append('|').append(f[1]).append('|').append(f[2])
                    .append('|').append(f[3]).append('|').append(f[4]).append("|IQD|OPSETTLE01|NGB0012345678|")
                    .append(bd).append('|').append(bd).append('\n');
        }
        if (!truncate) {
            sb.append("T|").append(items.length).append('|').append(posts).append('|')
                    .append(BigDecimal.valueOf(postSum, 3).toPlainString()).append("|0|0.000\n");
        }
        return sb.toString().getBytes(StandardCharsets.UTF_8);
    }

    private SettlementIngest.Result put(byte[] raw) throws Exception {
        String sha = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(raw));
        int n = NAME.incrementAndGet();
        return ingest.ingest(raw, "cor-" + n + ".csv", "m" + n, sha);
    }

    // ---------------------------------------------------------------- tests

    @Test
    void correctionRepeatsBreaksAndWithdrawsNeverUndoes() throws Exception {      // T40-05
        String p = completed("10.000", "NGBCORP0001");
        String q = completed("20.000", "NGBCORQ0001");
        String r = completed("30.000", "NGBCORR0001");
        int seq = nextSeq();
        String id = "NGB-STL-COR-" + seq;
        SettlementIngest.Result o = put(raw(id, seq, null, false,
                post(p, "NGBCORP0001", "10.000"), post(q, "NGBCORQ0001", "20.000"), post(r, "NGBCORR0001", "30.000")));
        assertEquals(201, o.status(), o.reason());
        recon.run();
        assertEquals("SETTLED", state(p));
        assertEquals("SETTLED", state(q));
        assertEquals("SETTLED", state(r));

        SettlementIngest.Result c = put(raw(id + "-C1", seq, id, false,
                post(p, "NGBCORP0001", "10.000"), post(q, "NGBCORQ0001", "21.000")));   // r dropped, q changed
        assertEquals(201, c.status(), c.reason());
        recon.run();
        assertEquals("DONE", fileStatus(c.fileId()));
        assertEquals("REPEAT", outcome(c.fileId(), p));
        assertEquals("BREAK_CORRECTION", outcome(c.fileId(), q));
        assertEquals("SETTLED", state(p));                                     // identical: nothing moves
        assertEquals("RECON_EXCEPTION", state(q));
        assertEquals(1, breaks(q, "CORRECTION"));
        assertEquals("RECON_EXCEPTION", state(r));                             // never back to COMPLETED
        assertEquals(1, breaks(r, "WITHDRAWN_IN_CORRECTION"));
        assertEquals(1, jdbc.sql("""
                SELECT count(*) FROM mx_journal WHERE mx_txn_id = :id AND entry_type = 'SETTLEMENT_BREAK'
                   AND evidence->>'break_type' = 'WITHDRAWN_IN_CORRECTION' AND to_state = 'RECON_EXCEPTION'""")
                .param("id", r).query(Integer.class).single());

        recon.run();                                                           // re-run: nothing new
        assertEquals(1, breaks(r, "WITHDRAWN_IN_CORRECTION"));

        // Corrections stand outside the sequence: the next regular file is contiguous.
        String s = completed("40.000", "NGBCORS0001");
        SettlementIngest.Result next = put(raw("NGB-STL-COR-" + (seq + 1), seq + 1, null, false, post(s, "NGBCORS0001", "40.000")));
        assertEquals(201, next.status(), next.reason());

        // A second correction of the same file is refused into quarantine.
        SettlementIngest.Result again = put(raw(id + "-C2", seq, id, false, post(p, "NGBCORP0001", "10.000")));
        assertEquals("quarantined", again.outcome());
        assertTrue(again.reason().contains("already accepted"), again.reason());
    }

    @Test
    void quarantinedCorrectionRevalidatedFourEyesStagedOnce() throws Exception {   // T40-24
        String p = completed("11.000", "NGBREVP0001");
        String q = completed("12.000", "NGBREVQ0001");
        int seq = nextSeq();
        String id = "NGB-STL-RV-" + seq;
        SettlementIngest.Result c = put(raw(id + "-C1", seq, id, false, post(p, "NGBREVP0001", "11.000")));
        assertEquals("quarantined", c.outcome());
        assertTrue(c.reason().contains("unknown file"), c.reason());

        SettlementIngest.Result early = ingest.revalidate(c.fileId(), "ops.a", "ops.b", "jti-early");
        assertEquals(422, early.status());                                     // original still unknown
        assertEquals("QUARANTINED", fileStatus(c.fileId()));

        assertEquals(201, put(raw(id, seq, null, false,
                post(p, "NGBREVP0001", "11.000"), post(q, "NGBREVQ0001", "12.000"))).status());
        recon.run();

        assertEquals(422, ingest.revalidate(c.fileId(), "ops.a", "ops.a", "jti-self").status());   // four-eyes
        SettlementIngest.Result ok = ingest.revalidate(c.fileId(), "ops.a", "ops.b", "jti-ok");
        assertEquals(201, ok.status(), ok.reason());
        assertEquals(409, ingest.revalidate(c.fileId(), "ops.a", "ops.c", "jti-again").status());
        assertEquals(1, jdbc.sql("SELECT count(*) FROM mx_settlement_file WHERE replaces = :r").param("r", id)
                .query(Integer.class).single());                                // staged once, same row
        recon.run();
        assertEquals("DONE", fileStatus(c.fileId()));
        assertEquals("REPEAT", outcome(c.fileId(), p));
        assertEquals("RECON_EXCEPTION", state(q));                              // q dropped by the correction
        assertEquals(1, breaks(q, "WITHDRAWN_IN_CORRECTION"));
        assertEquals("STILL_QUARANTINED,STAGED", jdbc.sql("""
                SELECT string_agg(outcome, ',' ORDER BY id) FROM mx_file_revalidation WHERE file_id = :f""")
                .param("f", c.fileId()).query(String.class).single());
    }

    @Test
    void truncatedFileStaysQuarantined() throws Exception {
        String p = completed("13.000", "NGBTRUP0001");
        int seq = nextSeq();
        SettlementIngest.Result t = put(raw("NGB-STL-TR-" + seq, seq, null, true, post(p, "NGBTRUP0001", "13.000")));
        assertEquals("quarantined", t.outcome());
        SettlementIngest.Result r = ingest.revalidate(t.fileId(), "ops.a", "ops.b", "jti-trunc");
        assertEquals(422, r.status());
        assertEquals("still-quarantined", r.outcome());
        assertEquals("QUARANTINED", fileStatus(t.fileId()));
        assertEquals(1, jdbc.sql("SELECT count(*) FROM mx_settlement_file WHERE file_id = :f AND file_seq IS NULL")
                .param("f", t.fileId()).query(Integer.class).single());           // nothing of it was staged
        assertEquals("COMPLETED", state(p));
    }
}
