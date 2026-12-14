package io.meridian.mxtl.config;

import java.time.Duration;
import org.springframework.boot.context.properties.ConfigurationProperties;

@ConfigurationProperties(prefix = "mxtl")
public record MxtlProperties(Accept accept, Idempotency idempotency, Outbox outbox, Inquiry inquiry, Redrive redrive,
                             Dispatch dispatch, Webhooks webhooks) {

    public record Accept(Duration lockTimeout, Duration statementTimeout) {}

    public record Idempotency(Duration retention, int cleanupBatch) {}

    public record Outbox(String exchange, Duration pollInterval, int batchSize, Duration confirmTimeout) {}

    public record Inquiry(Duration firstDelay, Duration backoffMax, Duration lease, Duration finalityWindow) {}

    public record Dispatch(int maxNotSentRetries) {}

    /**
     * targets: client_id -> registered HTTPS URL (only registered URLs are ever posted to: SSRF guard,
     * CH-12 §7); defaultTarget is for labs only and empty in production.
     */
    public record Webhooks(String signerUrl, Duration signerTimeout, Duration lease, String defaultTarget,
                           java.util.Map<String, String> targets) {}

    public record Redrive(Duration receivedOlderThan, Duration submittingDeadline) {}
}
