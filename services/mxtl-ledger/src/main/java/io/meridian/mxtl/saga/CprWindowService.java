package io.meridian.mxtl.saga;

import io.meridian.mxtl.config.MxtlProperties;
import io.meridian.mxtl.repo.LedgerRepository;
import io.micrometer.core.instrument.Gauge;
import io.micrometer.core.instrument.MeterRegistry;
import java.sql.Timestamp;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Optional;
import java.util.concurrent.atomic.AtomicInteger;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * CPR operating windows (CH-43 D-CH43-2, CH-45 TBL-CH45-10, T43-05). A window is a period CPR takes no calls. From
 * {@code cpr-drain-margin} before its start until its end CPR is "closed": no CPR step event is emitted (new steps are
 * created HELD, DUE steps are held, claims are refused), and the step clock of every saga waiting on CPR stands still
 * (clock_paused_at); a saga with an OPEN attempt is not paused, its attempt deadline runs as usual. When CPR opens
 * again the paused time is added to clock_paused_total (the 60 min review counts from paid_at + that), and held steps
 * are released with a fresh step event at their current version. The calendar changes four-eyes.
 *
 * <p>M14: fee quotes are refused while CPR is closed (503 + Retry-After, T43-04). Release waits for a test-permit call
 * (Q-065 (3), TBL-CH45-10): MXTL requests a probe, MI calls CPR's QuoteFee for the CPR-designated test permit and
 * reports; only an OK result completed after the window's end releases held steps and resumes clocks (without a test
 * permit configured: the end itself). Failed calls are repeated every {@code cpr-probe-interval}; past the end plus
 * {@code cpr-overrun-grace} the overrun is an outage: clocks resume and the saga is escalated, steps stay HELD. A window
 * can be cancelled or shortened four-eyes, never extended.
 */
@Service
public class CprWindowService {

    private static final String WAITING = "('PAID', 'LATE_REG_REQUESTED', 'CPR_UNKNOWN')";
    /** Saga states whose steps can be claimed (SagaService.claimStep): only these get a held step back at the end. */
    private static final String RUNNABLE = "('PAID', 'LATE_REG_REQUESTED')";

    private final JdbcClient jdbc;
    private final LedgerRepository ledger;
    private final MxtlProperties props;

    private final AtomicInteger heldSteps = new AtomicInteger();
    private final AtomicInteger overrunNow = new AtomicInteger();

    public CprWindowService(JdbcClient jdbc, LedgerRepository ledger, MxtlProperties props, MeterRegistry registry) {
        this.jdbc = jdbc;
        this.ledger = ledger;
        this.props = props;
        // CH-50: refreshed each timer tick. Overrun = past window end + grace without an OK test-permit call.
        Gauge.builder("mx_cpr_window_overrun", overrunNow, AtomicInteger::get)
                .description("1 while a CPR window overrun is an outage (no OK test-permit call within the grace)").register(registry);
        Gauge.builder("mx_cpr_held_steps", heldSteps, AtomicInteger::get)
                .description("CPR saga steps held for a CPR window").register(registry);
    }

    public int heldStepsGauge() {
        return heldSteps.get();
    }

    public int overrunGauge() {
        return overrunNow.get();
    }

    private long marginMs() {
        Duration d = props.saga().cprDrainMargin();
        return d == null ? Duration.ofMinutes(15).toMillis() : d.toMillis();
    }

    /** A window's effective end: its end, or the moment it was cancelled if earlier. */
    static final String EFF = "least(ends_at, coalesce(cancelled_at, ends_at))";

    /** CPR closed now: inside a window or its drain margin. */
    public boolean closed() {
        return jdbc.sql("""
                SELECT EXISTS (SELECT 1 FROM mx_cpr_window
                                WHERE now() >= starts_at - make_interval(secs => :m / 1000.0) AND now() < %s)""".formatted(EFF))
                .param("m", marginMs()).query(Boolean.class).single();
    }

    /**
     * Quote cut-off (CH-45 §3, D-CH43-2): a quote whose horizon (validity + the payment's resolution bound) reaches a
     * window's drain margin, or any time CPR is closed, would be paid into a window: no new quote.
     */
    public boolean quoteCutOff(java.time.Instant horizon) {
        return jdbc.sql("""
                SELECT EXISTS (SELECT 1 FROM mx_cpr_window
                                WHERE %s > now() AND starts_at - make_interval(secs => :m / 1000.0) <= :h)""".formatted(EFF))
                .param("m", marginMs()).param("h", Timestamp.from(horizon)).query(Boolean.class).single();
    }

