package io.meridian.mxtl.it;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.meridian.mxtl.domain.AcceptOutcome;
import io.meridian.mxtl.domain.DispatchOutcome;
import io.meridian.mxtl.domain.PaymentRequest;
import io.meridian.mxtl.outbox.OutboxRelay;
import io.meridian.mxtl.service.AcceptService;
import io.meridian.mxtl.service.DispatchService;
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
 * M21 quick re-drive (D-021 adapted): a RECEIVED payment whose dispatch trigger was lost (MI acked a claim that
 * failed while MXTL was down) gets a fresh trigger once its last one is triggerStale old; recent, unpublished,
 * flagged, held and NOT_SENT-exhausted rows are left alone; a duplicate trigger never makes a second attempt (claim
 * CAS); under the gate duplicate triggers schedule one retry per cycle. Timers off; passes are run by hand.
 */
@Testcontainers
@SpringBootTest(properties = {
        "spring.flyway.enabled=true",
        "mxtl.outbox.poll-interval=1h",
        "mxtl.saga.timer-interval=1h",
        "mxtl.recon.interval=1h",
        "mxtl.redrive.quick-initial-ms=3600000",
        "mxtl.redrive.quick-startup=false",
        "mxtl.redrive.trigger-stale=30s",
        "mxtl.dispatch.max-not-sent-retries=2",
        "mxtl.dispatch.max-in-flight=1",
        "mxtl.dispatch.in-flight-window=30s"})
class LostTriggerRedriveIT {

    @Container @ServiceConnection
    static PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:18-alpine");

    @Container @ServiceConnection
    static RabbitMQContainer rabbit = new RabbitMQContainer("rabbitmq:4-management-alpine");

    @Autowired AcceptService accept;
    @Autowired DispatchService dispatch;
    @Autowired OutboxRelay relay;
    @Autowired JdbcClient jdbc;

    private String accepted() {
        AcceptOutcome a = accept.accept("orbit-pay", UUID.randomUUID(),
                new PaymentRequest("LT-" + UUID.randomUUID(), "1000", "IQD", "NGB0012345678", "TRANSFER"), null);
        assertEquals(202, a.status());
        return a.mxTxnId();
    }

    /** As if every trigger had been published and consumed (then lost) the given seconds ago. */
    private void age(String id, int seconds) {
        jdbc.sql("UPDATE mx_outbox SET published_at = coalesce(published_at, now()), created_at = now() - make_interval(secs => :s) "
                + "WHERE aggregate_id = :id").param("s", seconds).param("id", id).update();
        jdbc.sql("UPDATE mx_transaction SET updated_at = now() - make_interval(secs => :s) WHERE mx_txn_id = :id")
                .param("s", seconds).param("id", id).update();
    }

    private int triggers(String id) {
        return jdbc.sql("SELECT count(*) FROM mx_outbox WHERE aggregate_id = :id AND payload->>'redrive' = 'lost-trigger'")
                .param("id", id).query(Integer.class).single();
    }

    private void closeOpenClaims() {
        for (Map<String, Object> r : jdbc.sql("SELECT mx_txn_id, claim_version FROM mx_transaction WHERE state = 'SUBMITTING'")
                .query().listOfRows()) {
            dispatch.recordOutcome((String) r.get("mx_txn_id"), ((Number) r.get("claim_version")).intValue(),
                    DispatchOutcome.COMPLETED, "NGB-" + UUID.randomUUID().toString().substring(0, 8), Map.of(), null);
        }
    }

    @Test
    void lostTriggerIsReplacedOnceAndClaimedOnce() {
        closeOpenClaims();
        String lost = accepted(), recent = accepted(), unpublished = accepted(), flagged = accepted(), exhausted = accepted();
        age(lost, 60);
        age(recent, 10);                                                   // trigger still possibly in flight
        jdbc.sql("UPDATE mx_transaction SET updated_at = now() - interval '60 seconds' WHERE mx_txn_id = :id")
                .param("id", unpublished).update();                         // its trigger is not even published
        age(flagged, 60);
        jdbc.sql("UPDATE mx_transaction SET flagged = 'CONFLICTING_EVIDENCE' WHERE mx_txn_id = :id").param("id", flagged).update();
        age(exhausted, 60);
        for (int i = 0; i < 3; i++) {                                      // NOT_SENT bound (2) spent: backstop's job
            jdbc.sql("INSERT INTO mx_journal (mx_txn_id, entry_type, from_state, to_state) VALUES (:id, 'OUTCOME_NOT_SENT', 'SUBMITTING', 'RECEIVED')")
                    .param("id", exhausted).update();
        }

        relay.quickRedrive();
        assertEquals(1, triggers(lost));
        assertEquals(0, triggers(recent));
        assertEquals(0, triggers(unpublished));
        assertEquals(0, triggers(flagged));
        assertEquals(0, triggers(exhausted));
        relay.quickRedrive();
        assertEquals(1, triggers(lost));                                   // the new trigger is unpublished: no second

        // the original (late) trigger and the re-drive both arrive: one claim, one ATTEMPT_STARTED
        assertTrue(dispatch.claim(lost, null).claim().isPresent());
        DispatchService.ClaimResult dup = dispatch.claim(lost, null);
        assertFalse(dup.claim().isPresent());
        assertFalse(dup.saturated());
        assertEquals(1, jdbc.sql("SELECT count(*) FROM mx_journal WHERE mx_txn_id = :id AND entry_type = 'ATTEMPT_STARTED'")
                .param("id", lost).query(Integer.class).single());
    }

