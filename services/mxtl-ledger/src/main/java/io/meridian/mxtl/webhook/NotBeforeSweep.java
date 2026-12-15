package io.meridian.mxtl.webhook;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/** Every 5 s: deliveries whose partner "not before" passed get their webhook-dispatch trigger (one transaction). */
@Component
public class NotBeforeSweep {

    private static final Logger log = LoggerFactory.getLogger(NotBeforeSweep.class);
    private final WebhookService webhooks;

    public NotBeforeSweep(WebhookService webhooks) {
        this.webhooks = webhooks;
    }

    @Scheduled(fixedDelay = 5_000, initialDelay = 15_000)
    public void sweep() {
        try {
            int n = webhooks.releaseNotBefore();
            if (n > 0) log.info("{} webhook deliveries released after their partner's not-before", n);
        } catch (RuntimeException e) {
            log.warn("not-before sweep failed; next run retries: {}", e.toString());
        }
    }
}
