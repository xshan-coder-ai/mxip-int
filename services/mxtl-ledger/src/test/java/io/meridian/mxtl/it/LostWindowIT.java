package io.meridian.mxtl.it;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.meridian.mxtl.recon.LostWindowService;
import io.meridian.mxtl.recon.ReconService;
import io.meridian.mxtl.recon.SettlementIngest;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Instant;
import java.util.HexFormat;
import java.util.List;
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
 * CH-40 §4.2 lost settlement windows and T40-24 year-end sequence reset on a real PostgreSQL. NGB calendar: Sunday to
 * Thursday, files due 06:00 +03:00 on the next business day (placeholders); 2025-12-24 is an NGB holiday (M10).
 * 2025-12-21 is a Sunday.
 */
@Testcontainers
@SpringBootTest(properties = {
        "spring.flyway.enabled=true",
        "mxtl.outbox.poll-interval=1h",
        "mxtl.saga.timer-interval=1h",
        "mxtl.recon.interval=1h",
        "mxtl.lost-window.enabled=false",
        "mxtl.lost-window.seq-grace=0s",
        "mxtl.lost-window.holidays=2025-12-24"})
class LostWindowIT {

    @Container @ServiceConnection
    static PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:18-alpine");

    @Container @ServiceConnection
    static RabbitMQContainer rabbit = new RabbitMQContainer("rabbitmq:4-management-alpine");

    @Autowired SettlementIngest ingest;
    @Autowired ReconService recon;
    @Autowired LostWindowService lost;
    @Autowired JdbcClient jdbc;

    private static final AtomicInteger NAME = new AtomicInteger();

    /** An empty TBL-CH40-03 file for one business date and sequence. */
    private SettlementIngest.Result file(String ngbId, String businessDate, int seq) throws Exception {
        byte[] raw = ("H|NGB|MX|" + ngbId + "|" + businessDate + "|" + seq + "|" + businessDate + "T18:00:00+03:00|1.0|\n"
                + "T|0|0|0.000|0|0.000\n").getBytes(StandardCharsets.UTF_8);
        String sha = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(raw));
        int n = NAME.incrementAndGet();
        return ingest.ingest(raw, "lw-" + n + ".csv", "m" + n, sha);
    }

    private String status(String key) {
        return jdbc.sql("SELECT status FROM mx_recon_break WHERE break_key = :k").param("k", key)
                .query(String.class).optional().orElse(null);
    }

    private String fileStatus(long id) {
        return jdbc.sql("SELECT status FROM mx_settlement_file WHERE file_id = :f").param("f", id).query(String.class).single();
    }

    @Test
    void lostDaysAndSequencesOpenEscalateAndCloseYearEndResetStagesOnce() throws Exception {
        assertEquals(201, file("NGB-STL-2025-12-21", "2025-12-21", 1).status());
        assertEquals(201, file("NGB-STL-2025-12-23", "2025-12-23", 2).status());
        recon.run();

        // Sunday 28 Dec 05:00 +03: Thursday's file is not due until 06:00 today.
        lost.detect(Instant.parse("2025-12-28T02:00:00Z"));
        assertEquals("OPEN", status("LOST_WINDOW:DAY:2025-12-22"));
        assertNull(status("LOST_WINDOW:DAY:2025-12-24"));                   // NGB holiday (M10): never a lost window
        assertNull(status("LOST_WINDOW:DAY:2025-12-25"));
        Instant noon = Instant.parse("2025-12-28T09:00:00Z");
        lost.detect(noon);
        assertEquals("OPEN", status("LOST_WINDOW:DAY:2025-12-25"));
        assertNull(status("LOST_WINDOW:DAY:2025-12-26"));                   // Friday
        assertNull(status("LOST_WINDOW:DAY:2025-12-27"));                   // Saturday
        assertNull(status("LOST_WINDOW:DAY:2025-12-28"));                   // today
        assertNull(status("LOST_WINDOW:DAY:2025-12-23"));                   // delivered
        assertEquals(0, lost.detect(noon).opened());                         // re-detection is a no-op
        assertEquals("reconciliation-p1", jdbc.sql("SELECT owner FROM mx_recon_break WHERE break_key = 'LOST_WINDOW:DAY:2025-12-22'")
                .query(String.class).single());

        // Ageing escalates it; NGB's late file closes it, citing the file.
        jdbc.sql("UPDATE mx_recon_break SET due_at = now() - interval '1 minute' WHERE break_key = 'LOST_WINDOW:DAY:2025-12-22'").update();
        recon.escalateOverdue();
        assertEquals("ESCALATED", status("LOST_WINDOW:DAY:2025-12-22"));
        SettlementIngest.Result late = file("NGB-STL-2025-12-22", "2025-12-22", 3);
        assertEquals(201, late.status());
        lost.detect(noon);
        assertEquals("ESCALATED", status("LOST_WINDOW:DAY:2025-12-22"));    // staged, not yet reconciled
        recon.run();
        assertEquals(1, lost.detect(noon).closed());
        assertEquals("CLOSED", status("LOST_WINDOW:DAY:2025-12-22"));
        assertEquals("AUTO_MATCHED:" + late.fileId(), jdbc.sql("""
                SELECT resolution || ':' || (evidence->'matched_file'->>'file_id') FROM mx_recon_break
                 WHERE break_key = 'LOST_WINDOW:DAY:2025-12-22'""").query(String.class).single());
        assertEquals(List.of("->OPEN", "OPEN>ESCALATED", "ESCALATED>CLOSED"), jdbc.sql("""
                SELECT coalesce(e.from_status, '-') || '>' || e.to_status FROM mx_break_event e
                  JOIN mx_recon_break b ON b.break_id = e.break_id
                 WHERE b.break_key = 'LOST_WINDOW:DAY:2025-12-22' ORDER BY e.id""").query(String.class).list());
        assertEquals("OPEN", status("LOST_WINDOW:DAY:2025-12-25"));         // others stay open

        // T40-24: the sequence restarts at 1 in the new business year -> staged, once.
        SettlementIngest.Result jan = file("NGB-STL-2026-01-04", "2026-01-04", 1);
        assertEquals(201, jan.status(), jan.reason());
        SettlementIngest.Result dup = file("NGB-STL-2026-01-05-X", "2026-01-05", 1);
        assertEquals("quarantined", dup.outcome());
        assertTrue(dup.reason().contains("sequence 1 of 2026 already used"), dup.reason());

        // A sequence gap in the new year: HELD, then LOST_WINDOW:SEQ, closed when the gap fills.
        SettlementIngest.Result three = file("NGB-STL-2026-01-06", "2026-01-06", 3);
        assertEquals(202, three.status());
        recon.run();
        lost.detect(Instant.now().plusSeconds(5));
        assertEquals("OPEN", status("LOST_WINDOW:SEQ:2026:2"));
        assertNull(status("LOST_WINDOW:SEQ:2025:2"));
        SettlementIngest.Result two = file("NGB-STL-2026-01-05", "2026-01-05", 2);
        assertEquals(201, two.status(), two.reason());
        assertEquals("STAGED", fileStatus(three.fileId()));                // promoted within the year
        recon.run();
        lost.detect(Instant.now().plusSeconds(5));
        assertEquals("CLOSED", status("LOST_WINDOW:SEQ:2026:2"));
        assertEquals(1, jdbc.sql("""
                SELECT count(*) FROM mx_settlement_file WHERE replaces IS NULL AND status = 'DONE'
                   AND EXTRACT(YEAR FROM business_date) = 2026 AND file_seq = 1""").query(Integer.class).single());
    }
}