    /** Seconds until no window reaches the horizon any more (at least 1), for Retry-After on a cut-off. */
    public long quoteRetryAfterSeconds(java.time.Instant horizon) {
        long s = jdbc.sql("""
                SELECT coalesce(CAST(ceil(extract(epoch FROM max(%s) - now())) AS bigint), 1) FROM mx_cpr_window
                 WHERE %s > now() AND starts_at - make_interval(secs => :m / 1000.0) <= :h""".formatted(EFF, EFF))
                .param("m", marginMs()).param("h", Timestamp.from(horizon)).query(Long.class).single();
        return Math.max(1, s);
    }

    /** Seconds until CPR opens again (at least 1), for Retry-After while closed. */
    public long reopensInSeconds() {
        long s = jdbc.sql("""
                SELECT coalesce(CAST(ceil(extract(epoch FROM max(%s) - now())) AS bigint), 1) FROM mx_cpr_window
                 WHERE now() >= starts_at - make_interval(secs => :m / 1000.0) AND now() < %s""".formatted(EFF, EFF))
                .param("m", marginMs()).query(Long.class).single();
        return Math.max(1, s);
    }

    public record Result(int status, String problem, String detail, String json) {}

    @Transactional
    public Result add(OffsetDateTime startsAt, OffsetDateTime endsAt, String reason, String operator, String approver) {
        if (startsAt == null || endsAt == null || !endsAt.isAfter(startsAt)) return new Result(422, "validation", "ends_at after starts_at", null);
        if (reason == null || reason.isBlank()) return new Result(422, "validation", "reason required", null);
        if (operator.equals(approver)) return new Result(422, "four-eyes", "operator and approver must differ", null);
        Long id = jdbc.sql("""
                INSERT INTO mx_cpr_window (starts_at, ends_at, reason, operator, approver) VALUES (:s, :e, :r, :o, :a)
                RETURNING window_id""")
                .param("s", Timestamp.from(startsAt.toInstant())).param("e", Timestamp.from(endsAt.toInstant()))
                .param("r", reason).param("o", operator).param("a", approver).query(Long.class).single();
        return new Result(201, null, null, view(id));
    }

    public String list() {
        return jdbc.sql("""
                SELECT coalesce(json_agg(json_build_object('window_id', window_id, 'starts_at', starts_at, 'ends_at', ends_at,
                         'reason', reason, 'operator', operator, 'approver', approver, 'cancelled_at', cancelled_at)
                         ORDER BY starts_at), '[]'::json)::text
                  FROM mx_cpr_window""").query(String.class).single();
    }

    private String view(long id) {
        return jdbc.sql("""
                SELECT json_build_object('window_id', window_id, 'starts_at', starts_at, 'ends_at', ends_at, 'reason', reason,
                         'operator', operator, 'approver', approver, 'cancelled_at', cancelled_at, 'closed_now',
                         now() >= starts_at - make_interval(secs => :m / 1000.0) AND now() < %s)::text
                  FROM mx_cpr_window WHERE window_id = :id""".formatted(EFF)).param("id", id).param("m", marginMs()).query(String.class).single();
    }

    /** gate: CLOSED, OPEN (nothing held), PROBE_PENDING (waiting for an OK test-permit call), RELEASED, OVERRUN. */
    public record Tick(int paused, int held, int resumed, int released, String gate) {}

    /** Timer step (SagaTimers): pause and hold while CPR is closed; when it opens, release after the test-permit call. */
    @Transactional
    public Tick tick() {
        Tick t = gateTick();
        overrunNow.set("OVERRUN".equals(t.gate()) ? 1 : 0);
        // mx_cpr_held_steps: steps the window holds and will release (their saga can claim), M38
        heldSteps.set(jdbc.sql("""
                SELECT count(*) FROM mx_saga_step st JOIN mx_saga s ON s.saga_id = st.saga_id
                 WHERE st.status = 'HELD' AND st.held_reason = 'CPR_WINDOW' AND s.state IN %s""".formatted(RUNNABLE))
                .query(Integer.class).single());
        return t;
    }

