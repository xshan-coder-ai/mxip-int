package io.meridian.mxtl.recon;

import java.time.Duration;
import java.time.Instant;
import java.time.LocalDate;
import java.time.ZoneId;
import java.time.ZonedDateTime;
import java.util.ArrayList;
import java.util.List;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * The lost settlement-window register (M9): business days NGB never delivered, and sequence numbers missing within a
 * business year, each as a P1 LOST_WINDOW break (key {@code LOST_WINDOW:DAY:<date>} or {@code LOST_WINDOW:SEQ:<year>:<n>})
 * that escalates through the normal ageing (ReconService.escalateOverdue) and closes itself, AUTO_MATCHED citing the
 * file, once a regular file for that day or sequence is reconciled (DONE). Re-detection is a no-op. Distinct from
 * CH-40 §6.3's DR lost-window register (TBL-CH40-07, D-CH33-3), which tracks payments, not files.
 */
@Service
public class LostWindowService {

    private static final Logger log = LoggerFactory.getLogger(LostWindowService.class);
    static final String DAY = "LOST_WINDOW:DAY:";
    static final String SEQ = "LOST_WINDOW:SEQ:";

    private final JdbcClient jdbc;
    private final LostWindowProperties props;

    public LostWindowService(JdbcClient jdbc, LostWindowProperties props) {
        this.jdbc = jdbc;
        this.props = props;
    }

    public record Result(int opened, int closed) {}

    @Scheduled(fixedDelayString = "${mxtl.recon.interval}", initialDelay = 25_000)
    public void scheduled() {
        if (!props.enabled()) return;
        try {
            Result r = detect(Instant.now());
            if (r.opened() + r.closed() > 0) log.info("lost windows: {} opened, {} closed", r.opened(), r.closed());
        } catch (RuntimeException e) {
            log.error("lost-window detection failed; next run repeats it", e);
        }
    }

    @Transactional
    public Result detect(Instant now) {
        int closed = close();
        int opened = days(now) + sequences(now);
        return new Result(opened, closed);
    }

    // ---------------------------------------------------------------- days

    private int days(Instant now) {
        ZoneId zone = ZoneId.of(props.zone());
        LocalDate start = props.fromDate();
        if (start == null) {
            start = jdbc.sql("""
                    SELECT min(business_date) FROM mx_settlement_file
                     WHERE replaces IS NULL AND status <> 'QUARANTINED' AND business_date IS NOT NULL""")
                    .query(LocalDate.class).optional().orElse(null);
        }
        if (start == null) return 0;
        LocalDate today = now.atZone(zone).toLocalDate();
        LocalDate first = start.isBefore(today.minusDays(props.horizonDays())) ? today.minusDays(props.horizonDays()) : start;
        List<LocalDate> done = jdbc.sql("""
                SELECT DISTINCT business_date FROM mx_settlement_file
                 WHERE replaces IS NULL AND status = 'DONE' AND business_date >= :f""")
                .param("f", first).query(LocalDate.class).list();
        int opened = 0;
        for (LocalDate d = first; d.isBefore(today); d = d.plusDays(1)) {
            if (!isBusinessDay(d) || done.contains(d)) continue;
            if (!dueAt(d, zone).toInstant().isBefore(now)) continue;
            opened += open(DAY + d, "{\"business_date\":\"" + d + "\"}");
        }
        return opened;
    }

    /** NGB business day: a listed weekday that is not an NGB holiday (M10). */
    public boolean isBusinessDay(LocalDate d) {
        return props.businessDays().contains(d.getDayOfWeek()) && !props.isHoliday(d);
    }

    /** The first NGB business day after {@code d}. */
    public LocalDate nextBusinessDay(LocalDate d) {
        LocalDate next = d.plusDays(1);
        while (!isBusinessDay(next)) next = next.plusDays(1);
        return next;
    }

    /** NGB's deadline for business day {@code d}: {@code deliverBy} on the next business day (CH-40 §4.2). */
    ZonedDateTime dueAt(LocalDate d, ZoneId zone) {
        return ZonedDateTime.of(nextBusinessDay(d), props.deliverByTime(), zone);
    }

    // ---------------------------------------------------------------- sequences (per business year, T40-24)

