package io.meridian.mxtl.it;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.meridian.mxtl.domain.AcceptOutcome;
import io.meridian.mxtl.domain.PaymentRequest;
import io.meridian.mxtl.dr.DrRegisterService;
import io.meridian.mxtl.dr.DrRunbookService;
import io.meridian.mxtl.recon.ReconService;
import io.meridian.mxtl.recon.SettlementIngest;
import io.meridian.mxtl.service.AcceptService;
import io.meridian.mxtl.service.DispatchService;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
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
 * CH-33 / CH-36 TBL-CH36-09 DR runbook on a real PostgreSQL, the site started as the DR site: claims refused under the
 * site hold and on held rows (D-021 extended), 409 dr-hold on held references and keys (D-011/D-016 extended, nothing
 * stored), DR_EPOCH, full-mode DR attempts only for rows from before the hold, recreation of a Present entry matched
 * by the waiting record, webhook sequences above E, resume with re-drive.
 */
@Testcontainers
@SpringBootTest(properties = {
        "spring.flyway.enabled=true",
        "mxtl.outbox.poll-interval=1h",
        "mxtl.saga.timer-interval=1h",
        "mxtl.recon.interval=1h",
        "mxtl.lost-window.enabled=false",
        "mxtl.dr.enabled=false",
        "mxtl.dr.site-hold-on-start=true"})
class DrRunbookIT {

    @Container @ServiceConnection
    static PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:18-alpine");

    @Container @ServiceConnection
    static RabbitMQContainer rabbit = new RabbitMQContainer("rabbitmq:4-management-alpine");

    @Autowired AcceptService accept;
    @Autowired DispatchService dispatch;
    @Autowired DrRunbookService runbook;
    @Autowired DrRegisterService register;
    @Autowired SettlementIngest ingest;
    @Autowired ReconService recon;
    @Autowired JdbcClient jdbc;

    private static final String L1 = "01KR0000000000000000000001";
    private static final String L2 = "01KR0000000000000000000002";
    private static final String OLD_R = "01KR0000000000000000000010";
    private static final String OLD_S = "01KR0000000000000000000011";

    private String state(String id) {
        return jdbc.sql("SELECT state FROM mx_transaction WHERE mx_txn_id = :id").param("id", id).query(String.class).single();
    }

    private int cv(String id) {
        return jdbc.sql("SELECT claim_version FROM mx_transaction WHERE mx_txn_id = :id").param("id", id).query(Integer.class).single();
    }

    /** A row replicated from DC1 before the failover (created before the site hold). */
    private void oldRow(String id, String state) {
        jdbc.sql("""
                INSERT INTO mx_transaction (mx_txn_id, e2e_id, client_id, op_payment_ref, amount, amount_text, currency,
                                            creditor_ngb_account, purpose, state, claim_version, created_at)
                VALUES (:id, 'MXE' || :id, 'orbit-pay', :r, 20, '20', 'IQD', 'NGB0012345678', 'TRANSFER', :s, :cv,
                        now() - interval '1 hour')""")
                .param("id", id).param("r", "OLD-" + id).param("s", state).param("cv", "SUBMITTING".equals(state) ? 1 : 0).update();
        jdbc.sql("INSERT INTO mx_journal (mx_txn_id, entry_type, from_state, to_state, claim_version) VALUES (:id, 'ACCEPTED', NULL, 'RECEIVED', 0)")
                .param("id", id).update();
        if ("SUBMITTING".equals(state)) {
            jdbc.sql("INSERT INTO mx_journal (mx_txn_id, entry_type, from_state, to_state, claim_version) VALUES (:id, 'ATTEMPT_STARTED', 'RECEIVED', 'SUBMITTING', 1)")
                    .param("id", id).update();
        }
    }

    private AcceptOutcome pay(String ref, UUID key) {
        return accept.accept("orbit-pay", key, new PaymentRequest(ref, "41", "IQD", "NGB0012345678", "TRANSFER"), null);
    }