    private Tick gateTick() {
        if (closed()) return new Tick(pause(), hold(), 0, 0, "CLOSED");
        strand();
        boolean pending = jdbc.sql("""
                SELECT EXISTS (SELECT 1 FROM mx_saga_step WHERE status = 'HELD' AND held_reason = 'CPR_WINDOW')
                    OR EXISTS (SELECT 1 FROM mx_saga WHERE clock_paused_at IS NOT NULL)""").query(Boolean.class).single();
        if (!pending) return new Tick(0, 0, 0, 0, "OPEN");
        String permit = testPermit();
        if (permit == null) {                                                   // no test permit: the end releases
            return new Tick(0, 0, resume("WINDOW_ENDED"), release("{\"reason\":\"NO_TEST_PERMIT\"}"), "RELEASED");
        }
        Optional<Long> ok = okProbeSinceLastEnd();
        if (ok.isPresent()) {
            String ev = "{\"reason\":\"CPR_PROBE_OK\",\"probe_id\":" + ok.get() + "}";
            return new Tick(0, 0, resume("CPR_PROBE_OK"), release(ev), "RELEASED");
        }
        requestProbe(permit);
        if (pastGrace()) return new Tick(0, 0, overrun(), 0, "OVERRUN");
        return new Tick(0, 0, 0, 0, "PROBE_PENDING");
    }

    private String testPermit() {
        String p = props.saga().cprTestPermit();
        return p == null || p.isBlank() ? null : p.trim();
    }

    private Duration probeInterval() {
        Duration d = props.saga().cprProbeInterval();
        return d == null ? Duration.ofSeconds(60) : d;
    }

    private Duration overrunGrace() {
        Duration d = props.saga().cprOverrunGrace();
        return d == null ? Duration.ofMinutes(30) : d;
    }

    /** The latest effective end of a window that has ended and did close CPR (epoch if none). */
    private String lastEnd() {
        return """
                (SELECT coalesce(max(%s), TIMESTAMPTZ 'epoch') FROM mx_cpr_window
                  WHERE %s <= now() AND %s > starts_at - make_interval(secs => %d / 1000.0))""".formatted(EFF, EFF, EFF, marginMs());
    }

    private Optional<Long> okProbeSinceLastEnd() {
        return jdbc.sql("""
                SELECT probe_id FROM mx_cpr_probe WHERE result = 'OK' AND completed_at >= %s
                 ORDER BY completed_at LIMIT 1""".formatted(lastEnd())).query(Long.class).optional();
    }

    private boolean pastGrace() {
        return jdbc.sql("SELECT now() > " + lastEnd() + " + make_interval(secs => :g / 1000.0)")
                .param("g", overrunGrace().toMillis()).query(Boolean.class).single();
    }

    /** One open request at a time; after a failed call the next waits cpr-probe-interval; a lost lease expires in 2 min. */
    private void requestProbe(String permit) {
        jdbc.sql("""
                INSERT INTO mx_cpr_probe (permit_id)
                SELECT :p WHERE NOT EXISTS (SELECT 1 FROM mx_cpr_probe WHERE completed_at IS NULL
                                              AND (claimed_at IS NULL OR claimed_at > now() - interval '2 minutes'))
                            AND NOT EXISTS (SELECT 1 FROM mx_cpr_probe WHERE result = 'FAILED'
                                              AND completed_at > now() - make_interval(secs => :i / 1000.0))""")
                .param("p", permit).param("i", probeInterval().toMillis()).update();
    }

    /** Past end + grace without an OK call: an outage. Clocks resume (the review timer runs again), steps stay HELD. */
    private int overrun() {
        List<String> ids = jdbc.sql("SELECT saga_id FROM mx_saga WHERE clock_paused_at IS NOT NULL").query(String.class).list();
        int n = resume("OVERRUN");
        for (String id : ids) journal(id, "CPR_WINDOW_OVERRUN", "{\"reason\":\"no OK test-permit call within the grace\"}");
        return n;
    }

    // ---------------------------------------------------------------- test-permit calls (MI)

    public record Probe(long probeId, String permitId) {}

    /** MI's probe task: the oldest open request, leased for 2 min. Nothing while CPR is closed. */
    @Transactional
    public Optional<Probe> leaseProbe() {
        if (closed() || testPermit() == null) return Optional.empty();
        return jdbc.sql("""
                UPDATE mx_cpr_probe SET claimed_at = now()
                 WHERE probe_id = (SELECT probe_id FROM mx_cpr_probe WHERE completed_at IS NULL
                                     AND (claimed_at IS NULL OR claimed_at <= now() - interval '2 minutes')
                                   ORDER BY requested_at LIMIT 1 FOR UPDATE SKIP LOCKED)
                RETURNING probe_id, permit_id""")
                .query((rs, i) -> new Probe(rs.getLong(1), rs.getString(2))).optional();
    }

