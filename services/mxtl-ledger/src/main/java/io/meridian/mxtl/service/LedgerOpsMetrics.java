package io.meridian.mxtl.service;

import io.micrometer.core.instrument.Gauge;
import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.MultiGauge;
import io.micrometer.core.instrument.Tags;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicLong;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/**
 * Ledger gauges for alerts and the operator dashboards (P-015, M25), replacing the SQL exporter (never deployed, and
 * PostgreSQL admits only MXTL): read from the ledger every refresh by every replica, so alerts aggregate with max().
 * Names and labels are the exporter's, except {@code mx_webhook_undeliverable} (a count, so not "_total"):
 * <ul>
 *   <li>mx_unknown_oldest_age_seconds, mx_received_oldest_age_seconds, mx_outbox_unpublished_oldest_age_seconds,
 *       mx_webhook_undelivered_oldest_age_seconds (0 when none);</li>
 *   <li>mx_transactions_by_state{state}, mx_webhook_undeliverable;</li>
 *   <li>mx_recon_breaks_open{status,break_type} (not CLOSED), mx_recon_breaks_overdue{owner} (not CLOSED/TIMING, past
 *       due);</li>
 *   <li>mx_dr_site_mode{mode} (1 for the current mode: NORMAL or DR_HOLD), mx_dr_held_entries (register holds HELD).</li>
 * </ul>
 * Aggregates only: no payment reference, account or amount leaves the ledger this way.
 */
@Component
public class LedgerOpsMetrics {

    private final JdbcClient jdbc;
    private final AtomicLong unknownOldest = new AtomicLong();
    private final AtomicLong receivedOldest = new AtomicLong();
    private final AtomicLong outboxOldest = new AtomicLong();
    private final AtomicLong webhookOldest = new AtomicLong();
    private final AtomicLong undeliverable = new AtomicLong();
    private final AtomicLong drHeld = new AtomicLong();
    private final MultiGauge byState;
    private final MultiGauge breaksOpen;
    private final MultiGauge breaksOverdue;
    private final MultiGauge drMode;

    public LedgerOpsMetrics(JdbcClient jdbc, MeterRegistry registry) {
        this.jdbc = jdbc;
        gauge(registry, "mx_unknown_oldest_age_seconds", unknownOldest, "Age of the oldest UNKNOWN payment");
        gauge(registry, "mx_received_oldest_age_seconds", receivedOldest, "Age of the oldest RECEIVED payment");
        gauge(registry, "mx_outbox_unpublished_oldest_age_seconds", outboxOldest, "Age of the oldest unpublished outbox row");
        gauge(registry, "mx_webhook_undelivered_oldest_age_seconds", webhookOldest, "Age of the oldest PENDING webhook delivery");
        gauge(registry, "mx_webhook_undeliverable", undeliverable, "Webhook deliveries recorded UNDELIVERABLE");
        gauge(registry, "mx_dr_held_entries", drHeld, "DR lost-window register holds still HELD");
        byState = MultiGauge.builder("mx_transactions_by_state").description("Payments per state").register(registry);
        breaksOpen = MultiGauge.builder("mx_recon_breaks_open")
                .description("Settlement breaks not CLOSED, by status and type").register(registry);
        breaksOverdue = MultiGauge.builder("mx_recon_breaks_overdue")
                .description("Open settlement breaks past their due time, by owner (reconciliation-p1 = P1)").register(registry);
        drMode = MultiGauge.builder("mx_dr_site_mode").description("1 for the site's current mode (NORMAL or DR_HOLD)").register(registry);
    }

    private static void gauge(MeterRegistry r, String name, AtomicLong v, String help) {
        Gauge.builder(name, v, AtomicLong::get).description(help).register(r);
    }

    @Scheduled(fixedDelayString = "${mxtl.metrics.ledger-refresh-ms:15000}", initialDelayString = "${mxtl.metrics.ledger-refresh-ms:15000}")
    public void refresh() {
        Map<String, Object> r = jdbc.sql("""
                SELECT (SELECT COALESCE(EXTRACT(EPOCH FROM now() - min(unknown_since)), 0) FROM mx_transaction WHERE state = 'UNKNOWN') AS unknown_age,
                       (SELECT COALESCE(EXTRACT(EPOCH FROM now() - min(updated_at)), 0) FROM mx_transaction WHERE state = 'RECEIVED') AS received_age,
                       (SELECT COALESCE(EXTRACT(EPOCH FROM now() - min(created_at)), 0) FROM mx_outbox WHERE published_at IS NULL) AS outbox_age,
                       (SELECT COALESCE(EXTRACT(EPOCH FROM now() - min(updated_at)), 0) FROM mx_webhook_delivery WHERE status = 'PENDING') AS webhook_age,
                       (SELECT count(*) FROM mx_webhook_delivery WHERE status = 'UNDELIVERABLE') AS undeliverable,
                       (SELECT count(*) FROM mx_dr_hold WHERE status = 'HELD') AS dr_held,
                       (SELECT mode FROM mx_dr_site WHERE id = 1) AS dr_mode""").query().singleRow();
        unknownOldest.set(num(r.get("unknown_age")));
        receivedOldest.set(num(r.get("received_age")));
        outboxOldest.set(num(r.get("outbox_age")));
        webhookOldest.set(num(r.get("webhook_age")));
        undeliverable.set(num(r.get("undeliverable")));
        drHeld.set(num(r.get("dr_held")));
        String mode = r.get("dr_mode") == null ? "NORMAL" : r.get("dr_mode").toString();
        drMode.register(List.of(MultiGauge.Row.of(Tags.of("mode", "NORMAL"), "NORMAL".equals(mode) ? 1 : 0),
                MultiGauge.Row.of(Tags.of("mode", "DR_HOLD"), "DR_HOLD".equals(mode) ? 1 : 0)), true);
        byState.register(jdbc.sql("SELECT state, count(*) AS n FROM mx_transaction GROUP BY state").query()
                .listOfRows().stream().map(x -> MultiGauge.Row.of(Tags.of("state", x.get("state").toString()), num(x.get("n"))))
                .toList(), true);
        breaksOpen.register(jdbc.sql("""
                SELECT status, break_type, count(*) AS n FROM mx_recon_break WHERE status <> 'CLOSED' GROUP BY status, break_type""")
                .query().listOfRows().stream()
                .map(x -> MultiGauge.Row.of(Tags.of("status", x.get("status").toString(), "break_type", x.get("break_type").toString()),
                        num(x.get("n")))).toList(), true);
        breaksOverdue.register(jdbc.sql("""
                SELECT owner, count(*) AS n FROM mx_recon_break
                 WHERE status NOT IN ('CLOSED', 'TIMING') AND due_at < now() GROUP BY owner""")
                .query().listOfRows().stream()
                .map(x -> MultiGauge.Row.of(Tags.of("owner", String.valueOf(x.get("owner"))), num(x.get("n")))).toList(), true);
    }

    private static long num(Object o) {
        return o == null ? 0 : Math.round(((Number) o).doubleValue());
    }
}
