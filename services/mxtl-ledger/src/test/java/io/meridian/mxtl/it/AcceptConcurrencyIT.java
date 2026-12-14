package io.meridian.mxtl.it;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.meridian.mxtl.domain.AcceptOutcome;
import io.meridian.mxtl.domain.DispatchOutcome;
import io.meridian.mxtl.domain.PaymentRequest;
import io.meridian.mxtl.repo.LedgerRepository;
import io.meridian.mxtl.service.AcceptService;
import io.meridian.mxtl.service.DispatchService;
import io.meridian.mxtl.webhook.WebhookService;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.testcontainers.service.connection.ServiceConnection;
import org.springframework.dao.PessimisticLockingFailureException;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.postgresql.PostgreSQLContainer;
import org.testcontainers.rabbitmq.RabbitMQContainer;

/**
 * T37-01..T37-05 on a real PostgreSQL: one transaction per key and per active reference under
 * parallel bursts; byte-identical replays; key reuse with another body refused.
 */
@Testcontainers
@SpringBootTest(properties = {
        "spring.flyway.enabled=true",          // migrations through the container's connection details
        "mxtl.outbox.poll-interval=1h"})
class AcceptConcurrencyIT {

    @Container @ServiceConnection
    static PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:18-alpine");

    @Container @ServiceConnection
    static RabbitMQContainer rabbit = new RabbitMQContainer("rabbitmq:4-management-alpine");

    @Autowired AcceptService accept;
    @Autowired DispatchService dispatch;
    @Autowired LedgerRepository repo;
    @Autowired JdbcClient jdbc;
    @Autowired WebhookService webhooks;

    private static PaymentRequest req(String ref, String amount) {
        return new PaymentRequest(ref, amount, "IQD", "NGB0012345678", "TRANSFER");
    }

    @Test
    void parallelSameKeyCreatesExactlyOnePayment() throws Exception {
        UUID key = UUID.randomUUID();
        PaymentRequest r = req("OP-" + key, "250000");
        int n = 16;                      // below the Hikari pool (20) so waits are lock waits, not pool waits
        ExecutorService pool = Executors.newFixedThreadPool(n);
        CountDownLatch start = new CountDownLatch(1);
        List<Future<AcceptOutcome>> futures = new ArrayList<>();
        for (int i = 0; i < n; i++) {
            futures.add(pool.submit(() -> { start.await(); return accept.accept("client-a", key, r, "corr"); }));
        }
        start.countDown();
        List<AcceptOutcome> ok = new ArrayList<>();
        int inFlight = 0;
        for (Future<AcceptOutcome> f : futures) {
            try {
                ok.add(f.get());
            } catch (java.util.concurrent.ExecutionException e) {
                assertTrue(e.getCause() instanceof PessimisticLockingFailureException, e.getCause().toString());
                inFlight++;
            }
        }
        pool.shutdown();
        assertEquals(n, ok.size() + inFlight);
        AcceptOutcome first = ok.getFirst();
        for (AcceptOutcome o : ok) {
            assertEquals(202, o.status());
            assertArrayEquals(first.body(), o.body(), "replays must be byte-identical");
            assertEquals(first.mxTxnId(), o.mxTxnId());
        }
        assertEquals(1, jdbc.sql("SELECT count(*) FROM mx_transaction WHERE op_payment_ref = :r")
                .param("r", r.opPaymentRef()).query(Integer.class).single());
        assertEquals(1, jdbc.sql("SELECT count(*) FROM mx_outbox WHERE aggregate_id = :id")
                .param("id", first.mxTxnId()).query(Integer.class).single());
    }

    @Test
    void sameKeyDifferentBodyIsRefusedAndNotStored() {
        UUID key = UUID.randomUUID();
        assertEquals(202, accept.accept("client-a", key, req("OP-X-" + key, "100"), null).status());
        AcceptOutcome reused = accept.accept("client-a", key, req("OP-X-" + key, "101"), null);
        assertEquals(422, reused.status());
        assertTrue(new String(reused.body()).contains("idempotency-key-reused"));
    }

    @Test
    void keysAreScopedPerClient() {
        UUID key = UUID.randomUUID();
        AcceptOutcome a = accept.accept("client-a", key, req("OP-A-" + key, "100"), null);
        AcceptOutcome b = accept.accept("client-b", key, req("OP-B-" + key, "100"), null);
        assertTrue(!a.mxTxnId().equals(b.mxTxnId()) && !b.replayed());
    }

    @Test
    void sameReferenceWithNewKeyIsADuplicate() {
        String ref = "OP-REF-" + UUID.randomUUID();
        accept.accept("client-a", UUID.randomUUID(), req(ref, "100"), null);
        assertThrows(AcceptService.DuplicateReferenceException.class,
                () -> accept.accept("client-a", UUID.randomUUID(), req(ref, "100"), null));
    }