    /** 204 recorded, 404 unknown, 409 already completed. */
    @Transactional
    public int probeResult(long probeId, boolean ok, String detail) {
        String d = detail == null ? null : detail.length() > 200 ? detail.substring(0, 200) : detail;
        int n = jdbc.sql("""
                UPDATE mx_cpr_probe SET completed_at = now(), result = :r, detail = :d
                 WHERE probe_id = :id AND completed_at IS NULL""")
                .param("r", ok ? "OK" : "FAILED").param("d", d).param("id", probeId).update();
        if (n == 1) return 204;
        return jdbc.sql("SELECT count(*) FROM mx_cpr_probe WHERE probe_id = :id").param("id", probeId)
                .query(Integer.class).single() == 0 ? 404 : 409;
    }

    // ---------------------------------------------------------------- calendar changes (four-eyes)

    /** CANCEL ends the window now (or before it starts); SHORTEN moves its end earlier, never later. */
    @Transactional
    public Result change(long windowId, String kind, OffsetDateTime newEndsAt, String reason, String operator, String approver) {
        if (reason == null || reason.isBlank()) return new Result(422, "validation", "reason required", null);
        if (operator.equals(approver)) return new Result(422, "four-eyes", "operator and approver must differ", null);
        Optional<Object[]> w = jdbc.sql("""
                SELECT starts_at, ends_at, cancelled_at IS NOT NULL, %s <= now() FROM mx_cpr_window
                 WHERE window_id = :id FOR UPDATE""".formatted(EFF)).param("id", windowId)
                .query((rs, i) -> new Object[] {rs.getTimestamp(1).toInstant(), rs.getTimestamp(2).toInstant(),
                        rs.getBoolean(3), rs.getBoolean(4)}).optional();
        if (w.isEmpty()) return new Result(404, "not-found", null, null);
        java.time.Instant starts = (java.time.Instant) w.get()[0], ends = (java.time.Instant) w.get()[1];
        if ((Boolean) w.get()[2]) return new Result(409, "window-cancelled", null, null);
        if ((Boolean) w.get()[3]) return new Result(409, "window-ended", null, null);
        java.time.Instant newEnd;
        if ("CANCEL".equals(kind)) {
            jdbc.sql("UPDATE mx_cpr_window SET cancelled_at = now() WHERE window_id = :id").param("id", windowId).update();
            newEnd = jdbc.sql("SELECT cancelled_at FROM mx_cpr_window WHERE window_id = :id").param("id", windowId)
                    .query(java.sql.Timestamp.class).single().toInstant();
            if (newEnd.isAfter(ends)) newEnd = ends;
        } else {
            if (newEndsAt == null) return new Result(422, "validation", "ends_at required", null);
            newEnd = newEndsAt.toInstant();
            if (!newEnd.isBefore(ends)) return new Result(422, "not-shorter", "a window can only be shortened", null);
            if (!newEnd.isAfter(starts)) return new Result(422, "validation", "ends_at after starts_at (cancel instead)", null);
            if (newEnd.isBefore(java.time.Instant.now())) return new Result(422, "validation", "ends_at in the past (cancel instead)", null);
            jdbc.sql("UPDATE mx_cpr_window SET ends_at = :e WHERE window_id = :id")
                    .param("e", Timestamp.from(newEnd)).param("id", windowId).update();
        }
        jdbc.sql("""
                INSERT INTO mx_cpr_window_change (window_id, kind, old_ends_at, new_ends_at, reason, operator, approver)
                VALUES (:w, :k, :o, :n, :r, :op, :ap)""")
                .param("w", windowId).param("k", kind).param("o", Timestamp.from(ends)).param("n", Timestamp.from(newEnd))
                .param("r", reason).param("op", operator).param("ap", approver).update();
        return new Result(200, null, null, view(windowId));
    }

    private int pause() {
        List<String> ids = jdbc.sql("""
                UPDATE mx_saga s SET clock_paused_at = now()
                 WHERE s.state IN %s AND s.clock_paused_at IS NULL
                   AND NOT EXISTS (SELECT 1 FROM mx_saga_step st WHERE st.saga_id = s.saga_id AND st.status = 'OPEN')
                RETURNING s.saga_id""".formatted(WAITING)).query(String.class).list();
        for (String id : ids) journal(id, "CLOCK_PAUSED", "{\"reason\":\"CPR_WINDOW\"}");
        return ids.size();
    }