    @Test
    void fullModeDrillUnderTheSiteHold() throws Exception {
        assertEquals("DR_HOLD", jdbc.sql("SELECT mode FROM mx_dr_site").query(String.class).single());   // hold on start
        oldRow(OLD_R, "RECEIVED");
        oldRow(OLD_S, "SUBMITTING");
        AcceptOutcome p0 = pay("NEW-0", UUID.randomUUID());                  // accepted under the hold: allowed
        assertEquals(202, p0.status());
        assertTrue(dispatch.claim(p0.mxTxnId(), null).claim().isEmpty());     // claims refused (site hold)

        assertEquals(409, runbook.epoch("DR-1", "ops.a", "ops.b").status());   // not declared
        assertEquals(200, runbook.declare("DR-1", "FULL", "ops.a", "ops.b").status());
        assertEquals(409, runbook.declare("DR-2", "FULL", "ops.a", "ops.b").status());
        assertEquals(409, runbook.resume("DR-1", "ops.a", "ops.b").status());  // no epoch yet
        assertEquals(409, runbook.fullMode("DR-1", "ops.a", "ops.b").status());
        assertEquals(200, runbook.epoch("DR-1", "ops.a", "ops.b").status());
        assertEquals(409, runbook.epoch("DR-1", "ops.a", "ops.b").status());
        assertTrue(cv(OLD_R) >= DrRunbookService.EPOCH && cv(p0.mxTxnId()) >= DrRunbookService.EPOCH);
        assertTrue(jdbc.sql("SELECT last_value FROM mx_outbox_id_seq").query(Long.class).single() >= DrRunbookService.EPOCH);

        assertEquals(200, runbook.fullMode("DR-1", "ops.a", "ops.b").status());
        assertEquals("UNKNOWN", state(OLD_R));                                // DR attempt, never re-sent
        assertEquals("UNKNOWN", state(OLD_S));
        assertEquals("RECEIVED", state(p0.mxTxnId()));                        // after the hold: a new payment
        assertEquals(List.of("ACCEPTED", "DR_EPOCH", "DR_RUNBOOK_ATTEMPT", "DR_ATTEMPT_UNKNOWN"), jdbc.sql(
                "SELECT entry_type FROM mx_journal WHERE mx_txn_id = :id ORDER BY id").param("id", OLD_R).query(String.class).list());

        // Orbit Pay's list: L1 (with its key) and L2 lost in DC1's window.
        UUID k1 = UUID.randomUUID();
        OffsetDateTime at = OffsetDateTime.now(ZoneOffset.UTC).minusMinutes(30);
        assertEquals(201, register.register("DR-1-LIST", "ORBIT_PAY_LIST", "ops.a", "ops.b", List.of(
                new DrRegisterService.Entry(L1, "orbit-pay", "LOST-1", "41", "IQD", "NGB0012345678", at, k1.toString()),
                new DrRegisterService.Entry(L2, "orbit-pay", "LOST-2", "42", "IQD", "NGB0012345678", at))).status());
        assertEquals(409, pay("LOST-1", UUID.randomUUID()).status());         // held reference
        assertEquals(409, pay("OTHER-REF", k1).status());                      // held key
        assertEquals(0, jdbc.sql("SELECT count(*) FROM mx_idempotency WHERE idem_key = :k").param("k", k1).query(Integer.class).single());

        // NGB's file holds L1's posting; the matcher proposes, four-eyes Present, recreate under L1.
        String bd = LocalDate.now(ZoneOffset.UTC).toString();
        byte[] raw = ("H|NGB|MX|NGB-STL-DRR-1|" + bd + "|1|" + OffsetDateTime.now(ZoneOffset.UTC).plusMinutes(1) + "|1.0|\n"
                + "D|1|POST|MXE" + L1 + "|NGBDRR000001||41.000|IQD|OPSETTLE01|NGB0012345678|" + bd + "|" + bd + "\n"
                + "T|1|1|41.000|0|0.000\n").getBytes(StandardCharsets.UTF_8);
        assertEquals(201, ingest.ingest(raw, "drr-1.csv", "m1",
                HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(raw))).status());
        recon.run();
        register.match(Instant.now());
        long e1 = jdbc.sql("SELECT entry_id FROM mx_lost_window WHERE listed_mx_txn_id = :id").param("id", L1).query(Long.class).single();
        assertEquals(409, runbook.recreate(e1, "ops.a", "ops.b").status());   // not Present yet
        int[] rec = jdbc.sql("SELECT record_file_id, record_no FROM mx_lost_window WHERE entry_id = :e").param("e", e1)
                .query((rs, i) -> new int[] {rs.getInt(1), rs.getInt(2)}).single();
        assertEquals(200, register.present(e1, "ops.a", "ops.b", (long) rec[0], rec[1]).status());
        assertEquals(200, runbook.recreate(e1, "ops.a", "ops.b").status());
        assertEquals(409, runbook.recreate(e1, "ops.a", "ops.b").status());   // row exists
        assertEquals("UNKNOWN", state(L1));
        assertEquals(DrRunbookService.EPOCH + 1, cv(L1));
        recon.run();                                                           // the waiting record is re-read
        assertEquals("SETTLED", state(L1));
        assertTrue(jdbc.sql("SELECT sequence FROM mx_webhook_delivery WHERE mx_txn_id = :id").param("id", L1)
                .query(Integer.class).single() >= DrRunbookService.EPOCH);

        // A row still held stays unclaimable even after resume.
        long e2 = jdbc.sql("SELECT entry_id FROM mx_lost_window WHERE listed_mx_txn_id = :id").param("id", L2).query(Long.class).single();
        AcceptOutcome p1 = pay("NEW-1", UUID.randomUUID());
        jdbc.sql("UPDATE mx_dr_hold SET hold_value = :v WHERE entry_id = :e AND kind = 'ROW'").param("v", p1.mxTxnId()).param("e", e2).update();
        assertEquals(200, runbook.resume("DR-1", "ops.a", "ops.b").status());
        assertEquals("NORMAL", jdbc.sql("SELECT mode FROM mx_dr_site").query(String.class).single());
        assertTrue(dispatch.claim(p1.mxTxnId(), null).claim().isEmpty());     // held row
        assertTrue(dispatch.claim(p0.mxTxnId(), null).claim().isPresent());   // dispatch active again
        assertEquals("DECLARE,EPOCH,FULL_MODE,RECREATE,RESUME", jdbc.sql(
                "SELECT string_agg(step, ',' ORDER BY id) FROM mx_dr_runbook WHERE step <> 'HOLD_ON_START'").query(String.class).single());
    }
}
