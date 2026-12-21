package io.meridian.mxtl.dr;

import io.meridian.mxtl.recon.LostWindowService;
import io.meridian.mxtl.repo.LedgerRepository;
import java.math.BigDecimal;
import java.sql.Timestamp;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.time.ZonedDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * The DR lost-window register (CH-40 §6.3, TBL-CH40-07; D-CH33-3). Entries come from Orbit Pay's list (or DC1's copied
 * lost window) after a full-mode failover; each holds its references (`ROW` for a listed mx_txn_id, `REF` for the
 * partner reference; TBL-CH36-09). Reconciliation proposes, people decide:
 * <ul>
 *   <li>listed mx_txn_id and a settlement record with its e2e_id -> MATCHED (the UNMATCHED_BANK_RECORD break joins);</li>
 *   <li>listed without mx_txn_id and exactly one unmatched record of equal amount, currency and creditor at a plausible
 *       date -> CANDIDATE;</li>
 *   <li>nothing by T+1 10:00 -> ESCALATED, the hold kept (never released by default);</li>
 *   <li>Present (cites the record) or Absent (finality window passed, NGB's window report or letter, still no record)
 *       only four-eyes, operator and approver both verified; the holds end with the entry.</li>
 * </ul>
 * An unlisted MXE record stays UNMATCHED_BANK_RECORD and is never re-sent (D-CH33-3 (4)). Recreating the row and the
 * DR attempt are runbook steps (M11). Holds are enforced elsewhere (P-010, extending D-011/D-016/D-021): the accept
 * path refuses a held key or reference with 409 dr-hold (LedgerRepository.drHeld), claims and re-drive skip held rows,
 * and the runbook's resume leaves them held until their entry ends.
 */
@Service
public class DrRegisterService {

    private static final Logger log = LoggerFactory.getLogger(DrRegisterService.class);
    private static final ZoneOffset NGB = ZoneOffset.ofHours(3);

    private final JdbcClient jdbc;
    private final LedgerRepository ledger;
    private final LostWindowService calendar;
    private final DrProperties props;

    public DrRegisterService(JdbcClient jdbc, LedgerRepository ledger, LostWindowService calendar, DrProperties props) {
        this.jdbc = jdbc;
        this.ledger = ledger;
        this.calendar = calendar;
        this.props = props;
    }

    public record Entry(String mxTxnId, String clientId, String opPaymentRef, String amount, String currency,
                        String creditorAccount, OffsetDateTime acceptedAt, String idempotencyKey) {
        public Entry(String mxTxnId, String clientId, String opPaymentRef, String amount, String currency,
                     String creditorAccount, OffsetDateTime acceptedAt) {
            this(mxTxnId, clientId, opPaymentRef, amount, currency, creditorAccount, acceptedAt, null);
        }
    }

    public record Result(int status, String problem, String detail, String json) {
        static Result ok(int status, String json) { return new Result(status, null, null, json); }
        static Result fail(int status, String problem, String detail) { return new Result(status, problem, detail, null); }
    }

    // ---------------------------------------------------------------- register

    @Transactional
    public Result register(String declarationId, String source, String operator, String approver, List<Entry> entries) {
        if (blank(declarationId) || entries == null || entries.isEmpty()) return Result.fail(422, "validation", "declaration and entries required");
        if (!List.of("ORBIT_PAY_LIST", "DC1_LOST_WINDOW", "AUDIT_STORE").contains(source)) return Result.fail(422, "validation", "source");
        if (blank(operator) || blank(approver) || operator.equals(approver)) return Result.fail(422, "four-eyes", "operator and approver must differ");
        int fresh = jdbc.sql("""
                INSERT INTO mx_dr_declaration (declaration_id, source, operator, approver) VALUES (:d, :s, :o, :a)
                ON CONFLICT (declaration_id) DO NOTHING""")
                .param("d", declarationId).param("s", source).param("o", operator).param("a", approver).update();
        if (fresh != 1) return Result.fail(409, "declaration-exists", declarationId);
        for (Entry e : entries) {
            if (blank(e.clientId()) || blank(e.opPaymentRef()) || blank(e.creditorAccount()) || e.acceptedAt() == null
                    || blank(e.currency()) || blank(e.amount())) {
                throw new InvalidEntry("client_id, op_payment_ref, amount, currency, creditor_account, accepted_at required");
            }
            if (e.mxTxnId() != null && !e.mxTxnId().matches("^[0-9A-HJKMNP-TV-Z]{26}$")) throw new InvalidEntry("mx_txn_id");
            long minor;
            try {
                minor = new BigDecimal(e.amount()).movePointRight(ledger.currencyExponent(e.currency())).longValueExact();
            } catch (RuntimeException ex) {
                throw new InvalidEntry("amount " + e.amount() + " " + e.currency());
            }
            boolean inLedger = jdbc.sql("""
                    SELECT EXISTS (SELECT 1 FROM mx_transaction
                                    WHERE mx_txn_id = CAST(:id AS char(26)) OR (client_id = :c AND op_payment_ref = :r))""")
                    .param("id", e.mxTxnId()).param("c", e.clientId()).param("r", e.opPaymentRef()).query(Boolean.class).single();
            String status = inLedger ? "IN_LEDGER" : "OPEN";
            Long id = jdbc.sql("""
                    INSERT INTO mx_lost_window (declaration_id, listed_mx_txn_id, client_id, op_payment_ref, amount_minor,
                                                currency, creditor_account, accepted_at, status, idempotency_key)
                    VALUES (:d, :id, :c, :r, :a, :cur, :cr, :at, :st, :k) RETURNING entry_id""")
                    .param("d", declarationId).param("id", e.mxTxnId()).param("c", e.clientId()).param("r", e.opPaymentRef())
                    .param("a", minor).param("cur", e.currency()).param("cr", e.creditorAccount())
                    .param("at", Timestamp.from(e.acceptedAt().toInstant())).param("st", status).param("k", e.idempotencyKey())
                    .query(Long.class).single();
            event(id, null, status, operator, "{\"declaration_id\":\"" + esc(declarationId) + "\",\"approver\":\"" + esc(approver) + "\"}");
            if (!inLedger) {
                if (e.mxTxnId() != null) hold(id, "ROW", e.mxTxnId());
                hold(id, "REF", e.clientId() + ":" + e.opPaymentRef());
                if (e.idempotencyKey() != null && !e.idempotencyKey().isBlank()) {
                    hold(id, "KEY", e.clientId() + ":" + e.idempotencyKey().trim().toLowerCase(java.util.Locale.ROOT));
                }
            }
        }
        return Result.ok(201, declarationView(declarationId));
    }

    /** A malformed entry rolls the whole declaration back (one list, one transaction). */
    public static final class InvalidEntry extends RuntimeException {
        public InvalidEntry(String m) { super(m, null, false, false); }
    }

    private void hold(long entryId, String kind, String value) {
        jdbc.sql("""
                INSERT INTO mx_dr_hold (entry_id, kind, hold_value) VALUES (:e, :k, :v)
                ON CONFLICT (kind, hold_value) WHERE status = 'HELD' DO NOTHING""")
                .param("e", entryId).param("k", kind).param("v", value).update();
    }

    // ---------------------------------------------------------------- match (reconciliation side)

    public record MatchResult(int matched, int candidates, int escalated) {}

    @Scheduled(fixedDelayString = "${mxtl.recon.interval}", initialDelay = 30_000)
    public void scheduled() {
        if (!props.enabled()) return;
        try {
            MatchResult r = match(Instant.now());
            if (r.matched() + r.candidates() + r.escalated() > 0) {
                log.info("DR lost-window register: {} matched, {} candidates, {} escalated", r.matched(), r.candidates(), r.escalated());
            }
        } catch (RuntimeException e) {
            log.error("DR lost-window matching failed; next run repeats it", e);
        }
    }

    @Transactional
    public MatchResult match(Instant now) {
        int matched = 0, candidates = 0, escalated = 0;
        // Listed mx_txn_id: a settlement record with the derived e2e_id (D-025).
        List<Object[]> listed = jdbc.sql("""
                SELECT e.entry_id, e.status, r.file_id, r.rec_no, r.e2e_id
                  FROM mx_lost_window e
                  JOIN LATERAL (SELECT file_id, rec_no, e2e_id FROM mx_settlement_record r
                                 WHERE r.e2e_id = 'MXE' || e.listed_mx_txn_id AND r.rec_type = 'POST'
                                   AND r.outcome IS NOT NULL        -- reconciled: its break (if any) exists
                                 ORDER BY file_id, rec_no LIMIT 1) r ON true
                 WHERE e.status IN ('OPEN', 'ESCALATED') AND e.listed_mx_txn_id IS NOT NULL
                 FOR UPDATE OF e""")
                .query((rs, i) -> new Object[] {rs.getLong(1), rs.getString(2), rs.getLong(3), rs.getInt(4), rs.getString(5)}).list();
        for (Object[] m : listed) {
            propose((Long) m[0], (String) m[1], "MATCHED", (Long) m[2], (Integer) m[3], (String) m[4]);
            matched++;
        }
        // Listed without mx_txn_id: exactly one unmatched record of equal amount, currency and creditor.
        List<Object[]> open = jdbc.sql("""
                SELECT e.entry_id, e.status,
                       (SELECT count(*) FROM mx_settlement_record r WHERE %s) AS n,
                       (SELECT r.file_id || ':' || r.rec_no || ':' || r.e2e_id FROM mx_settlement_record r WHERE %s
                         ORDER BY r.file_id, r.rec_no LIMIT 1) AS first
                  FROM mx_lost_window e
                 WHERE e.status IN ('OPEN', 'ESCALATED') AND e.listed_mx_txn_id IS NULL
                 FOR UPDATE OF e""".formatted(CANDIDATE, CANDIDATE))
                .param("pd", props.plausibleDays())
                .query((rs, i) -> new Object[] {rs.getLong(1), rs.getString(2), rs.getInt(3), rs.getString(4)}).list();
        for (Object[] o : open) {
            if ((Integer) o[2] != 1) continue;                     // none, or ambiguous: people decide
            String[] f = ((String) o[3]).split(":", 3);
            propose((Long) o[0], (String) o[1], "CANDIDATE", Long.parseLong(f[0]), Integer.parseInt(f[1]), f[2]);
            candidates++;
        }
        // Nothing by T+1 10:00 (next NGB business day): escalate, keep the holds.
        List<Object[]> due = jdbc.sql("SELECT entry_id, accepted_at FROM mx_lost_window WHERE status = 'OPEN' FOR UPDATE")
                .query((rs, i) -> new Object[] {rs.getLong(1), rs.getObject(2, OffsetDateTime.class)}).list();
        for (Object[] d : due) {
            OffsetDateTime at = (OffsetDateTime) d[1];
            ZonedDateTime deadline = ZonedDateTime.of(calendar.nextBusinessDay(at.atZoneSameInstant(NGB).toLocalDate()),
                    props.escalateTime(), NGB);
            if (!now.isAfter(deadline.toInstant())) continue;
            jdbc.sql("UPDATE mx_lost_window SET status = 'ESCALATED', escalated_at = now() WHERE entry_id = :e")
                    .param("e", (Long) d[0]).update();
            event((Long) d[0], "OPEN", "ESCALATED", "reconciliation", "{\"reason\":\"nothing by T+1 10:00\"}");
            escalated++;
        }
        // A record's UNMATCHED_BANK_RECORD break joins its entry (CH-40 §6.3), also when it was opened later.
        jdbc.sql("""
                UPDATE mx_lost_window e SET break_id = b.break_id
                  FROM mx_recon_break b
                 WHERE e.break_id IS NULL AND e.e2e_id IS NOT NULL AND b.e2e_id = e.e2e_id
                   AND b.break_type = 'UNMATCHED_BANK_RECORD'""").update();
        return new MatchResult(matched, candidates, escalated);
    }

    /** Unmatched POST records that could be entry {@code e}'s payment and that no other entry cites. */
    private static final String CANDIDATE = """
            r.rec_type = 'POST' AND r.outcome = 'UNMATCHED' AND r.amount_minor = e.amount_minor
            AND r.currency = e.currency AND r.creditor_account = e.creditor_account
            AND r.booking_date BETWEEN CAST(e.accepted_at AT TIME ZONE 'UTC' AS date) - 1
                                   AND CAST(e.accepted_at AT TIME ZONE 'UTC' AS date) + CAST(:pd AS int)
            AND NOT EXISTS (SELECT 1 FROM mx_lost_window o WHERE o.entry_id <> e.entry_id
                              AND o.record_file_id = r.file_id AND o.record_no = r.rec_no
                              AND o.status IN ('MATCHED', 'CANDIDATE', 'PRESENT'))""";

    private void propose(long id, String was, String to, long fileId, int recNo, String e2e) {
        Long breakId = jdbc.sql("""
                SELECT break_id FROM mx_recon_break WHERE e2e_id = :e AND break_type = 'UNMATCHED_BANK_RECORD'
                 ORDER BY break_id LIMIT 1""").param("e", e2e).query(Long.class).optional().orElse(null);
        jdbc.sql("""
                UPDATE mx_lost_window SET status = :s, record_file_id = :f, record_no = :n, e2e_id = :e, break_id = :b
                 WHERE entry_id = :id""")
                .param("s", to).param("f", fileId).param("n", recNo).param("e", e2e).param("b", breakId).param("id", id).update();
        event(id, was, to, "reconciliation", "{\"record_file_id\":" + fileId + ",\"record_no\":" + recNo + ",\"e2e_id\":\"" + esc(e2e) + "\"}");
    }

    // ---------------------------------------------------------------- release (four-eyes)

    record Row(long id, String status, String listed, long minor, String currency, String creditor, OffsetDateTime acceptedAt) {}

    private Optional<Row> lock(long id) {
        return jdbc.sql("""
                SELECT entry_id, status, listed_mx_txn_id, amount_minor, currency, creditor_account, accepted_at
                  FROM mx_lost_window WHERE entry_id = :id FOR UPDATE""").param("id", id)
                .query((rs, i) -> new Row(rs.getLong(1), rs.getString(2), rs.getString(3), rs.getLong(4), rs.getString(5),
                        rs.getString(6), rs.getObject(7, OffsetDateTime.class)))
                .optional();
    }

    /** Present: the cited settlement record is this payment (TBL-CH40-07 rows 1 and 2). */
    @Transactional
    public Result present(long id, String operator, String approver, Long fileId, Integer recNo) {
        if (blank(operator) || blank(approver) || operator.equals(approver)) return Result.fail(422, "four-eyes", "operator and approver must differ");
        if (fileId == null || recNo == null) return Result.fail(422, "evidence-required", "record_file_id and record_no");
        Optional<Row> found = lock(id);
        if (found.isEmpty()) return Result.fail(404, "not-found", null);
        Row e = found.get();
        if (!List.of("OPEN", "MATCHED", "CANDIDATE", "ESCALATED").contains(e.status())) return Result.fail(409, "entry-state", e.status());
        Optional<Object[]> rec = jdbc.sql("""
                SELECT e2e_id, outcome, amount_minor, currency, creditor_account FROM mx_settlement_record
                 WHERE file_id = :f AND rec_no = :n AND rec_type = 'POST'""")
                .param("f", fileId).param("n", recNo)
                .query((rs, i) -> new Object[] {rs.getString(1), rs.getString(2), rs.getLong(3), rs.getString(4), rs.getString(5)})
                .optional();
        if (rec.isEmpty()) return Result.fail(422, "record-unknown", fileId + "/" + recNo);
        Object[] r = rec.get();
        String e2e = (String) r[0];
        if (e.listed() != null) {
            if (!e2e.equals("MXE" + e.listed())) return Result.fail(422, "record-mismatch", "record is not this mx_txn_id");
        } else if (!"UNMATCHED".equals(r[1]) || (Long) r[2] != e.minor() || !e.currency().equals(r[3]) || !e.creditor().equals(r[4])) {
            return Result.fail(422, "record-mismatch", "amount, currency, creditor or outcome differ");
        }
        boolean cited = jdbc.sql("""
                SELECT EXISTS (SELECT 1 FROM mx_lost_window WHERE entry_id <> :id AND record_file_id = :f AND record_no = :n
                                 AND status = 'PRESENT')""")
                .param("id", id).param("f", fileId).param("n", recNo).query(Boolean.class).single();
        if (cited) return Result.fail(409, "record-cited", "another entry is Present on this record");
        String evidence = "{\"record_file_id\":" + fileId + ",\"record_no\":" + recNo + ",\"e2e_id\":\"" + esc(e2e) + "\"}";
        jdbc.sql("""
                UPDATE mx_lost_window SET status = 'PRESENT', record_file_id = :f, record_no = :n, e2e_id = :e,
                       resolved_mx_txn_id = CAST(substr(:e, 4) AS char(26)), evidence = CAST(:ev AS jsonb),
                       operator = :o, approver = :a, closed_at = now(),
                       break_id = coalesce(break_id, (SELECT break_id FROM mx_recon_break WHERE e2e_id = :e
                                                        AND break_type = 'UNMATCHED_BANK_RECORD' ORDER BY break_id LIMIT 1))
                 WHERE entry_id = :id""")
                .param("f", fileId).param("n", recNo).param("e", e2e).param("ev", evidence)
                .param("o", operator).param("a", approver).param("id", id).update();
        release(id, "PRESENT", evidence, operator, approver);
        event(id, e.status(), "PRESENT", operator, "{\"approver\":\"" + esc(approver) + "\"," + evidence.substring(1));
        return Result.ok(200, view(id));
    }

    /** Absent: the finality window passed, NGB's window report or letter says so, and still no record (row 3). */
    @Transactional
    public Result absent(long id, String operator, String approver, String ngbLetter, Instant now) {
        if (blank(operator) || blank(approver) || operator.equals(approver)) return Result.fail(422, "four-eyes", "operator and approver must differ");
        if (blank(ngbLetter)) return Result.fail(422, "evidence-required", "NGB's window report or letter");
        Optional<Row> found = lock(id);
        if (found.isEmpty()) return Result.fail(404, "not-found", null);
        Row e = found.get();
        if (List.of("MATCHED", "CANDIDATE").contains(e.status())) return Result.fail(409, "present-in-file", "a settlement record matches");
        if (!List.of("OPEN", "ESCALATED").contains(e.status())) return Result.fail(409, "entry-state", e.status());
        Instant end = e.acceptedAt().toInstant().plus(props.finality());
        if (now.isBefore(end)) return Result.fail(409, "finality-window", "Absent only after " + end);
        boolean record = e.listed() != null
                ? jdbc.sql("SELECT EXISTS (SELECT 1 FROM mx_settlement_record WHERE e2e_id = :e AND rec_type = 'POST')")
                        .param("e", "MXE" + e.listed()).query(Boolean.class).single()
                : jdbc.sql("SELECT EXISTS (SELECT 1 FROM mx_settlement_record r, mx_lost_window e WHERE e.entry_id = :id AND "
                        + CANDIDATE + ")").param("id", id).param("pd", props.plausibleDays()).query(Boolean.class).single();
        if (record) return Result.fail(409, "present-in-file", "a settlement record matches");
        String evidence = "{\"ngb_letter\":\"" + esc(ngbLetter) + "\",\"finality_window_end\":\"" + end + "\"}";
        jdbc.sql("""
                UPDATE mx_lost_window SET status = 'ABSENT', evidence = CAST(:ev AS jsonb), operator = :o, approver = :a,
                       closed_at = now() WHERE entry_id = :id""")
                .param("ev", evidence).param("o", operator).param("a", approver).param("id", id).update();
        release(id, "ABSENT", evidence, operator, approver);
        event(id, e.status(), "ABSENT", operator, "{\"approver\":\"" + esc(approver) + "\"," + evidence.substring(1));
        return Result.ok(200, view(id));
    }

    private void release(long id, String outcome, String evidence, String operator, String approver) {
        jdbc.sql("""
                UPDATE mx_dr_hold SET status = 'RELEASED', outcome = :out, evidence = CAST(:ev AS jsonb),
                       operator = :o, approver = :a, released_at = now()
                 WHERE entry_id = :id AND status = 'HELD'""")
                .param("out", outcome).param("ev", evidence).param("o", operator).param("a", approver).param("id", id).update();
    }

    // ---------------------------------------------------------------- reads, events

    public Optional<String> get(long id) {
        return jdbc.sql("SELECT entry_id FROM mx_lost_window WHERE entry_id = :id").param("id", id)
                .query(Long.class).optional().map(this::view);
    }

    public String list(String status) {
        return jdbc.sql("""
                SELECT coalesce(json_agg(json_build_object('entry_id', entry_id, 'declaration_id', declaration_id,
                         'listed_mx_txn_id', listed_mx_txn_id, 'op_payment_ref', op_payment_ref, 'status', status,
                         'record_file_id', record_file_id, 'record_no', record_no) ORDER BY entry_id), '[]'::json)::text
                  FROM mx_lost_window WHERE CAST(:s AS text) IS NULL OR status = CAST(:s AS text)""")
                .param("s", status).query(String.class).single();
    }

    private String view(long id) {
        return jdbc.sql("""
                SELECT json_build_object('entry_id', e.entry_id, 'declaration_id', e.declaration_id,
                         'listed_mx_txn_id', e.listed_mx_txn_id, 'client_id', e.client_id, 'op_payment_ref', e.op_payment_ref,
                         'amount_minor', e.amount_minor, 'currency', e.currency, 'creditor_account', e.creditor_account,
                         'accepted_at', e.accepted_at, 'status', e.status, 'record_file_id', e.record_file_id,
                         'record_no', e.record_no, 'break_id', e.break_id, 'e2e_id', e.e2e_id,
                         'resolved_mx_txn_id', e.resolved_mx_txn_id, 'evidence', e.evidence, 'operator', e.operator,
                         'approver', e.approver, 'closed_at', e.closed_at,
                         'holds', (SELECT coalesce(json_agg(json_build_object('kind', h.kind, 'value', h.hold_value,
                                     'status', h.status, 'outcome', h.outcome) ORDER BY h.hold_id), '[]'::json)
                                     FROM mx_dr_hold h WHERE h.entry_id = e.entry_id))::text
                  FROM mx_lost_window e WHERE e.entry_id = :id""").param("id", id).query(String.class).single();
    }

    private String declarationView(String declarationId) {
        List<Long> ids = jdbc.sql("SELECT entry_id FROM mx_lost_window WHERE declaration_id = :d ORDER BY entry_id")
                .param("d", declarationId).query(Long.class).list();
        List<String> parts = new ArrayList<>();
        for (Long i : ids) parts.add(view(i));
        return "{\"declaration_id\":\"" + esc(declarationId) + "\",\"entries\":[" + String.join(",", parts) + "]}";
    }

    private void event(long id, String from, String to, String actor, String note) {
        jdbc.sql("""
                INSERT INTO mx_lost_window_event (entry_id, from_status, to_status, actor, note)
                VALUES (:e, :f, :t, :a, CAST(:n AS jsonb))""")
                .param("e", id).param("f", from).param("t", to).param("a", actor).param("n", note).update();
    }

    private static boolean blank(String s) {
        return s == null || s.isBlank();
    }

    private static String esc(String s) {
        StringBuilder b = new StringBuilder();
        for (char c : s.toCharArray()) {
            switch (c) {
                case '"' -> b.append("\\\"");
                case '\\' -> b.append("\\\\");
                default -> { if (c < 0x20) b.append(String.format("\\u%04x", (int) c)); else b.append(c); }
            }
        }
        return b.toString();
    }
}