    private int hold() {
        List<String[]> steps = jdbc.sql("""
                UPDATE mx_saga_step SET status = 'HELD', held_reason = 'CPR_WINDOW', deadline_at = NULL
                 WHERE status = 'DUE' RETURNING saga_id, step_id""")
                .query((rs, i) -> new String[] {rs.getString(1), rs.getString(2)}).list();
        for (String[] s : steps) stepJournal(s[0], s[1], "STEP_HELD", "{\"reason\":\"CPR_WINDOW\"}");
        return steps.size();
    }

    private int resume(String reason) {
        List<String[]> ids = jdbc.sql("""
                WITH r AS (
                  SELECT saga_id, now() - clock_paused_at AS paused FROM mx_saga WHERE clock_paused_at IS NOT NULL FOR UPDATE)
                UPDATE mx_saga s SET clock_paused_total = s.clock_paused_total + r.paused, clock_paused_at = NULL
                  FROM r WHERE s.saga_id = r.saga_id
                RETURNING s.saga_id, CAST(round(extract(epoch FROM r.paused)) AS bigint)""")
                .query((rs, i) -> new String[] {rs.getString(1), Long.toString(rs.getLong(2))}).list();
        for (String[] r : ids) journal(r[0], "CLOCK_RESUMED", "{\"paused_seconds\":" + r[1] + ",\"reason\":\"" + reason + "\"}");
        return ids.size();
    }

    /**
     * M38: a step held for a window whose saga can no longer claim (MANUAL_REVIEW after a payment correction or the
     * review clock) is not the window's to release. Once CPR is open it is relabelled SAGA_NOT_RUNNABLE and stays HELD
     * until the four-eyes resolve retires it (P-018), so it emits no step event, is not re-driven, does not keep the
     * test-permit probe or the overrun going, and is not counted in mx_cpr_held_steps.
     */
    private int strand() {
        List<String[]> steps = jdbc.sql("""
                UPDATE mx_saga_step st SET held_reason = 'SAGA_NOT_RUNNABLE'
                  FROM mx_saga s
                 WHERE s.saga_id = st.saga_id AND st.status = 'HELD' AND st.held_reason = 'CPR_WINDOW'
                   AND s.state NOT IN %s
                RETURNING st.saga_id, st.step_id, s.state""".formatted(RUNNABLE))
                .query((rs, i) -> new String[] {rs.getString(1), rs.getString(2), rs.getString(3)}).list();
        for (String[] s : steps) {
            stepJournal(s[0], s[1], "STEP_KEPT_HELD", "{\"reason\":\"SAGA_NOT_RUNNABLE\",\"saga_state\":\"" + s[2] + "\"}");
        }
        return steps.size();
    }

    private int release(String evidence) {
        List<Object[]> steps = jdbc.sql("""
                UPDATE mx_saga_step SET status = 'DUE', held_reason = NULL,
                       deadline_at = now() + make_interval(secs => :d / 1000.0)
                 WHERE status = 'HELD' AND held_reason = 'CPR_WINDOW'
                   AND saga_id IN (SELECT saga_id FROM mx_saga WHERE state IN %s)
                RETURNING saga_id, step_id, step_version""".formatted(RUNNABLE))
                .param("d", props.saga().stepEventDeadline().toMillis())
                .query((rs, i) -> new Object[] {rs.getString(1), rs.getString(2), rs.getLong(3)}).list();
        for (Object[] s : steps) {
            ledger.outbox((String) s[0], "saga.cpr_step",
                    "{\"saga_id\":\"" + s[0] + "\",\"step_id\":\"" + s[1] + "\",\"step_version\":" + s[2] + "}");
            stepJournal((String) s[0], (String) s[1], "STEP_RELEASED", evidence);
        }
        return steps.size();
    }

    private void journal(String sagaId, String type, String evidence) {
        jdbc.sql("""
                INSERT INTO mx_saga_journal (saga_id, entry_type, actor, evidence) VALUES (:s, :t, 'mxtl', CAST(:e AS jsonb))""")
                .param("s", sagaId).param("t", type).param("e", evidence).update();
    }

    private void stepJournal(String sagaId, String stepId, String type, String evidence) {
        jdbc.sql("""
                INSERT INTO mx_saga_journal (saga_id, entry_type, step_id, actor, evidence)
                VALUES (:s, :t, :st, 'mxtl', CAST(:e AS jsonb))""")
                .param("s", sagaId).param("t", type).param("st", stepId).param("e", evidence).update();
    }
}
