package io.meridian.mxtl.it;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.meridian.mxtl.domain.AcceptOutcome;
import io.meridian.mxtl.domain.DispatchOutcome;
import io.meridian.mxtl.domain.PaymentRequest;
import io.meridian.mxtl.repo.LedgerRepository;
import io.meridian.mxtl.saga.CprWindowService;
import io.meridian.mxtl.service.AcceptService;
import io.meridian.mxtl.service.DispatchService;
import io.meridian.mxtl.service.SagaService;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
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
 * M13 CPR operating windows (CH-43 D-CH43-2, CH-45 TBL-CH45-10) on a real PostgreSQL: while CPR is closed no step
 * event is emitted (new steps HELD, claims refused), waiting sagas' clocks are paused (a saga with an OPEN attempt is
 * not), and at the end the paused time is added to the step clock and held steps are released once. Timers by hand.
 */
@Testcontainers
@SpringBootTest(properties = {
        "spring.flyway.enabled=true",
        "mxtl.outbox.poll-interval=1h",
        "mxtl.saga.timer-interval=1h",
        "mxtl.recon.interval=1h",
        "mxtl.saga.cpr-drain-margin=0s"})
class CprWindowIT {

    @Container @ServiceConnection
    static PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:18-alpine");

    @Container @ServiceConnection
    static RabbitMQContainer rabbit = new RabbitMQContainer("rabbitmq:4-management-alpine");

    @Autowired SagaService sagas;
    @Autowired CprWindowService windows;
    @Autowired AcceptService accept;
    @Autowired DispatchService dispatch;
    @Autowired JdbcClient jdbc;

    private static final String CLIENT = "orbit-pay";

    /** Quote, pay and complete a permit fee: the saga is PAID and has its first CPR step. */
    private String paidSaga(String permit) {
        return paidSaga(quote(permit), permit);
    }

    /** M14: no quote while CPR is closed (T43-04), so a fee paid inside a window is quoted before it. */
    private String quote(String permit) {
        SagaService.QuoteResult q = sagas.recordQuote(CLIENT, permit, "CPRQ-" + permit, "5000", "IQD",
                OffsetDateTime.now(ZoneOffset.UTC).plusMinutes(30), "<QuoteFeeResponse/>");
        assertEquals(201, q.status(), q.detail());
        return q.quote().quoteId();
    }

    private String paidSaga(String quoteId, String permit) {
        AcceptOutcome a = accept.accept(CLIENT, UUID.randomUUID(),
                new PaymentRequest("FEE-" + UUID.randomUUID(), "5000", "IQD", "NGB0012345678", "PERMIT_FEE", quoteId), null);
        assertEquals(202, a.status());
        LedgerRepository.Claim c = dispatch.claim(a.mxTxnId(), null).claim().orElseThrow();
        assertEquals(DispatchService.Result.APPLIED, dispatch.recordOutcome(a.mxTxnId(), c.claimVersion(),
                DispatchOutcome.COMPLETED, "NGB-" + permit, Map.of(), null));
        String saga = jdbc.sql("SELECT saga_id FROM mx_saga WHERE quote_id = :q").param("q", quoteId)
                .query(String.class).single();
        assertEquals("PAID", state(saga));
        return saga;
    }

    private String state(String saga) {
        return jdbc.sql("SELECT state FROM mx_saga WHERE saga_id = :s").param("s", saga).query(String.class).single();
    }

    private record Step(String id, long version, String status, String heldReason) {}

    private Step step(String saga) {
        return jdbc.sql("""
                SELECT step_id, step_version, status, held_reason FROM mx_saga_step WHERE saga_id = :s ORDER BY step_id DESC LIMIT 1""")
                .param("s", saga).query((rs, i) -> new Step(rs.getString(1), rs.getLong(2), rs.getString(3), rs.getString(4))).single();
    }

    private int stepEvents(String saga) {
        return jdbc.sql("SELECT count(*) FROM mx_outbox WHERE aggregate_id = :s AND routing_key = 'saga.cpr_step'")
                .param("s", saga).query(Integer.class).single();
    }

    private int journal(String saga, String type) {
        return jdbc.sql("SELECT count(*) FROM mx_saga_journal WHERE saga_id = :s AND entry_type = :t")
                .param("s", saga).param("t", type).query(Integer.class).single();
    }

    private boolean paused(String saga) {
        return jdbc.sql("SELECT clock_paused_at IS NOT NULL FROM mx_saga WHERE saga_id = :s").param("s", saga)
                .query(Boolean.class).single();
    }

