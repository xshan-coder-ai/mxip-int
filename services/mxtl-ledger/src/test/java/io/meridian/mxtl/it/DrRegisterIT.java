package io.meridian.mxtl.it;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

import io.meridian.mxtl.domain.AcceptOutcome;
import io.meridian.mxtl.domain.PaymentRequest;
import io.meridian.mxtl.dr.DrRegisterService;
import io.meridian.mxtl.dr.DrRegisterService.Entry;
import io.meridian.mxtl.recon.ReconService;
import io.meridian.mxtl.recon.SettlementIngest;
import io.meridian.mxtl.service.AcceptService;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Duration;
import java.time.Instant;
import java.time.LocalDate;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.HexFormat;
import java.util.List;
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
 * CH-40 §6.3 / TBL-CH40-07 DR lost-window register on a real PostgreSQL: listed mx_txn_id matched by its derived
 * e2e_id, listed-without-id candidates by amount and creditor (ambiguous ones left to people), escalation at T+1,
 * four-eyes Present/Absent with evidence, holds ending with their entries, IN_LEDGER entries holding nothing.
 */
@Testcontainers
@SpringBootTest(properties = {
        "spring.flyway.enabled=true",
        "mxtl.outbox.poll-interval=1h",
        "mxtl.saga.timer-interval=1h",
        "mxtl.recon.interval=1h",
        "mxtl.lost-window.enabled=false",
        "mxtl.dr.enabled=false",
        "mxtl.dr.finality-window=2d"})
class DrRegisterIT {

    @Container @ServiceConnection
    static PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:18-alpine");

    @Container @ServiceConnection
    static RabbitMQContainer rabbit = new RabbitMQContainer("rabbitmq:4-management-alpine");

    @Autowired AcceptService accept;
    @Autowired SettlementIngest ingest;
    @Autowired ReconService recon;
    @Autowired DrRegisterService dr;
    @Autowired JdbcClient jdbc;

    private static final String I1 = "01KQ0000000000000000000001";
    private static final String I3 = "01KQ0000000000000000000003";
    private static final String U2 = "01KQ0000000000000000000002";

    private String status(long id) {
        return jdbc.sql("SELECT status FROM mx_lost_window WHERE entry_id = :e").param("e", id).query(String.class).single();
    }

    private long entry(String ref) {
        return jdbc.sql("SELECT entry_id FROM mx_lost_window WHERE op_payment_ref = :r").param("r", ref).query(Long.class).single();
    }

    private int[] record(String e2e) {
        return jdbc.sql("SELECT file_id, rec_no FROM mx_settlement_record WHERE e2e_id = :e ORDER BY file_id LIMIT 1")
                .param("e", e2e).query((rs, i) -> new int[] {rs.getInt(1), rs.getInt(2)}).single();
    }

    private String holds(long id) {
        return jdbc.sql("""
                SELECT string_agg(kind || ':' || status || ':' || coalesce(outcome, '-'), ',' ORDER BY kind)
                  FROM mx_dr_hold WHERE entry_id = :e""").param("e", id).query(String.class).optional().orElse(null);
    }