    @Test
    void moneyViolationIsStoredAs422AndReplayed() {
        UUID key = UUID.randomUUID();
        AcceptOutcome first = accept.accept("client-a", key, req("OP-M-" + key, "10.5"), null);
        AcceptOutcome again = accept.accept("client-a", key, req("OP-M-" + key, "10.5"), null);
        assertEquals(422, first.status());
        assertTrue(again.replayed());
        assertArrayEquals(first.body(), again.body());
    }

    @Test
    void staleClaimCannotOverwriteAndTimeoutBecomesUnknown() {
        UUID key = UUID.randomUUID();
        String id = accept.accept("client-a", key, req("OP-D-" + key, "100"), null).mxTxnId();
        LedgerRepository.Claim c = dispatch.claim(id, null).claim().orElseThrow();
        assertTrue(dispatch.claim(id, null).claim().isEmpty(), "second consumer must not claim");
        assertEquals(DispatchService.Result.APPLIED,
                dispatch.recordOutcome(id, c.claimVersion(), DispatchOutcome.AMBIGUOUS, null, null, null));
        assertEquals(DispatchService.Result.STALE,
                dispatch.recordOutcome(id, c.claimVersion(), DispatchOutcome.COMPLETED, "NGB-1", null, null));
        assertEquals("UNKNOWN", jdbc.sql("SELECT state FROM mx_transaction WHERE mx_txn_id = :id")
                .param("id", id).query(String.class).single());
    }

    @Test
    void notSentReturnsToReceivedAndSchedulesOneRetry() {
        UUID key = UUID.randomUUID();
        String id = accept.accept("client-a", key, req("OP-N-" + key, "100"), null).mxTxnId();
        LedgerRepository.Claim c = dispatch.claim(id, null).claim().orElseThrow();
        assertEquals(DispatchService.Result.APPLIED,
                dispatch.recordOutcome(id, c.claimVersion(), DispatchOutcome.NOT_SENT, null, null, null));
        assertEquals("RECEIVED", jdbc.sql("SELECT state FROM mx_transaction WHERE mx_txn_id = :id")
                .param("id", id).query(String.class).single());
        assertEquals(1, jdbc.sql("SELECT count(*) FROM mx_outbox WHERE aggregate_id = :id AND routing_key = 'payment.retry'")
                .param("id", id).query(Integer.class).single());
        // The same e2e_id is reused on the next claim (D-025): no new identity for a retry.
        assertEquals(c.e2eId(), dispatch.claim(id, null).claim().orElseThrow().e2eId());
    }

    @Test
    void finalStateCreatesWebhookDeliveryAndDeliveryIsNotOverwritten() {
        UUID key = UUID.randomUUID();
        String id = accept.accept("client-a", key, req("OP-W-" + key, "100"), null).mxTxnId();
        assertTrue(webhooks.render(id) instanceof WebhookService.NotFound, "no webhook before a final state");
        LedgerRepository.Claim c = dispatch.claim(id, null).claim().orElseThrow();
        dispatch.recordOutcome(id, c.claimVersion(), DispatchOutcome.COMPLETED, "NGB-77", null, null);
        // Delivery row written in the same transaction as the final state, with the event's outbox id.
        String eventId = jdbc.sql("SELECT event_id FROM mx_webhook_delivery WHERE mx_txn_id = :id AND sequence = 1 AND status = 'PENDING'")
                .param("id", id).query(String.class).single();
        Long outboxId = jdbc.sql("SELECT id FROM mx_outbox WHERE aggregate_id = :id AND routing_key = 'payment.final'")
                .param("id", id).query(Long.class).single();
        assertEquals("evt-" + outboxId, eventId);
        assertTrue(webhooks.delivered(id, eventId, 1, null));
        assertTrue(webhooks.render(id) instanceof WebhookService.AlreadyDelivered, "render after delivery is 204");
        // A late "undeliverable" (e.g. after RECORD retries) must not overwrite the delivery.
        assertTrue(webhooks.undeliverable(id, eventId, "EXHAUSTED", "retries-exhausted", "cap", null));
        assertEquals("DELIVERED", jdbc.sql("SELECT status FROM mx_webhook_delivery WHERE mx_txn_id = :id")
                .param("id", id).query(String.class).single());
        assertEquals(1, jdbc.sql("SELECT count(*) FROM mx_journal WHERE mx_txn_id = :id AND entry_type = 'WEBHOOK_DELIVERED'")
                .param("id", id).query(Integer.class).single());
    }
}