    @Test
    void calendarIsFourEyesAndValidated() {
        OffsetDateTime s = OffsetDateTime.now(ZoneOffset.UTC).plusDays(30);
        assertEquals(422, windows.add(s, s.plusHours(1), "maintenance", "ops.a", "ops.a").status());
        assertEquals(422, windows.add(s, s.minusHours(1), "maintenance", "ops.a", "ops.b").status());
        assertEquals(422, windows.add(s, s.plusHours(1), " ", "ops.a", "ops.b").status());
        CprWindowService.Result ok = windows.add(s, s.plusHours(1), "maintenance", "ops.a", "ops.b");
        assertEquals(201, ok.status());
        assertTrue(ok.json().contains("\"closed_now\" : false") || ok.json().contains("\"closed_now\":false"), ok.json());
        assertTrue(windows.list().contains("maintenance"));
    }

    @Test
    void sagaClockPausedAcrossClosedWindow() {
        // B has an OPEN CPR attempt before the window: its attempt deadline runs as usual, its clock is not paused
        String b = paidSaga("P-WIN-B");
        Step sb = step(b);
        SagaService.StepClaim cb = sagas.claimStep(sb.id(), sb.version());
        assertEquals(200, cb.status());
        assertEquals(200, sagas.openAttempt(sb.id(), ((Number) cb.body().get("step_version")).longValue()));

        String quoteA = quote("P-WIN-A");
        OffsetDateTime now = OffsetDateTime.now(ZoneOffset.UTC);
        assertEquals(201, windows.add(now.minusSeconds(5), now.plusHours(1), "CPR maintenance", "ops.a", "ops.b").status());
        assertTrue(windows.closed());

        // A is paid inside the window: its step is created HELD, no step event, claims refused
        String a = paidSaga(quoteA, "P-WIN-A");
        Step sa = step(a);
        assertEquals("HELD", sa.status());
        assertEquals("CPR_WINDOW", sa.heldReason());
        assertEquals(0, stepEvents(a));
        SagaService.StepClaim refused = sagas.claimStep(sa.id(), sa.version());
        assertEquals(409, refused.status());

        CprWindowService.Tick t = windows.tick();
        assertTrue(t.paused() >= 1, t.toString());
        assertTrue(paused(a));
        assertFalse(paused(b));                                                   // OPEN attempt: not paused
        assertEquals(1, journal(a, "CLOCK_PAUSED"));
        windows.tick();
        assertEquals(1, journal(a, "CLOCK_PAUSED"));                              // once per window

        // While paused the review timer does not count: even 2 h after paid_at nothing goes to review
        jdbc.sql("UPDATE mx_saga SET paid_at = now() - interval '2 hours' WHERE saga_id = :s").param("s", a).update();
        sagas.reviewAged();
        assertEquals("PAID", state(a));

        // The window ends after 90 minutes of pause
        jdbc.sql("UPDATE mx_saga SET clock_paused_at = now() - interval '90 minutes' WHERE saga_id = :s").param("s", a).update();
        jdbc.sql("UPDATE mx_cpr_window SET starts_at = now() - interval '2 hours', ends_at = now() - interval '1 second' "
                + "WHERE reason = 'CPR maintenance'").update();
        assertFalse(windows.closed());
        CprWindowService.Tick open = windows.tick();
        assertTrue(open.resumed() >= 1 && open.released() >= 1, open.toString());
        assertFalse(paused(a));
        assertEquals(1, journal(a, "CLOCK_RESUMED"));
        double pausedMin = jdbc.sql("SELECT extract(epoch FROM clock_paused_total) / 60 FROM mx_saga WHERE saga_id = :s")
                .param("s", a).query(Double.class).single();
        assertTrue(pausedMin >= 89.9 && pausedMin < 92, "paused " + pausedMin + " min");
        Step released = step(a);
        assertEquals("DUE", released.status());
        assertNull(released.heldReason());
        assertEquals(1, stepEvents(a));                                           // one step event, after the end
        assertEquals(1, journal(a, "STEP_RELEASED"));
        windows.tick();
        assertEquals(1, stepEvents(a));                                           // released once

        // paid 2 h ago, 90 min paused: 30 min on the step clock, under the 60 min review
        sagas.reviewAged();
        assertEquals("PAID", state(a));
        jdbc.sql("UPDATE mx_saga SET paid_at = now() - interval '151 minutes' WHERE saga_id = :s").param("s", a).update();
        sagas.reviewAged();                                                       // 61 min net: review
        assertEquals("MANUAL_REVIEW", state(a));
        assertEquals(1, journal(a, "STEP_CLOCK_REVIEW"));

        // after the window the released step is claimable and runs as usual
        String c = paidSaga("P-WIN-C");
        Step sc = step(c);
        assertEquals("DUE", sc.status());
        assertNotNull(sc.id());
        assertEquals(1, stepEvents(c));
        assertEquals(200, sagas.claimStep(sc.id(), sc.version()).status());
    }

