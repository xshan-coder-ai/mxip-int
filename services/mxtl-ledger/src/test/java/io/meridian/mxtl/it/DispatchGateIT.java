package io.meridian.mxtl.it;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.meridian.mxtl.domain.AcceptOutcome;
import io.meridian.mxtl.domain.DispatchOutcome;
import io.meridian.mxtl.domain.PaymentRequest;
import io.meridian.mxtl.repo.LedgerRepository;
import io.meridian.mxtl.service.AcceptService;
import io.meridian.mxtl.service.DispatchService;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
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
 * M20 dispatch gate (CH-32 §6, 2 x C + R <= L; finding F47): at most max-in-flight payments between claim and outcome.
 * A refused claim is not an attempt: no ATTEMPT_STARTED, the row stays RECEIVED and waits in line (M21: each freed
 * slot triggers the longest-waiting payment); NOT_SENT
 * and UNKNOWN are untouched. Concurrent claims never overshoot (advisory-lock serialised count).
 */
@Testcontainers
@SpringBootTest(properties = {
        "spring.flyway.enabled=true",
        "mxtl.outbox.poll-interval=1h",
        "mxtl.saga.timer-interval=1h",
        "mxtl.recon.interval=1h",
        "mxtl.dispatch.max-in-flight=3"})
class DispatchGateIT {

    @Container @ServiceConnection
    static PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:18-alpine");

    @Container @ServiceConnection
    static RabbitMQContainer rabbit = new RabbitMQContainer("rabbitmq:4-management-alpine");

    @Autowired AcceptService accept;
    @Autowired DispatchService dispatch;
    @Autowired LedgerRepository repo;
    @Autowired JdbcClient jdbc;

    private String accepted() {
        AcceptOutcome a = accept.accept("orbit-pay", UUID.randomUUID(),
                new PaymentRequest("GATE-" + UUID.randomUUID(), "1000", "IQD", "NGB0012345678", "TRANSFER"), null);
        assertEquals(202, a.status());
        return a.mxTxnId();
    }

    private String state(String id) {
        return jdbc.sql("SELECT state FROM mx_transaction WHERE mx_txn_id = :id").param("id", id).query(String.class).single();
    }

    private int count(String sql, String id) {
        return jdbc.sql(sql).param("id", id).query(Integer.class).single();
    }

    /** Close every open claim so each scenario starts with an empty gate. */
    private void drainGate() {
        for (Map<String, Object> r : jdbc.sql("SELECT mx_txn_id, claim_version FROM mx_transaction WHERE state = 'SUBMITTING'")
                .query().listOfRows()) {
            dispatch.recordOutcome((String) r.get("mx_txn_id"), ((Number) r.get("claim_version")).intValue(),
                    DispatchOutcome.COMPLETED, "NGB-" + UUID.randomUUID().toString().substring(0, 8), Map.of(), null);
        }
        assertEquals(0, repo.countSubmitting());
        jdbc.sql("UPDATE mx_transaction SET gate_waiting_since = NULL").update();   // earlier scenarios' waiting line
    }

