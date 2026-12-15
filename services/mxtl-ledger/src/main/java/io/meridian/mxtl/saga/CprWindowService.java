package io.meridian.mxtl.saga;

import io.meridian.mxtl.config.MxtlProperties;
import io.meridian.mxtl.repo.LedgerRepository;
import java.sql.Timestamp;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.List;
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
 */
@Service
public class CprWindowService {

    private static final String WAITING = "('PAID', 'LATE_REG_REQUESTED', 'CPR_UNKNOWN')";

    private final JdbcClient jdbc;
    private final LedgerRepository ledger;
    private final MxtlProperties props;

    public CprWindowService(JdbcClient jdbc, LedgerRepository ledger, MxtlProperties props) {
        this.jdbc = jdbc;
        this.ledger = ledger;
        this.props = props;
    }

    private long marginMs() {
        Duration d = props.saga().cprDrainMargin();
        return d == null ? Duration.ofMinutes(15).toMillis() : d.toMillis();
    }

    /** CPR closed now: inside a window or its drain margin. */
    public boolean closed() {
        return jdbc.sql("""
                SELECT EXISTS (SELECT 1 FROM mx_cpr_window
                                WHERE now() >= starts_at - make_interval(secs => :m / 1000.0) AND now() < ends_at)""")
                .param("m", marginMs()).query(Boolean.class).single();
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
                         'reason', reason, 'operator', operator, 'approver', approver) ORDER BY starts_at), '[]'::json)::text
                  FROM mx_cpr_window""").query(String.class).single();
    }

    private String view(long id) {
        return jdbc.sql("""
                SELECT json_build_object('window_id', window_id, 'starts_at', starts_at, 'ends_at', ends_at, 'reason', reason,
                         'operator', operator, 'approver', approver, 'closed_now',
                         now() >= starts_at - make_interval(secs => :m / 1000.0) AND now() < ends_at)::text
                  FROM mx_cpr_window WHERE window_id = :id""").param("id", id).param("m", marginMs()).query(String.class).single();
    }

    public record Tick(int paused, int held, int resumed, int released) {}

    /** Timer step (SagaTimers): pause and hold while CPR is closed, resume and release when it opens. */
    @Transactional
    public Tick tick() {
        return closed() ? new Tick(pause(), hold(), 0, 0) : new Tick(0, 0, resume(), release());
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

    private int resume() {
        List<String[]> ids = jdbc.sql("""
                WITH r AS (
                  SELECT saga_id, now() - clock_paused_at AS paused FROM mx_saga WHERE clock_paused_at IS NOT NULL FOR UPDATE)
                UPDATE mx_saga s SET clock_paused_total = s.clock_paused_total + r.paused, clock_paused_at = NULL
                  FROM r WHERE s.saga_id = r.saga_id
                RETURNING s.saga_id, CAST(round(extract(epoch FROM r.paused)) AS bigint)""")
                .query((rs, i) -> new String[] {rs.getString(1), Long.toString(rs.getLong(2))}).list();
        for (String[] r : ids) journal(r[0], "CLOCK_RESUMED", "{\"paused_seconds\":" + r[1] + "}");
        return ids.size();
    }

    private int release() {
        List<Object[]> steps = jdbc.sql("""
                UPDATE mx_saga_step SET status = 'DUE', held_reason = NULL,
                       deadline_at = now() + make_interval(secs => :d / 1000.0)
                 WHERE status = 'HELD' AND held_reason = 'CPR_WINDOW'
                RETURNING saga_id, step_id, step_version""")
                .param("d", props.saga().stepEventDeadline().toMillis())
                .query((rs, i) -> new Object[] {rs.getString(1), rs.getString(2), rs.getLong(3)}).list();
        for (Object[] s : steps) {
            ledger.outbox((String) s[0], "saga.cpr_step",
                    "{\"saga_id\":\"" + s[0] + "\",\"step_id\":\"" + s[1] + "\",\"step_version\":" + s[2] + "}");
            stepJournal((String) s[0], (String) s[1], "STEP_RELEASED", "{\"reason\":\"CPR_WINDOW_ENDED\"}");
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