    /** A settlement file of "e2e|ngb_ref|amount|creditor" POST records (unknown to the ledger: UNMATCHED). */
    private void file(String... items) throws Exception {
        String bd = LocalDate.now(ZoneOffset.UTC).toString();
        StringBuilder sb = new StringBuilder("H|NGB|MX|NGB-STL-DR-1|" + bd + "|1|" + OffsetDateTime.now(ZoneOffset.UTC).plusMinutes(1) + "|1.0|\n");
        long sum = 0;
        int n = 0;
        for (String it : items) {
            String[] f = it.split("\\|");
            sum += Long.parseLong(f[2]) * 1000;
            sb.append("D|").append(++n).append("|POST|").append(f[0]).append('|').append(f[1]).append("||").append(f[2])
                    .append(".000|IQD|OPSETTLE01|").append(f[3]).append('|').append(bd).append('|').append(bd).append('\n');
        }
        sb.append("T|").append(n).append('|').append(n).append('|').append(sum / 1000).append(".000|0|0.000\n");
        byte[] raw = sb.toString().getBytes(StandardCharsets.UTF_8);
        String sha = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(raw));
        assertEquals(201, ingest.ingest(raw, "dr-1.csv", "m1", sha).status());
        recon.run();
    }

    @Test
    void registerMatchEscalateAndReleaseFourEyes() throws Exception {
        AcceptOutcome known = accept.accept("orbit-pay", UUID.randomUUID(),
                new PaymentRequest("DR-KNOWN", "10", "IQD", "NGB0012345678", "TRANSFER"), null);
        OffsetDateTime hourAgo = OffsetDateTime.now(ZoneOffset.UTC).minusHours(1);
        OffsetDateTime fiveDays = OffsetDateTime.now(ZoneOffset.UTC).minusDays(5);
        List<Entry> list = List.of(
                new Entry(I1, "orbit-pay", "DR-1", "75", "IQD", "NGB0000000075", hourAgo),
                new Entry(null, "orbit-pay", "DR-2", "88", "IQD", "NGB0000000088", hourAgo),
                new Entry(I3, "orbit-pay", "DR-3", "66", "IQD", "NGB0000000066", fiveDays),
                new Entry(known.mxTxnId(), "orbit-pay", "DR-KNOWN", "10", "IQD", "NGB0012345678", hourAgo),
                new Entry(null, "orbit-pay", "DR-6", "77", "IQD", "NGB0000000077", hourAgo));

        assertEquals(422, dr.register("DR-X", "ORBIT_PAY_LIST", "ops.a", "ops.a", list).status());       // four-eyes
        assertThrows(DrRegisterService.InvalidEntry.class, () -> dr.register("DR-BAD", "ORBIT_PAY_LIST", "ops.a", "ops.b",
                List.of(list.get(0), new Entry(null, "orbit-pay", "DR-7", "x1", "IQD", "C", hourAgo))));
        assertEquals(0, jdbc.sql("SELECT count(*) FROM mx_dr_declaration WHERE declaration_id = 'DR-BAD'")
                .query(Integer.class).single());                                                      // all or nothing
        assertEquals(201, dr.register("DR-1", "ORBIT_PAY_LIST", "ops.a", "ops.b", list).status());
        assertEquals(409, dr.register("DR-1", "ORBIT_PAY_LIST", "ops.a", "ops.b", list).status());
        long e1 = entry("DR-1"), e2 = entry("DR-2"), e3 = entry("DR-3"), e5 = entry("DR-KNOWN"), e6 = entry("DR-6");
        assertEquals("IN_LEDGER", status(e5));
        assertEquals(null, holds(e5));
        assertEquals("REF:HELD:-,ROW:HELD:-", holds(e1));
        assertEquals("REF:HELD:-", holds(e2));

        file("MXE" + I1 + "|NGBDR0000001|75|NGB0000000075",
             "MXE" + U2 + "|NGBDR0000002|88|NGB0000000088",
             "MXE01KQ0000000000000000000091|NGBDR0000091|77|NGB0000000077",
             "MXE01KQ0000000000000000000092|NGBDR0000092|77|NGB0000000077",
             "MXE01KQ0000000000000000000099|NGBDR0000099|99|NGB0000000099");
        DrRegisterService.MatchResult m = dr.match(Instant.now());
        assertEquals(1, m.matched());
        assertEquals(1, m.candidates());
        assertEquals("MATCHED", status(e1));
        assertEquals("CANDIDATE", status(e2));
        assertEquals("ESCALATED", status(e3));                                // nothing by T+1 10:00
        assertEquals("OPEN", status(e6));                                     // two candidates: people decide
        assertEquals(jdbc.sql("SELECT break_id FROM mx_recon_break WHERE e2e_id = :e AND break_type = 'UNMATCHED_BANK_RECORD'")
                        .param("e", "MXE" + I1).query(Long.class).single(),
                jdbc.sql("SELECT break_id FROM mx_lost_window WHERE entry_id = :e").param("e", e1).query(Long.class).single());
        assertEquals(0, dr.match(Instant.now()).matched());                  // re-run: nothing new

        int[] r1 = record("MXE" + I1), r2 = record("MXE" + U2), r9 = record("MXE01KQ0000000000000000000099");
        assertEquals(422, dr.present(e1, "ops.a", "ops.a", (long) r1[0], r1[1]).status());
        assertEquals(422, dr.present(e1, "ops.a", "ops.b", (long) r2[0], r2[1]).status());        // another payment
        assertEquals(409, dr.absent(e1, "ops.a", "ops.b", "letter", Instant.now()).status());     // record in file
        assertEquals(422, dr.present(e3, "ops.a", "ops.b", (long) r9[0], r9[1]).status());
        assertEquals(422, dr.present(e2, "ops.a", "ops.b", (long) r9[0], r9[1]).status());        // other amount
        assertEquals(409, dr.absent(e6, "ops.a", "ops.b", "letter", Instant.now()).status());     // finality window
        assertEquals(409, dr.absent(e6, "ops.a", "ops.b", "letter", Instant.now().plus(Duration.ofDays(3))).status()); // records
        assertEquals(422, dr.absent(e3, "ops.a", "ops.b", " ", Instant.now()).status());          // no letter

        assertEquals(200, dr.present(e1, "ops.a", "ops.b", (long) r1[0], r1[1]).status());
        assertEquals("PRESENT", status(e1));
        assertEquals("REF:RELEASED:PRESENT,ROW:RELEASED:PRESENT", holds(e1));
        assertEquals(409, dr.present(e1, "ops.a", "ops.b", (long) r1[0], r1[1]).status());
        assertEquals(200, dr.present(e2, "ops.c", "ops.b", (long) r2[0], r2[1]).status());
        assertEquals(U2, jdbc.sql("SELECT resolved_mx_txn_id FROM mx_lost_window WHERE entry_id = :e").param("e", e2)
                .query(String.class).single());
        assertEquals(200, dr.absent(e3, "ops.a", "ops.d", "NGB window report: no posting", Instant.now()).status());
        assertEquals("REF:RELEASED:ABSENT,ROW:RELEASED:ABSENT", holds(e3));
        assertEquals("REF:HELD:-", holds(e6));                                // still held
        assertEquals(List.of("->OPEN", "OPEN>ESCALATED", "ESCALATED>ABSENT"), jdbc.sql("""
                SELECT coalesce(from_status, '-') || '>' || to_status FROM mx_lost_window_event WHERE entry_id = :e ORDER BY id""")
                .param("e", e3).query(String.class).list());
    }
}