    @Test
    void pendingWebhookWhoseTriggerWasLostIsRetriggered() {
        closeOpenClaims();
        String lost = accepted(), recent = accepted();
        for (String id : new String[] {lost, recent}) {
            DispatchService.ClaimResult c = dispatch.claim(id, null);
            assertEquals(DispatchService.Result.APPLIED, dispatch.recordOutcome(id, c.claim().orElseThrow().claimVersion(),
                    DispatchOutcome.COMPLETED, "NGB-" + id.substring(20), Map.of(), null));
        }
        // MI's retries ran out while MXTL was down: the delivery stays PENDING with no trigger left
        jdbc.sql("UPDATE mx_outbox SET published_at = now(), created_at = now() - interval '60 seconds' WHERE aggregate_id IN (:a, :b)")
                .param("a", lost).param("b", recent).update();
        jdbc.sql("UPDATE mx_webhook_delivery SET updated_at = now() - interval '60 seconds' WHERE mx_txn_id = :id").param("id", lost).update();
        String ev = jdbc.sql("SELECT event_id || '/' || sequence FROM mx_webhook_delivery WHERE mx_txn_id = :id").param("id", lost)
                .query(String.class).single();
        relay.quickRedrive();
        assertEquals(1, jdbc.sql("""
                SELECT count(*) FROM mx_outbox WHERE aggregate_id = :id AND routing_key = 'payment.webhook-retry'
                   AND payload->>'reason' = 'lost-trigger'""").param("id", lost).query(Integer.class).single());
        assertEquals(0, jdbc.sql("SELECT count(*) FROM mx_outbox WHERE aggregate_id = :id AND routing_key = 'payment.webhook-retry'")
                .param("id", recent).query(Integer.class).single());           // touched recently: may still be retrying
        assertEquals(ev, jdbc.sql("SELECT event_id || '/' || sequence FROM mx_webhook_delivery WHERE mx_txn_id = :id")
                .param("id", lost).query(String.class).single());              // same event_id and sequence
        relay.quickRedrive();
        assertEquals(1, jdbc.sql("SELECT count(*) FROM mx_outbox WHERE aggregate_id = :id AND routing_key = 'payment.webhook-retry'")
                .param("id", lost).query(Integer.class).single());             // once: the new trigger is unpublished
    }

    @Test
    void claimStrandedByAnOutageStopsCountingAfterTheWindow() {
        closeOpenClaims();
        String stranded = accepted(), next = accepted();
        assertTrue(dispatch.claim(stranded, null).claim().isPresent());    // its outcome call hit a stopped ledger
        assertTrue(dispatch.claim(next, null).saturated());
        jdbc.sql("UPDATE mx_transaction SET updated_at = now() - interval '45 seconds' WHERE mx_txn_id = :id")
                .param("id", stranded).update();                            // older than MI's NGB timeout: no call open
        assertTrue(dispatch.claim(next, null).claim().isPresent());        // the gate is free again
        assertEquals("SUBMITTING", jdbc.sql("SELECT state FROM mx_transaction WHERE mx_txn_id = :id").param("id", stranded)
                .query(String.class).single());                             // still D-021's deadline -> UNKNOWN path
    }

    @Test
    void refusedClaimsWaitInLineAndEachFreedSlotTriggersOne() {
        closeOpenClaims();
        jdbc.sql("UPDATE mx_transaction SET gate_waiting_since = NULL").update();
        String a = accepted(), b = accepted(), c = accepted();
        DispatchService.ClaimResult ca = dispatch.claim(a, null);
        assertTrue(ca.claim().isPresent());                                // gate of 1 is now full
        assertTrue(dispatch.claim(b, null).saturated());
        assertTrue(dispatch.claim(b, null).saturated());                   // duplicate triggers create nothing
        assertTrue(dispatch.claim(c, null).saturated());
        assertEquals(0, jdbc.sql("SELECT count(*) FROM mx_outbox WHERE aggregate_id IN (:b, :c) AND routing_key = 'payment.retry'")
                .param("b", b).param("c", c).query(Integer.class).single());
        jdbc.sql("UPDATE mx_outbox SET published_at = now() WHERE aggregate_id IN (:b, :c)").param("b", b).param("c", c).update();
        dispatch.recordOutcome(a, ca.claim().get().claimVersion(), DispatchOutcome.COMPLETED, "NGB-X1", Map.of(), null);
        // b refused first: it gets the slot's trigger; c keeps waiting
        assertEquals(1, jdbc.sql("SELECT count(*) FROM mx_outbox WHERE aggregate_id = :id AND payload->>'redrive' = 'gate'")
                .param("id", b).query(Integer.class).single());
        assertEquals(0, jdbc.sql("SELECT count(*) FROM mx_outbox WHERE aggregate_id = :id AND payload->>'redrive' = 'gate'")
                .param("id", c).query(Integer.class).single());
    }
}