    @Test
    void gateRefusesWithoutAnAttemptAndReleasesOnOutcome() {
        drainGate();
        List<DispatchService.ClaimResult> held = new ArrayList<>();
        List<String> ids = new ArrayList<>();
        for (int i = 0; i < 3; i++) {
            String id = accepted();
            ids.add(id);
            DispatchService.ClaimResult r = dispatch.claim(id, null);
            assertTrue(r.claim().isPresent());
            held.add(r);
        }
        assertEquals(3, repo.countSubmitting());

        String fourth = accepted();
        DispatchService.ClaimResult refused = dispatch.claim(fourth, "corr-4");
        assertTrue(refused.saturated());
        assertFalse(refused.claim().isPresent());
        assertFalse(refused.quoteExpired());
        assertEquals("RECEIVED", state(fourth));                                          // nothing claimed
        assertEquals(0, count("SELECT count(*) FROM mx_journal WHERE mx_txn_id = :id AND entry_type = 'ATTEMPT_STARTED'", fourth));
        assertEquals(0, count("SELECT count(*) FROM mx_outbox WHERE aggregate_id = :id AND routing_key = 'payment.retry'", fourth));
        assertEquals(1, count("SELECT count(*) FROM mx_transaction WHERE mx_txn_id = :id AND gate_waiting_since IS NOT NULL", fourth));
        assertEquals(0, count("SELECT count(*) FROM mx_outbox WHERE aggregate_id = :id AND payload->>'redrive' = 'gate'", fourth));
        assertEquals(0, count("SELECT count(*) FROM mx_journal WHERE mx_txn_id = :id AND entry_type LIKE 'OUTCOME_%'", fourth));

        // A duplicate delivery of a row already claimed is "not claimable" (409), not "saturated", and adds no trigger
        DispatchService.ClaimResult dup = dispatch.claim(ids.get(0), null);
        assertFalse(dup.saturated());
        assertFalse(dup.claim().isPresent());
        assertEquals(0, count("SELECT count(*) FROM mx_outbox WHERE aggregate_id = :id AND routing_key = 'payment.retry'", ids.get(0)));

        jdbc.sql("UPDATE mx_outbox SET published_at = now() WHERE aggregate_id = :id").param("id", fourth).update();  // its trigger was consumed

        // NOT_SENT and AMBIGUOUS outcomes free a slot and keep their meaning (RECEIVED with a retry; UNKNOWN)
        LedgerRepository.Claim c0 = held.get(0).claim().orElseThrow();
        assertEquals(DispatchService.Result.APPLIED, dispatch.recordOutcome(c0.mxTxnId(), c0.claimVersion(),
                DispatchOutcome.NOT_SENT, null, Map.of("fault_code", "transport-101503"), null));
        assertEquals("RECEIVED", state(c0.mxTxnId()));
        // M21: the freed slot triggers the longest-waiting payment, once
        assertEquals(1, count("SELECT count(*) FROM mx_outbox WHERE aggregate_id = :id AND payload->>'redrive' = 'gate'", fourth));
        LedgerRepository.Claim c1 = held.get(1).claim().orElseThrow();
        assertEquals(DispatchService.Result.APPLIED, dispatch.recordOutcome(c1.mxTxnId(), c1.claimVersion(),
                DispatchOutcome.AMBIGUOUS, null, Map.of("fault_code", "transport-101504"), null));
        assertEquals("UNKNOWN", state(c1.mxTxnId()));
        assertEquals(1, repo.countSubmitting());

        DispatchService.ClaimResult later = dispatch.claim(fourth, "corr-4");
        assertTrue(later.claim().isPresent());                                            // a slot is free again
        assertEquals("SUBMITTING", state(fourth));
        assertEquals(1, count("SELECT count(*) FROM mx_journal WHERE mx_txn_id = :id AND entry_type = 'ATTEMPT_STARTED'", fourth));
        assertEquals(0, count("SELECT count(*) FROM mx_transaction WHERE mx_txn_id = :id AND gate_waiting_since IS NOT NULL", fourth));
    }

    @Test
    void concurrentClaimsNeverOvershoot() throws Exception {
        drainGate();
        List<String> ids = new ArrayList<>();
        for (int i = 0; i < 12; i++) ids.add(accepted());
        ExecutorService pool = Executors.newFixedThreadPool(12);
        try {
            List<Callable<DispatchService.ClaimResult>> tasks = new ArrayList<>();
            for (String id : ids) tasks.add(() -> dispatch.claim(id, null));
            int ok = 0, sat = 0;
            for (Future<DispatchService.ClaimResult> f : pool.invokeAll(tasks)) {
                DispatchService.ClaimResult r = f.get();
                if (r.claim().isPresent()) ok++;
                if (r.saturated()) sat++;
            }
            assertEquals(3, ok);
            assertEquals(9, sat);
            assertEquals(3, repo.countSubmitting());
        } finally {
            pool.shutdownNow();
        }
    }
}
