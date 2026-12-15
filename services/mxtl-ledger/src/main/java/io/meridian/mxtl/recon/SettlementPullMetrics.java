package io.meridian.mxtl.recon;

import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.Gauge;
import io.micrometer.core.instrument.MeterRegistry;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.regex.Pattern;
import org.springframework.stereotype.Component;

/**
 * Alert-ready metrics for MI's settlement pull (CH-40 D-CH40-1, CH-50 RC-01). MI's fault sequence reports each fault
 * with the File connector error code; a successful listing (MI asks for the next file) resets the streak.
 * <ul>
 *   <li>{@code mx_settlement_pull_faults_total{code, phase}}: 700110 FILE:POOL_BUSY means a stalled server holds the
 *       connector pool (lab finding F22): restart MI after fixing the server; 700101 transport; 700109 breaker open</li>
 *   <li>{@code mx_settlement_pull_consecutive_faults}: runs since the last successful listing</li>
 * </ul>
 */
@Component
public class SettlementPullMetrics {

    private static final Pattern CODE = Pattern.compile("^[0-9]{3,8}$");
    private static final Pattern PHASE = Pattern.compile("^[A-Z_]{1,20}$");

    private final MeterRegistry registry;
    private final AtomicInteger consecutive = new AtomicInteger();

    public SettlementPullMetrics(MeterRegistry registry) {
        this.registry = registry;
        Gauge.builder("mx_settlement_pull_consecutive_faults", consecutive, AtomicInteger::get)
                .description("Settlement pull runs that faulted since the last successful listing").register(registry);
    }

    /** Label values are bounded (digits; upper-case phase), so a bad report cannot explode the series count. */
    public void fault(String code, String phase) {
        String c = code != null && CODE.matcher(code).matches() ? code : "other";
        String p = phase != null && PHASE.matcher(phase).matches() ? phase : "OTHER";
        Counter.builder("mx_settlement_pull_faults").description("Settlement pull faults reported by MI")
                .tag("code", c).tag("phase", p).register(registry).increment();
        consecutive.incrementAndGet();
    }

    public void listed() {
        consecutive.set(0);
    }

    public int consecutive() {
        return consecutive.get();
    }
}