    /**
     * M38: a step held for a window whose saga went to MANUAL_REVIEW meanwhile is not released at the end. It is
     * relabelled SAGA_NOT_RUNNABLE (STEP_KEPT_HELD), stays HELD with no step event, does not keep the gate pending
     * (no probe, no overrun) and is not in mx_cpr_held_steps; the four-eyes resolve retires it (P-018).
     */
    @Test
    void windowEndDoesNotReleaseAStepWhoseSagaCannotClaim() {
        String quoteR = quote("P-WIN-R");
        OffsetDateTime now = OffsetDateTime.now(ZoneOffset.UTC);
        assertEquals(201, windows.add(now.minusSeconds(5), now.plusHours(1), "CPR strand window", "ops.a", "ops.b").status());
        assertTrue(windows.closed());

        // Paid inside the window: step HELD for the window. The review clock then sends the saga to MANUAL_REVIEW
        // before the window's first tick paused it (holdLiveSteps holds DUE steps only, so the window hold remains).
        String r = paidSaga(quoteR, "P-WIN-R");
        Step held = step(r);
        assertEquals("HELD", held.status());
        assertEquals("CPR_WINDOW", held.heldReason());
        jdbc.sql("UPDATE mx_saga SET paid_at = now() - interval '2 hours' WHERE saga_id = :s").param("s", r).update();
        sagas.reviewAged();
        assertEquals("MANUAL_REVIEW", state(r));
        assertEquals("CPR_WINDOW", step(r).heldReason());

        // While closed: the window still holds it, but it is not a step the window will release -> not in the gauge
        windows.tick();
        assertEquals("CPR_WINDOW", step(r).heldReason());
        assertFalse(paused(r));                                                     // not waiting on CPR: no pause
        assertEquals(0, windows.heldStepsGauge());

        // The window ends: the step is kept HELD for the review, relabelled, never released
        jdbc.sql("UPDATE mx_cpr_window SET starts_at = now() - interval '2 hours', ends_at = now() - interval '1 second' "
                + "WHERE reason = 'CPR strand window'").update();
        assertFalse(windows.closed());
        CprWindowService.Tick open = windows.tick();
        assertEquals("OPEN", open.gate(), open.toString());                          // nothing pending: no probe, no overrun
        Step kept = step(r);
        assertEquals(held.id(), kept.id());
        assertEquals("HELD", kept.status());
        assertEquals("SAGA_NOT_RUNNABLE", kept.heldReason());
        assertEquals(held.version(), kept.version());
        assertEquals(0, stepEvents(r));
        assertEquals(0, journal(r, "STEP_RELEASED"));
        assertEquals(1, journal(r, "STEP_KEPT_HELD"));
        assertEquals(0, windows.heldStepsGauge());
        windows.tick();
        assertEquals(1, journal(r, "STEP_KEPT_HELD"));                              // once
        assertEquals(0, stepEvents(r));
        assertEquals(409, sagas.claimStep(kept.id(), kept.version()).status());     // saga-not-runnable

        // Only the four-eyes resolve takes it out: the kept step is retired, a new step runs
        SagaService.OpResult resolved = sagas.resolve(r, "NOT_RECORDED", "ops.a", "ops.b",
                "CPR letter: no registration recorded for this business reference");
        assertEquals(200, resolved.status(), resolved.detail());
        assertEquals("PAID", state(r));
        assertEquals("DONE", jdbc.sql("SELECT status FROM mx_saga_step WHERE step_id = :s").param("s", held.id())
                .query(String.class).single());
        Step fresh = step(r);
        assertNotEquals(held.id(), fresh.id());
        assertEquals("DUE", fresh.status());
        assertEquals(1, stepEvents(r));
        assertEquals(200, sagas.claimStep(fresh.id(), fresh.version()).status());
    }
}
