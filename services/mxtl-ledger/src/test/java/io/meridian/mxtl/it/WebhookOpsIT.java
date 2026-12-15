package io.meridian.mxtl.it;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.meridian.mxtl.domain.AcceptOutcome;
import io.meridian.mxtl.domain.DispatchOutcome;
import io.meridian.mxtl.domain.PaymentRequest;
import io.meridian.mxtl.repo.LedgerRepository;
import io.meridian.mxtl.service.AcceptService;
import io.meridian.mxtl.service.DispatchService;
import io.meridian.mxtl.webhook.WebhookService;
import java.util.Map;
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
 * M13 webhook operations on a real PostgreSQL: partner "not before" (CH-27 §5.1) parks a delivery without spending
 * retries and the sweep re-triggers it through payment.webhook-retry only; re-delivery marking (CH-36 TBL-CH36-09)
 * keeps the original event_id and sequence, journals operator and approver, and refuses a delivered webhook.
 */
@Testcontainers
@SpringBootTest(properties = {
        "spring.flyway.enabled=true",
        "mxtl.outbox.poll-interval=1h",
        "mxtl.saga.timer-interval=1h",
        "mxtl.recon.interval=1h",
        "mxtl.webhooks.not-before-min=10s",
        "mxtl.webhooks.not-before-max=1h"})
class WebhookOpsIT {

    @Container @ServiceConnection
    static PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:18-alpine");

    @Container @ServiceConnection
    static RabbitMQContainer rabbit = new RabbitMQContainer("rabbitmq:4-management-alpine");

    @Autowired AcceptService accept;
    @Autowired DispatchService dispatch;
    @Autowired WebhookService webhooks;
    @Autowired JdbcClient jdbc;

    private String completed() {
        AcceptOutcome a = accept.accept("orbit-pay", UUID.randomUUID(),
                new PaymentRequest("WH-" + UUID.randomUUID(), "1000", "IQD", "NGB0012345678", "TRANSFER"), null);
        LedgerRepository.Claim c = dispatch.claim(a.mxTxnId(), null).claim().orElseThrow();
        assertEquals(DispatchService.Result.APPLIED, dispatch.recordOutcome(a.mxTxnId(), c.claimVersion(),
                DispatchOutcome.COMPLETED, "NGB-" + UUID.randomUUID().toString().substring(0, 8), Map.of(), null));
        return a.mxTxnId();
    }

    private String col(String id, String col) {
        return jdbc.sql("SELECT CAST(" + col + " AS text) FROM mx_webhook_delivery WHERE mx_txn_id = :id").param("id", id)
                .query(String.class).optional().orElse(null);
    }

    private int retryTriggers(String id, String reason) {
        return jdbc.sql("""
                SELECT count(*) FROM mx_outbox WHERE aggregate_id = :id AND routing_key = 'payment.webhook-retry'
                   AND payload->>'reason' = :r""").param("id", id).param("r", reason).query(Integer.class).single();
    }

    private int journal(String id, String type) {
        return jdbc.sql("SELECT count(*) FROM mx_journal WHERE mx_txn_id = :id AND entry_type = :t")
                .param("id", id).param("t", type).query(Integer.class).single();
    }

    @Test
    void notBeforeParksWithoutSpendingRetriesAndSweepReleases() {
        String id = completed();
        assertEquals("PENDING", col(id, "status"));
        assertEquals(422, webhooks.notBefore(id, "5", "503", null).status());          // short: normal retry
        assertEquals(422, webhooks.notBefore(id, "later", "503", null).status());
        assertEquals(404, webhooks.notBefore("01NOPE", "60", "503", null).status());
        assertNull(col(id, "not_before"));

        assertEquals(204, webhooks.notBefore(id, "30", "503", null).status());
        double secs = jdbc.sql("SELECT extract(epoch FROM not_before - now()) FROM mx_webhook_delivery WHERE mx_txn_id = :id")
                .param("id", id).query(Double.class).single();
        assertTrue(secs > 25 && secs <= 30, "not_before in " + secs + " s");
        assertEquals("PENDING", col(id, "status"));
        assertEquals("not-before", col(id, "last_reason"));
        assertNull(col(id, "delivering_until"));                                       // lease released
        assertEquals(1, journal(id, "WEBHOOK_NOT_BEFORE"));
        assertTrue(webhooks.render(id) instanceof WebhookService.Busy);                // a stray trigger waits

        assertEquals(0, retryTriggers(id, "not-before"));
        jdbc.sql("UPDATE mx_webhook_delivery SET not_before = now() - interval '1 second' WHERE mx_txn_id = :id")
                .param("id", id).update();
        assertTrue(webhooks.releaseNotBefore() >= 1);
        assertNull(col(id, "not_before"));
        assertEquals(1, retryTriggers(id, "not-before"));
        webhooks.releaseNotBefore();
        assertEquals(1, retryTriggers(id, "not-before"));                              // released once

        String capped = completed();
        assertEquals(204, webhooks.notBefore(capped, "86400", "429", null).status());
        double c = jdbc.sql("SELECT extract(epoch FROM not_before - now()) FROM mx_webhook_delivery WHERE mx_txn_id = :id")
                .param("id", capped).query(Double.class).single();
        assertTrue(c <= 3600 && c > 3500, "capped at not-before-max, got " + c);
    }

    @Test
    void redeliveryKeepsEventIdAndSequence() {
        String id = completed();
        String ev = col(id, "event_id");
        String seq = col(id, "sequence");
        assertTrue(webhooks.undeliverable(id, ev, "POST", "503", "retries-exhausted", null));
        assertEquals("UNDELIVERABLE", col(id, "status"));

        int before = retryTriggers(id, "redelivery");
        assertEquals(204, webhooks.redeliver(id, "ops.a", "ops.b", null).status());
        assertEquals("PENDING", col(id, "status"));
        assertEquals(ev, col(id, "event_id"));
        assertEquals(seq, col(id, "sequence"));
        assertEquals(before + 1, retryTriggers(id, "redelivery"));
        Map<String, Object> j = jdbc.sql("""
                SELECT evidence->>'event_id' AS e, evidence->>'sequence' AS s, evidence->>'operator' AS o,
                       evidence->>'approver' AS a, evidence->>'status' AS st
                  FROM mx_journal WHERE mx_txn_id = :id AND entry_type = 'WEBHOOK_REDELIVERY_MARKED' ORDER BY id DESC LIMIT 1""")
                .param("id", id).query().singleRow();
        assertEquals(ev, j.get("e"));
        assertEquals(seq, j.get("s"));
        assertEquals("ops.a", j.get("o"));
        assertEquals("ops.b", j.get("a"));
        assertEquals("UNDELIVERABLE", j.get("st"));
        assertEquals(0, jdbc.sql("""
                SELECT count(*) FROM mx_outbox WHERE aggregate_id = :id AND routing_key NOT IN
                  ('payment.received', 'payment.dispatch', 'payment.final', 'payment.webhook-retry')""")
                .param("id", id).query(Integer.class).single());                         // webhook-dispatch triggers only

        assertTrue(webhooks.delivered(id, ev, Integer.parseInt(seq), null));
        WebhookService.Parked again = webhooks.redeliver(id, "ops.a", "ops.b", null);
        assertEquals(409, again.status());
        assertEquals("already-delivered", again.problem());
        assertEquals(404, webhooks.redeliver("01NOPE", "ops.a", "ops.b", null).status());
    }
}
