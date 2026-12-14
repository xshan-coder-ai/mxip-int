package io.meridian.mxtl.config;

import java.time.Duration;
import org.springframework.boot.context.properties.ConfigurationProperties;

@ConfigurationProperties(prefix = "mxtl")
public record MxtlProperties(Accept accept, Idempotency idempotency, Outbox outbox, Inquiry inquiry, Redrive redrive,
                             Dispatch dispatch) {

    public record Accept(Duration lockTimeout, Duration statementTimeout) {}

    public record Idempotency(Duration retention, int cleanupBatch) {}

    public record Outbox(String exchange, Duration pollInterval, int batchSize, Duration confirmTimeout) {}

    public record Inquiry(Duration firstDelay, Duration backoffMax, Duration lease, Duration finalityWindow) {}

    public record Dispatch(int maxNotSentRetries) {}

    public record Redrive(Duration receivedOlderThan, Duration submittingDeadline) {}
}
