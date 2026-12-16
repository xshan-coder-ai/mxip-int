package io.meridian.mxtl.it;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.meridian.mxtl.service.LedgerOpsMetrics;
import io.micrometer.core.instrument.MeterRegistry;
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
 * P-015 (M25): the ledger gauges that replace the SQL exporter follow the ledger: oldest UNKNOWN, open and overdue
 * breaks by label, DR site mode and held register entries, undeliverable webhooks. Timers off; refreshed by hand.
 */
@Testcontainers
@SpringBootTest(properties = {
        "spring.flyway.enabled=true",
        "mxtl.outbox.poll-interval=1h",
        "mxtl.saga.timer-interval=1h",
        "mxtl.recon.interval=1h",
        "mxtl.metrics.ledger-refresh-ms=3600000",
        "mxtl.redrive.quick-initial-ms=3600000"})
class LedgerOpsMetricsIT {

    @Container @ServiceConnection
    static PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:18-alpine");

    @Container @ServiceConnection
    static RabbitMQContainer rabbit = new RabbitMQContainer("rabbitmq:4-management-alpine");

    @Autowired LedgerOpsMetrics metrics;
    @Autowired MeterRegistry registry;
    @Autowired JdbcClient jdbc;

    private double gauge(String name, String... tags) {
        return registry.get(name).tags(tags).gauge().value();
    }

    private void brk(String type, String owner, String status, String due) {
        jdbc.sql("INSERT INTO mx_recon_break (break_key, break_type, owner, due_at, status) VALUES (:k, :t, :o, now() + CAST(:d AS interval), :s)")
                .param("k", "M25-" + UUID.randomUUID()).param("t", type).param("o", owner).param("d", due).param("s", status).update();
    }

    @Test
    void gaugesFollowTheLedger() {
        metrics.refresh();
        assertEquals(1.0, gauge("mx_dr_site_mode", "mode", "NORMAL"));
        assertEquals(0.0, gauge("mx_dr_site_mode", "mode", "DR_HOLD"));
        assertEquals(0.0, gauge("mx_dr_held_entries"));
        assertEquals(0.0, gauge("mx_unknown_oldest_age_seconds"));

        brk("LOST_WINDOW", "reconciliation-p1", "OPEN", "-1 hour");      // overdue P1
        brk("LOST_WINDOW", "reconciliation-p1", "OPEN", "1 hour");       // open, not due
        brk("UNMATCHED_BANK_RECORD", "reconciliation", "OPEN", "-1 hour");
        jdbc.sql("INSERT INTO mx_dr_declaration (declaration_id, source, operator, approver) VALUES ('D-M25', 'ORBIT_PAY_LIST', 'ops.a', 'ops.b')").update();
        long entry = jdbc.sql("""
                INSERT INTO mx_lost_window (declaration_id, client_id, op_payment_ref, amount_minor, currency, creditor_account, accepted_at)
                VALUES ('D-M25', 'orbit-pay', 'M25-REF', 1000, 'IQD', 'NGB0012345678', now()) RETURNING entry_id""").query(Long.class).single();
        jdbc.sql("INSERT INTO mx_dr_hold (entry_id, kind, hold_value) VALUES (:e, 'REF', 'M25-REF'), (:e, 'KEY', 'k-m25')").param("e", entry).update();
        jdbc.sql("UPDATE mx_dr_site SET mode = 'DR_HOLD', held_at = now() WHERE id = 1").update();
        metrics.refresh();

        assertEquals(2.0, gauge("mx_recon_breaks_open", "status", "OPEN", "break_type", "LOST_WINDOW"));
        assertEquals(1.0, gauge("mx_recon_breaks_open", "status", "OPEN", "break_type", "UNMATCHED_BANK_RECORD"));
        assertEquals(1.0, gauge("mx_recon_breaks_overdue", "owner", "reconciliation-p1"));
        assertEquals(1.0, gauge("mx_recon_breaks_overdue", "owner", "reconciliation"));
        assertEquals(2.0, gauge("mx_dr_held_entries"));
        assertEquals(1.0, gauge("mx_dr_site_mode", "mode", "DR_HOLD"));
        assertEquals(0.0, gauge("mx_dr_site_mode", "mode", "NORMAL"));

        jdbc.sql("UPDATE mx_recon_break SET status = 'CLOSED', closed_at = now(), operator = 'ops.a', approver = 'ops.b' WHERE break_type = 'UNMATCHED_BANK_RECORD'").update();
        jdbc.sql("UPDATE mx_dr_site SET mode = 'NORMAL' WHERE id = 1").update();
        metrics.refresh();
        assertTrue(registry.find("mx_recon_breaks_open").tags("break_type", "UNMATCHED_BANK_RECORD").gauge() == null,
                "a label set with no rows left is removed");
        assertTrue(registry.find("mx_recon_breaks_overdue").tags("owner", "reconciliation").gauge() == null);
        assertEquals(1.0, gauge("mx_dr_site_mode", "mode", "NORMAL"));
    }
}
