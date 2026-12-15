package io.meridian.mxtl.it;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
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
 * M14: fee quotes refused while CPR is closed (T43-04, 503 + Retry-After; a live quote is still reused); held steps
 * released only after an OK test-permit call completed after the window's end (TBL-CH45-10, Q-065 (3)); failed calls
 * keep them HELD; past end + grace the overrun resumes clocks and escalates while steps stay HELD; windows cancelled or
 * shortened four-eyes, never extended. One ordered scenario (shared database). Earlier M13 description follows.
 *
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
        "mxtl.saga.cpr-drain-margin=0s",
        "mxtl.saga.cpr-test-permit=CPR-TEST",
        "mxtl.saga.cpr-probe-interval=0s",
        "mxtl.saga.cpr-overrun-grace=10m"})
class CprProbeIT {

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

    private String quote(String permit) {
        SagaService.QuoteResult q = sagas.recordQuote(CLIENT, permit, "CPRQ-" + permit, "5000", "IQD",
                OffsetDateTime.now(ZoneOffset.UTC).plusMinutes(30), "<QuoteFeeResponse/>");
        assertEquals(201, q.status(), q.detail());
        return q.quote().quoteId();
    }

    /** Pay and complete a quoted permit fee: the saga is PAID and has its first CPR step. */
    private String pay(String quoteId, String permit) {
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

    private long openWindowNow(String reason) {
        OffsetDateTime now = OffsetDateTime.now(ZoneOffset.UTC);
        CprWindowService.Result r = windows.add(now.minusSeconds(5), now.plusHours(1), reason, "ops.a", "ops.b");
        assertEquals(201, r.status());
        return jdbc.sql("SELECT window_id FROM mx_cpr_window WHERE reason = :r").param("r", reason).query(Long.class).single();
    }

    private String gate() {
        return windows.tick().gate();
    }

    @Test
    void quotesProbesOverrunAndCalendarChanges() {
        // ---- A: overrun. Paid inside a window that ended 20 min ago (grace 10 min), no OK call yet
        String qa = quote("P-OVR-A");
        long wa = openWindowNow("window A");
        String a = pay(qa, "P-OVR-A");
        assertEquals("HELD", step(a).status());
        assertEquals("CLOSED", gate());
        assertTrue(paused(a));
        assertTrue(windows.leaseProbe().isEmpty());                              // no test-permit call while closed
        jdbc.sql("UPDATE mx_cpr_window SET starts_at = now() - interval '3 hours', ends_at = now() - interval '20 minutes' "
                + "WHERE window_id = :w").param("w", wa).update();
        CprWindowService.Tick over = windows.tick();
        assertEquals("OVERRUN", over.gate());
        assertEquals(1, windows.overrunGauge());                                  // mx_cpr_window_overrun (CH-50)
        assertTrue(windows.heldStepsGauge() >= 1);                                // mx_cpr_held_steps
        assertFalse(paused(a));                                                   // clocks resume (outage)
        assertEquals(1, journal(a, "CPR_WINDOW_OVERRUN"));
        assertEquals("HELD", step(a).status());                                   // steps stay HELD
        assertEquals(0, stepEvents(a));
        CprWindowService.Probe pa = windows.leaseProbe().orElseThrow();
        assertEquals("CPR-TEST", pa.permitId());
        assertEquals(204, windows.probeResult(pa.probeId(), true, "quote_ref=CPRQ-T"));
        assertEquals("RELEASED", gate());
        assertEquals("DUE", step(a).status());
        assertEquals(1, stepEvents(a));
        assertEquals(0, windows.overrunGauge());
        assertEquals(0, windows.heldStepsGauge());
        assertEquals("OPEN", gate());

        // ---- B: quotes refused while closed, a live quote still reused
        String qb = quote("P-PRB-B");
        long wb = openWindowNow("window B");
        SagaService.QuoteResult live = sagas.liveQuote(CLIENT, "P-PRB-NEW");
        assertEquals(503, live.status());
        assertEquals("cpr-window", live.problemType());
        long ra = sagas.cprReopensInSeconds();
        assertTrue(ra > 3500 && ra <= 3600, "Retry-After " + ra);
        SagaService.QuoteResult rec = sagas.recordQuote(CLIENT, "P-PRB-NEW", "CPRQ-NEW", "5000", "IQD",
                OffsetDateTime.now(ZoneOffset.UTC).plusMinutes(30), "<QuoteFeeResponse/>");
        assertEquals(503, rec.status());
        assertEquals(0, jdbc.sql("SELECT count(*) FROM mx_quote WHERE permit_id = 'P-PRB-NEW'").query(Integer.class).single());
        assertEquals(200, sagas.liveQuote(CLIENT, "P-PRB-B").status());          // quoted before: reused
        String b = pay(qb, "P-PRB-B");
        assertEquals("HELD", step(b).status());
        assertEquals("CLOSED", gate());

        // ---- calendar changes: never extended; cancel ends it now; a second cancel 409
        assertEquals(422, windows.change(wb, "SHORTEN", OffsetDateTime.now(ZoneOffset.UTC).plusHours(3), "longer", "ops.a", "ops.b").status());
        assertEquals(422, windows.change(wb, "CANCEL", null, "early", "ops.a", "ops.a").status());
        assertEquals(404, windows.change(999_999, "CANCEL", null, "early", "ops.a", "ops.b").status());
        assertEquals(200, windows.change(wb, "CANCEL", null, "CPR back early", "ops.a", "ops.b").status());
        assertFalse(windows.closed());
        assertEquals(409, windows.change(wb, "CANCEL", null, "again", "ops.a", "ops.b").status());
        assertEquals(1, jdbc.sql("SELECT count(*) FROM mx_cpr_window_change WHERE window_id = :w AND kind = 'CANCEL'")
                .param("w", wb).query(Integer.class).single());

        // ---- B: a failed test-permit call keeps the step HELD; only an OK one after the end releases
        assertEquals("PROBE_PENDING", gate());                                    // A's OK call predates this end
        assertEquals("HELD", step(b).status());
        CprWindowService.Probe p1 = windows.leaseProbe().orElseThrow();
        assertTrue(windows.leaseProbe().isEmpty());                               // one open request, leased
        assertEquals(204, windows.probeResult(p1.probeId(), false, "fault"));
        assertEquals(409, windows.probeResult(p1.probeId(), true, "late"));
        assertEquals(404, windows.probeResult(999_999, true, null));
        assertEquals("PROBE_PENDING", gate());
        assertEquals("HELD", step(b).status());
        assertEquals(0, stepEvents(b));
        assertTrue(paused(b));                                                    // clock still paused
        CprWindowService.Probe p2 = windows.leaseProbe().orElseThrow();
        assertEquals(204, windows.probeResult(p2.probeId(), true, "quote_ref=CPRQ-T2"));
        CprWindowService.Tick rel = windows.tick();
        assertEquals("RELEASED", rel.gate());
        assertTrue(rel.resumed() >= 1 && rel.released() >= 1, rel.toString());
        assertEquals("DUE", step(b).status());
        assertEquals(1, stepEvents(b));
        assertEquals(Long.toString(p2.probeId()), jdbc.sql("""
                SELECT evidence->>'probe_id' FROM mx_saga_journal WHERE saga_id = :s AND entry_type = 'STEP_RELEASED'""")
                .param("s", b).query(String.class).single());
        assertEquals("CPR_PROBE_OK", jdbc.sql("""
                SELECT evidence->>'reason' FROM mx_saga_journal WHERE saga_id = :s AND entry_type = 'CLOCK_RESUMED'""")
                .param("s", b).query(String.class).single());

        // ---- a future window shortened (never past its start or into the past)
        OffsetDateTime s = OffsetDateTime.now(ZoneOffset.UTC).plusDays(2);
        assertEquals(201, windows.add(s, s.plusHours(2), "future", "ops.a", "ops.b").status());
        long wf = jdbc.sql("SELECT window_id FROM mx_cpr_window WHERE reason = 'future'").query(Long.class).single();
        assertEquals(422, windows.change(wf, "SHORTEN", s.minusMinutes(1), "before start", "ops.a", "ops.b").status());
        assertEquals(200, windows.change(wf, "SHORTEN", s.plusHours(1), "shorter", "ops.a", "ops.b").status());
        assertEquals(1, jdbc.sql("""
                SELECT count(*) FROM mx_cpr_window WHERE window_id = :w AND abs(extract(epoch FROM ends_at - :e)) < 0.001""")
                .param("w", wf).param("e", java.sql.Timestamp.from(s.plusHours(1).toInstant())).query(Integer.class).single());
        assertEquals("OPEN", gate());

        // ---- quote cut-off (CH-45 §3): validity (30 min) + resolution bound (15 min) reaching a window's start
        OffsetDateTime soon = OffsetDateTime.now(ZoneOffset.UTC).plusMinutes(40);
        assertEquals(201, windows.add(soon, soon.plusHours(1), "soon", "ops.a", "ops.b").status());
        long wc = jdbc.sql("SELECT window_id FROM mx_cpr_window WHERE reason = 'soon'").query(Long.class).single();
        assertFalse(windows.closed());
        SagaService.QuoteResult cut = sagas.liveQuote(CLIENT, "P-CUT-1");
        assertEquals(503, cut.status());
        assertEquals("cpr-window", cut.problemType());
        long cra = sagas.cprReopensInSeconds();
        assertTrue(cra > 5900 && cra <= 6000, "Retry-After until the window ends: " + cra);
        assertEquals(503, sagas.recordQuote(CLIENT, "P-CUT-1", "CPRQ-CUT-1", "5000", "IQD",
                OffsetDateTime.now(ZoneOffset.UTC).plusMinutes(30), "<QuoteFeeResponse/>").status());     // 45 min >= 40
        assertEquals(201, sagas.recordQuote(CLIENT, "P-CUT-2", "CPRQ-CUT-2", "5000", "IQD",
                OffsetDateTime.now(ZoneOffset.UTC).plusMinutes(20), "<QuoteFeeResponse/>").status());     // 35 min < 40
        assertEquals(0, jdbc.sql("SELECT count(*) FROM mx_quote WHERE permit_id = 'P-CUT-1'").query(Integer.class).single());
        assertEquals(200, windows.change(wc, "CANCEL", null, "postponed", "ops.a", "ops.b").status());
        assertEquals(404, sagas.liveQuote(CLIENT, "P-CUT-1").status());           // a new quote may be fetched again
        assertEquals("OPEN", gate());
    }
}
