package io.meridian.mxtl.service;

import io.meridian.mxtl.config.MxtlProperties;
import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.Gauge;
import io.micrometer.core.instrument.MeterRegistry;
import java.time.Duration;
import java.util.Map;
import java.util.concurrent.atomic.AtomicLong;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/**
 * Dispatch-path metrics (M22, alerts in deploy/observability/alerts.yml group mxip-dispatch). Counters move when the
 * quick re-drive replaces a lost trigger; gauges are read from the ledger by one query each refresh (every replica
 * reads the same rows, so alerts aggregate with max()):
 * <ul>
 *   <li>mx_dispatch_gate_waiting / _oldest_age_seconds: RECEIVED payments refused by the gate, waiting in line;</li>
 *   <li>mx_dispatch_in_flight: SUBMITTING claims younger than the in-flight window (what the gate counts);</li>
 *   <li>mx_dispatch_submitting_stale / mx_dispatch_submitting_oldest_age_seconds: claims older than the window (no
 *       outcome: MI or NGB lost the call; they go UNKNOWN at the dispatch deadline);</li>
 *   <li>mx_dispatch_received_oldest_age_seconds: oldest dispatchable RECEIVED (not flagged, not DR-held).</li>
 * </ul>
 */
@Component
public class DispatchPathMetrics {

    private final JdbcClient jdbc;
    private final MxtlProperties props;
    private final Counter redrivePayments;
    private final Counter redriveWebhooks;
    private final Counter gatePumped;
    private final AtomicLong gateWaiting = new AtomicLong();
    private final AtomicLong gateWaitingOldest = new AtomicLong();
    private final AtomicLong inFlight = new AtomicLong();
    private final AtomicLong submittingStale = new AtomicLong();
    private final AtomicLong submittingOldest = new AtomicLong();
    private final AtomicLong receivedOldest = new AtomicLong();

    public DispatchPathMetrics(JdbcClient jdbc, MxtlProperties props, MeterRegistry registry) {
        this.jdbc = jdbc;
        this.props = props;
        this.redrivePayments = Counter.builder("mx_redrive_quick_total").tag("kind", "payment")
                .description("Lost dispatch triggers replaced by the quick re-drive (M21)").register(registry);
        this.redriveWebhooks = Counter.builder("mx_redrive_quick_total").tag("kind", "webhook")
                .description("Lost webhook triggers replaced by the quick re-drive (M21)").register(registry);
        this.gatePumped = Counter.builder("mx_dispatch_gate_pumped_total")
                .description("Waiting payments triggered by a freed dispatch-gate slot").register(registry);
        gauge(registry, "mx_dispatch_gate_waiting", gateWaiting, "Payments refused by the dispatch gate, waiting in line");
        gauge(registry, "mx_dispatch_gate_waiting_oldest_age_seconds", gateWaitingOldest, "Longest wait in the dispatch-gate line");
        gauge(registry, "mx_dispatch_in_flight", inFlight, "SUBMITTING claims younger than the in-flight window");
        gauge(registry, "mx_dispatch_submitting_stale", submittingStale, "SUBMITTING claims older than the in-flight window");
        gauge(registry, "mx_dispatch_submitting_oldest_age_seconds", submittingOldest, "Age of the oldest SUBMITTING claim");
        gauge(registry, "mx_dispatch_received_oldest_age_seconds", receivedOldest, "Age of the oldest dispatchable RECEIVED payment");
    }

    private static void gauge(MeterRegistry r, String name, AtomicLong v, String help) {
        Gauge.builder(name, v, AtomicLong::get).description(help).register(r);
    }

    public void redrivenPayments(int n) {
        if (n > 0) redrivePayments.increment(n);
    }

    public void redrivenWebhooks(int n) {
        if (n > 0) redriveWebhooks.increment(n);
    }

    public void gatePumped(int n) {
        if (n > 0) gatePumped.increment(n);
    }

    @Scheduled(fixedDelayString = "${mxtl.metrics.dispatch-refresh-ms:10000}", initialDelayString = "${mxtl.metrics.dispatch-refresh-ms:10000}")
    public void refresh() {
        Duration w = props.dispatch().inFlightWindow() == null ? Duration.ofSeconds(30) : props.dispatch().inFlightWindow();
        Map<String, Object> r = jdbc.sql("""
                SELECT count(*) FILTER (WHERE t.state = 'RECEIVED' AND t.gate_waiting_since IS NOT NULL) AS waiting,
                       COALESCE(EXTRACT(EPOCH FROM now() - min(t.gate_waiting_since) FILTER (WHERE t.state = 'RECEIVED')), 0) AS waiting_age,
                       count(*) FILTER (WHERE t.state = 'SUBMITTING' AND t.updated_at > now() - CAST(:w AS interval)) AS in_flight,
                       count(*) FILTER (WHERE t.state = 'SUBMITTING' AND t.updated_at <= now() - CAST(:w AS interval)) AS stale,
                       COALESCE(EXTRACT(EPOCH FROM now() - min(t.updated_at) FILTER (WHERE t.state = 'SUBMITTING')), 0) AS submitting_age,
                       COALESCE(EXTRACT(EPOCH FROM now() - min(t.updated_at) FILTER (
                           WHERE t.state = 'RECEIVED' AND t.flagged IS NULL
                             AND NOT EXISTS (SELECT 1 FROM mx_dr_hold h
                                              WHERE h.kind = 'ROW' AND h.hold_value = t.mx_txn_id AND h.status = 'HELD'))), 0)
                           * (CASE WHEN EXISTS (SELECT 1 FROM mx_dr_site s WHERE s.mode = 'DR_HOLD') THEN 0 ELSE 1 END) AS received_age
                  FROM mx_transaction t
                 WHERE t.state IN ('RECEIVED', 'SUBMITTING')""")
                .param("w", w.toMillis() + " milliseconds").query().singleRow();
        gateWaiting.set(num(r.get("waiting")));
        gateWaitingOldest.set(num(r.get("waiting_age")));
        inFlight.set(num(r.get("in_flight")));
        submittingStale.set(num(r.get("stale")));
        submittingOldest.set(num(r.get("submitting_age")));
        receivedOldest.set(num(r.get("received_age")));
    }

    private static long num(Object o) {
        return o == null ? 0 : Math.round(((Number) o).doubleValue());
    }
}
