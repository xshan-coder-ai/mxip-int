package io.meridian.mxtl.webhook;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.time.ZoneOffset;
import java.time.ZonedDateTime;
import java.time.format.DateTimeFormatter;
import org.junit.jupiter.api.Test;

/** CH-27 §5.1: Retry-After as delay-seconds or HTTP-date (RFC 9110 §10.2.3). */
class RetryAfterTest {

    @Test
    void secondsAndHttpDate() {
        assertEquals(120L, WebhookService.retryAfterSeconds("120"));
        assertEquals(0L, WebhookService.retryAfterSeconds(" 0 "));
        String in90 = ZonedDateTime.now(ZoneOffset.UTC).plusSeconds(90).format(DateTimeFormatter.RFC_1123_DATE_TIME);
        long s = WebhookService.retryAfterSeconds(in90);
        assertTrue(s >= 85 && s <= 90, "got " + s);
        String past = ZonedDateTime.now(ZoneOffset.UTC).minusHours(1).format(DateTimeFormatter.RFC_1123_DATE_TIME);
        assertEquals(0L, WebhookService.retryAfterSeconds(past));
        assertNull(WebhookService.retryAfterSeconds(null));
        assertNull(WebhookService.retryAfterSeconds("soon"));
        assertNull(WebhookService.retryAfterSeconds("-5"));
    }
}