    private int sequences(Instant now) {
        Duration grace = props.seqGrace() == null ? Duration.ofHours(2) : props.seqGrace();
        Instant arrivedBefore = now.minus(grace);
        List<int[]> years = jdbc.sql("""
                SELECT CAST(EXTRACT(YEAR FROM business_date) AS int), min(file_seq), max(file_seq)
                  FROM mx_settlement_file
                 WHERE replaces IS NULL AND status <> 'QUARANTINED' AND file_seq IS NOT NULL
                 GROUP BY 1 ORDER BY 1""")
                .query((rs, i) -> new int[] {rs.getInt(1), rs.getInt(2), rs.getInt(3)}).list();
        int opened = 0;
        for (int i = 0; i < years.size(); i++) {
            int year = years.get(i)[0];
            int low = i == 0 ? years.get(i)[1] : 1;        // the register's first year starts at its first file
            List<Integer> seen = jdbc.sql("""
                    SELECT file_seq FROM mx_settlement_file
                     WHERE replaces IS NULL AND status <> 'QUARANTINED' AND EXTRACT(YEAR FROM business_date) = :y""")
                    .param("y", year).query(Integer.class).list();
            for (int n = low; n < years.get(i)[2]; n++) {
                if (seen.contains(n)) continue;
                boolean overdue = jdbc.sql("""
                        SELECT EXISTS (SELECT 1 FROM mx_settlement_file
                                        WHERE replaces IS NULL AND status <> 'QUARANTINED' AND file_seq > :n
                                          AND EXTRACT(YEAR FROM business_date) = :y AND received_at < :t)""")
                        .param("n", n).param("y", year).param("t", java.sql.Timestamp.from(arrivedBefore))
                        .query(Boolean.class).single();
                if (overdue) opened += open(SEQ + year + ":" + n, "{\"year\":" + year + ",\"file_seq\":" + n + "}");
            }
        }
        return opened;
    }

    // ---------------------------------------------------------------- register

    private int open(String key, String evidence) {
        return jdbc.sql("""
                WITH b AS (
                  INSERT INTO mx_recon_break (break_key, break_type, owner, due_at, status, evidence)
                  VALUES (:k, 'LOST_WINDOW', 'reconciliation-p1', now() + interval '1 hour', 'OPEN', CAST(:ev AS jsonb))
                  ON CONFLICT (break_key) DO NOTHING RETURNING break_id)
                INSERT INTO mx_break_event (break_id, from_status, to_status, actor)
                SELECT break_id, NULL, 'OPEN', 'reconciliation' FROM b""")
                .param("k", key).param("ev", evidence).update();
    }

    record Hit(long breakId, String was, long fileId, String ngbFileId) {}

    /** A reconciled regular file for the day or the sequence closes the break, from whatever status it reached. */
    private int close() {
        List<Hit> hits = jdbc.sql("""
                SELECT r.break_id, r.status, f.file_id, f.ngb_file_id
                  FROM mx_recon_break r
                  JOIN LATERAL (
                        SELECT file_id, ngb_file_id FROM mx_settlement_file f
                         WHERE f.replaces IS NULL AND f.status = 'DONE'
                           AND ((r.break_key LIKE 'LOST_WINDOW:DAY:%' AND f.business_date = CAST(substr(r.break_key, 17) AS date))
                             OR (r.break_key LIKE 'LOST_WINDOW:SEQ:%'
                                 AND r.break_key = 'LOST_WINDOW:SEQ:' || CAST(EXTRACT(YEAR FROM f.business_date) AS int) || ':' || f.file_seq))
                         ORDER BY f.file_id LIMIT 1) f ON true
                 WHERE r.break_type = 'LOST_WINDOW' AND r.status <> 'CLOSED'
                 ORDER BY r.break_id FOR UPDATE OF r""")
                .query((rs, i) -> new Hit(rs.getLong(1), rs.getString(2), rs.getLong(3), rs.getString(4))).list();
        List<Long> closed = new ArrayList<>();
        for (Hit h : hits) {
            String matched = "{\"matched_file\":{\"file_id\":" + h.fileId() + ",\"ngb_file_id\":\"" + h.ngbFileId() + "\"}}";
            int n = jdbc.sql("""
                    UPDATE mx_recon_break SET status = 'CLOSED', resolution = 'AUTO_MATCHED', closed_at = now(),
                           evidence = coalesce(evidence, '{}'::jsonb) || CAST(:m AS jsonb)
                     WHERE break_id = :b AND status <> 'CLOSED'""")
                    .param("m", matched).param("b", h.breakId()).update();
            if (n == 1) {
                jdbc.sql("""
                        INSERT INTO mx_break_event (break_id, from_status, to_status, actor, note)
                        VALUES (:b, :was, 'CLOSED', 'reconciliation', CAST(:m AS jsonb))""")
                        .param("b", h.breakId()).param("was", h.was()).param("m", matched).update();
                closed.add(h.breakId());
            }
        }
        return closed.size();
    }
}
