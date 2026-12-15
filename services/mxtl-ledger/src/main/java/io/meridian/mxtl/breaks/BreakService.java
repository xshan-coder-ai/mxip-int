package io.meridian.mxtl.breaks;

import io.meridian.mxtl.domain.Json;
import io.meridian.mxtl.domain.TxnState;
import io.meridian.mxtl.repo.LedgerRepository;
import io.meridian.mxtl.service.SagaService;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * The break workflow (CH-40 §6, TBL-CH40-06, FIG-CH40-02). Breaks are owned, timed, evidenced and closed four-eyes;
 * a payment leaves RECON_EXCEPTION only through {@link #approve}/{@link #approveWriteOff}, which apply
 * {@code mx_resolve}: a MANUAL_RESOLUTION to the state the payment's own evidence proves (CH-36 TBL-CH36-04).
 *
 * <pre>
 *   OPEN / ESCALATED --acknowledge--> INVESTIGATING --bank-query--> BANK_QUERY --bank-answer--> INVESTIGATING
 *   INVESTIGATING --propose--> PROPOSED --approve (approver != operator, mx_resolve)--> CLOSED
 *                                       --reject--> INVESTIGATING
 *   INVESTIGATING --propose-write-off--> WRITE_OFF_PROPOSED --two finance approvers--> CLOSED (WRITTEN_OFF)
 *   TIMING --later record matches--> CLOSED (AUTO_MATCHED, ReconService); TIMING --tolerance--> OPEN
 *   OPEN / INVESTIGATING / BANK_QUERY --due time passed--> ESCALATED (ReconService)
 * </pre>
 */
@Service
public class BreakService {

    /** {@code json} is the break's view, built in SQL (MXTL's Json writer is flat on purpose, D-CH37-4). */
    public record Result(int status, String problem, String detail, String json) {
        static Result ok(String json) { return new Result(200, null, null, json); }
        static Result fail(int status, String problem, String detail) { return new Result(status, problem, detail, null); }
    }

    /** Evidence an operator cites: NGB's letter, a settlement record (REV or POST) of this payment, a note. */
    public record Evidence(String ngbLetter, Long recordFileId, Integer recordNo, String note) {
        boolean empty() {
            return blank(ngbLetter) && recordFileId == null && blank(note);
        }

        /** Flat keys: journal and event evidence stay one level deep. */
        Map<String, Object> asMap() {
            Map<String, Object> m = new LinkedHashMap<>();
            if (!blank(ngbLetter)) m.put("ngb_letter", ngbLetter);
            if (recordFileId != null) {
                m.put("record_file_id", recordFileId);
                m.put("record_no", recordNo == null ? 0 : recordNo);
            }
            if (!blank(note)) m.put("note", note);
            return m;
        }
    }

    record Brk(long id, String type, String status, String mxTxnId, String e2e, String operator, String resolution,
               String target, Evidence proposed) {}

    private static final Set<String> RESOLUTIONS = Set.of("MANUAL_RESOLUTION", "NO_STATE_CHANGE");

    private final JdbcClient jdbc;
    private final LedgerRepository ledger;
    private final SagaService sagas;

    public BreakService(JdbcClient jdbc, LedgerRepository ledger, SagaService sagas) {
        this.jdbc = jdbc;
        this.ledger = ledger;
        this.sagas = sagas;
    }

    // ------------------------------------------------------------------ lifecycle

    @Transactional
    public Result acknowledge(long id, String actor) {
        if (blank(actor)) return Result.fail(422, "validation", "actor required");
        return move(id, Set.of("OPEN", "ESCALATED"), "INVESTIGATING", actor, Map.of("event", "acknowledged"));
    }

    @Transactional
    public Result bankQuery(long id, String actor, String note) {
        if (blank(actor) || blank(note)) return Result.fail(422, "validation", "actor and the NGB case reference required");
        return move(id, Set.of("INVESTIGATING"), "BANK_QUERY", actor, Map.of("ngb_case", note));
    }

    @Transactional
    public Result bankAnswer(long id, String actor, String letter) {
        if (blank(actor) || blank(letter)) return Result.fail(422, "validation", "actor and NGB's answer required");
        Result r = move(id, Set.of("BANK_QUERY"), "INVESTIGATING", actor, Map.of("ngb_letter", letter));
        if (r.status() == 200) {
            jdbc.sql("""
                    UPDATE mx_recon_break SET evidence = coalesce(evidence, '{}'::jsonb)
                           || jsonb_build_object('ngb_answers', coalesce(evidence -> 'ngb_answers', '[]'::jsonb) || to_jsonb(CAST(:l AS text)))
                     WHERE break_id = :id""").param("l", letter).param("id", id).update();
        }
        return r;
    }

    /** INVESTIGATING -> PROPOSED: a resolution with typed evidence, checked now and again at approval. */
    @Transactional
    public Result propose(long id, String operator, String resolution, String target, Evidence ev) {
        if (blank(operator)) return Result.fail(422, "validation", "operator required");
        if (!RESOLUTIONS.contains(resolution)) return Result.fail(422, "validation", "resolution: " + RESOLUTIONS);
        if (ev == null || ev.empty()) return Result.fail(422, "validation", "evidence required (letter, record or note)");
        Optional<Brk> found = lock(id);
        if (found.isEmpty()) return Result.fail(404, "not-found", null);
        Brk b = found.get();
        if (!"INVESTIGATING".equals(b.status())) return Result.fail(409, "break-state", "break is " + b.status());
        Result check = checkTarget(b, resolution, target, ev);
        if (check != null) return check;
        set(id, "PROPOSED", operator, resolution, target, ev);
        event(id, "INVESTIGATING", "PROPOSED", operator, proposal(resolution, target, ev));
        return Result.ok(view(id));
    }

    /** PROPOSED -> CLOSED by an approver who is not the operator (T40-20); applies mx_resolve. */
    @Transactional
    public Result approve(long id, String approver) {
        Optional<Brk> found = lock(id);
        if (found.isEmpty()) return Result.fail(404, "not-found", null);
        Brk b = found.get();
        if (!"PROPOSED".equals(b.status())) return Result.fail(409, "break-state", "break is " + b.status());
        if (blank(approver) || approver.equals(b.operator())) {
            return Result.fail(422, "four-eyes", "the approver must not be the operator");
        }
        Result applied = resolve(b, b.operator(), approver, null);
        if (applied != null) return applied;
        close(id, approver, null);
        event(id, "PROPOSED", "CLOSED", approver, Map.of("approver", approver, "operator", b.operator()));
        return Result.ok(view(id));
    }

    @Transactional
    public Result reject(long id, String approver, String reason) {
        Optional<Brk> found = lock(id);
        if (found.isEmpty()) return Result.fail(404, "not-found", null);
        Brk b = found.get();
        if (blank(approver) || approver.equals(b.operator())) return Result.fail(422, "four-eyes", "the approver must not be the operator");
        Set<String> from = Set.of("PROPOSED", "WRITE_OFF_PROPOSED");
        if (!from.contains(b.status())) return Result.fail(409, "break-state", "break is " + b.status());
        jdbc.sql("UPDATE mx_recon_break SET status = 'INVESTIGATING' WHERE break_id = :id").param("id", id).update();
        event(id, b.status(), "INVESTIGATING", approver, Map.of("rejected", reason == null ? "" : reason));
        return Result.ok(view(id));
    }

    /** INVESTIGATING -> WRITE_OFF_PROPOSED: recovery failed; finance decides (CH-40 §6.2). */
    @Transactional
    public Result proposeWriteOff(long id, String operator, String target, Evidence ev) {
        if (blank(operator)) return Result.fail(422, "validation", "operator required");
        if (ev == null || ev.empty()) return Result.fail(422, "validation", "evidence required (letter, record or note)");
        Optional<Brk> found = lock(id);
        if (found.isEmpty()) return Result.fail(404, "not-found", null);
        Brk b = found.get();
        if (!"INVESTIGATING".equals(b.status())) return Result.fail(409, "break-state", "break is " + b.status());
        String resolution = target == null ? "NO_STATE_CHANGE" : "MANUAL_RESOLUTION";
        Result check = checkTarget(b, resolution, target, ev);
        if (check != null) return check;
        set(id, "WRITE_OFF_PROPOSED", operator, "WRITTEN_OFF", target, ev);
        event(id, "INVESTIGATING", "WRITE_OFF_PROPOSED", operator, proposal("WRITTEN_OFF", target, ev));
        return Result.ok(view(id));
    }

    /** WRITE_OFF_PROPOSED -> CLOSED (WRITTEN_OFF): two finance approvers, both distinct from the operator. */
    @Transactional
    public Result approveWriteOff(long id, String approver, String approver2) {
        Optional<Brk> found = lock(id);
        if (found.isEmpty()) return Result.fail(404, "not-found", null);
        Brk b = found.get();
        if (!"WRITE_OFF_PROPOSED".equals(b.status())) return Result.fail(409, "break-state", "break is " + b.status());
        if (blank(approver) || blank(approver2) || approver.equals(approver2)
                || approver.equals(b.operator()) || approver2.equals(b.operator())) {
            return Result.fail(422, "four-eyes", "a write-off needs two finance approvers, distinct from the operator");
        }
        Result applied = resolve(b, b.operator(), approver, approver2);
        if (applied != null) return applied;
        close(id, approver, approver2);
        event(id, "WRITE_OFF_PROPOSED", "CLOSED", approver,
                Map.of("approver", approver, "approver2", approver2, "operator", b.operator()));
        return Result.ok(view(id));
    }

    // ------------------------------------------------------------------ mx_resolve

    /** Rules for a proposed state (D-CH40-2, D-CH40-3, CH-36 TBL-CH36-04); null when acceptable. */
    private Result checkTarget(Brk b, String resolution, String target, Evidence ev) {
        if (target == null) {
            return "MANUAL_RESOLUTION".equals(resolution)
                    ? Result.fail(422, "validation", "MANUAL_RESOLUTION needs a target state") : null;
        }
        if (!"MANUAL_RESOLUTION".equals(resolution) && !"WRITTEN_OFF".equals(resolution)) {
            return Result.fail(422, "validation", "a target state needs resolution MANUAL_RESOLUTION");
        }
        if (b.mxTxnId() == null) return Result.fail(422, "validation", "this break has no payment to resolve");
        TxnState to;
        try {
            to = TxnState.valueOf(target);
        } catch (IllegalArgumentException e) {
            return Result.fail(422, "validation", "unknown target " + target);
        }
        LedgerRepository.TxnRow t = ledger.lockTxn(b.mxTxnId()).orElse(null);
        if (t == null) return Result.fail(404, "not-found", "payment " + b.mxTxnId());
        if (t.flagged() != null) return Result.fail(409, "flagged", "flagged rows close through OP_* four-eyes (CH-38 §5.3)");
        if (t.state() != TxnState.RECON_EXCEPTION) {
            return Result.fail(409, "not-in-exception", "MANUAL_RESOLUTION leaves RECON_EXCEPTION only; payment is " + t.state());
        }
        if (!t.state().canTransitionTo(to)) return Result.fail(409, "transition", t.state() + " -> " + to);
        String recordType = null;
        if (ev.recordFileId() != null) {
            recordType = jdbc.sql("""
                    SELECT rec_type FROM mx_settlement_record WHERE file_id = :f AND rec_no = :n AND e2e_id = :e""")
                    .param("f", ev.recordFileId()).param("n", ev.recordNo() == null ? 0 : ev.recordNo())
                    .param("e", t.e2eId()).query(String.class).optional().orElse(null);
            if (recordType == null) return Result.fail(422, "evidence", "the cited record is not a record of this payment");
        }
        boolean posted = jdbc.sql("SELECT EXISTS (SELECT 1 FROM mx_settlement_record WHERE e2e_id = :e AND rec_type = 'POST')")
                .param("e", t.e2eId()).query(Boolean.class).single();
        boolean letter = !blank(ev.ngbLetter());
        return switch (to) {
            case SETTLED -> posted ? null : Result.fail(422, "evidence", "SETTLED needs NGB's posting record (D-CH40-2)");
            case COMPLETED -> posted || letter ? null : Result.fail(422, "evidence", "COMPLETED needs a posting record or NGB's letter");
            case FAILED -> posted ? Result.fail(422, "evidence", "the file shows a posting: never FAILED (D-CH40-2)")
                    : letter ? null : Result.fail(422, "evidence", "FAILED needs NGB's written confirmation (I1)");
            case REVERSAL_PENDING, REVERSED -> "REV".equals(recordType) || letter ? null
                    : Result.fail(422, "evidence", to + " needs NGB's REV record or letter (D-CH40-3)");
            default -> Result.fail(422, "validation", "target " + to + " is not a resolution state");
        };
    }

    /** mx_resolve: re-checks the proposal under lock and applies it; null on success, else the refusal. */
    private Result resolve(Brk b, String operator, String approver, String approver2) {
        if (b.target() == null) return null;                              // NO_STATE_CHANGE: the break closes only
        Evidence ev = b.proposed();
        Result check = checkTarget(b, "MANUAL_RESOLUTION", b.target(), ev);
        if (check != null) return check;
        LedgerRepository.TxnRow t = ledger.lockTxn(b.mxTxnId()).orElseThrow();
        TxnState to = TxnState.valueOf(b.target());
        String before = ledger.find(t.mxTxnId()).map(LedgerRepository.TxnView::partnerStatus).orElse(null);
        if (!ledger.transition(t.mxTxnId(), t.claimVersion(), TxnState.RECON_EXCEPTION, to, null, null)) {
            return Result.fail(409, "stale", "payment changed; re-read");
        }
        Map<String, Object> j = new LinkedHashMap<>();
        j.put("evidence_type", "MANUAL_RESOLUTION");
        j.put("break_id", b.id());
        j.put("break_type", b.type());
        j.put("resolution", b.resolution());
        j.put("operator", operator);
        j.put("approver", approver);
        if (approver2 != null) j.put("approver2", approver2);
        j.putAll(ev.asMap());
        ledger.journal(t.mxTxnId(), "MANUAL_RESOLUTION", TxnState.RECON_EXCEPTION, to, t.claimVersion(), Json.objectString(j), null);
        String after = to.partnerStatus();
        if (!after.equals(before)) {                                     // customer status changed: webhook (CH-17)
            ledger.emitPaymentFinal(t.mxTxnId(), to == TxnState.SETTLED ? TxnState.COMPLETED : to);
        }
        sagas.onPaymentState(t.mxTxnId(), to);
        return null;
    }

    // ------------------------------------------------------------------ reads and helpers

    public Optional<String> get(long id) {
        return jdbc.sql("SELECT EXISTS (SELECT 1 FROM mx_recon_break WHERE break_id = :id)").param("id", id)
                .query(Boolean.class).single() ? Optional.of(view(id)) : Optional.empty();
    }

    /** All breaks, newest first (RECON queue), optionally by status. */
    public String list(String status) {
        return jdbc.sql("""
                SELECT coalesce(json_agg(json_build_object('break_id', break_id, 'break_type', break_type, 'status', status,
                         'mx_txn_id', mx_txn_id, 'e2e_id', e2e_id, 'owner', owner, 'due_at', due_at,
                         'resolution', resolution, 'proposed_target', proposed_target) ORDER BY break_id DESC), '[]'::json)::text
                  FROM mx_recon_break WHERE CAST(:s AS text) IS NULL OR status = CAST(:s AS text)""")
                .param("s", status).query(String.class).single();
    }

    private String view(long id) {
        return jdbc.sql("""
                SELECT json_build_object('break_id', b.break_id, 'break_type', b.break_type, 'status', b.status,
                         'mx_txn_id', b.mx_txn_id, 'e2e_id', b.e2e_id, 'owner', b.owner, 'due_at', b.due_at,
                         'resolution', b.resolution, 'proposed_target', b.proposed_target,
                         'operator', b.operator, 'approver', b.approver, 'approver2', b.approver2,
                         'evidence', b.evidence, 'closed_at', b.closed_at,
                         'events', (SELECT coalesce(json_agg(json_build_object('from', e.from_status, 'to', e.to_status,
                                       'actor', e.actor, 'at', e.recorded_at) ORDER BY e.id), '[]'::json)
                                      FROM mx_break_event e WHERE e.break_id = b.break_id))::text
                  FROM mx_recon_break b WHERE b.break_id = :id""")
                .param("id", id).query(String.class).single();
    }

    private Result move(long id, Set<String> from, String to, String actor, Map<String, Object> note) {
        Optional<Brk> found = lock(id);
        if (found.isEmpty()) return Result.fail(404, "not-found", null);
        Brk b = found.get();
        if (!from.contains(b.status())) return Result.fail(409, "break-state", "break is " + b.status());
        jdbc.sql("UPDATE mx_recon_break SET status = :s WHERE break_id = :id").param("s", to).param("id", id).update();
        event(id, b.status(), to, actor, note);
        return Result.ok(view(id));
    }

    private void set(long id, String status, String operator, String resolution, String target, Evidence ev) {
        jdbc.sql("""
                UPDATE mx_recon_break
                   SET status = :s, operator = :o, resolution = :r, proposed_target = :t, proposed_at = now(),
                       approver = NULL, approver2 = NULL, proposed_letter = :l, proposed_record_file = :rf,
                       proposed_record_no = :rn, proposed_note = :nt
                 WHERE break_id = :id""")
                .param("s", status).param("o", operator).param("r", resolution).param("t", target)
                .param("l", ev.ngbLetter()).param("rf", ev.recordFileId()).param("rn", ev.recordNo())
                .param("nt", ev.note()).param("id", id).update();
    }

    private void close(long id, String approver, String approver2) {
        jdbc.sql("""
                UPDATE mx_recon_break SET status = 'CLOSED', approver = :a, approver2 = :a2, closed_at = now()
                 WHERE break_id = :id""").param("a", approver).param("a2", approver2).param("id", id).update();
    }

    private void event(long id, String from, String to, String actor, Map<String, Object> note) {
        jdbc.sql("""
                INSERT INTO mx_break_event (break_id, from_status, to_status, actor, note)
                VALUES (:id, :f, :t, :a, CAST(:n AS jsonb))""")
                .param("id", id).param("f", from).param("t", to).param("a", actor)
                .param("n", Json.objectString(note)).update();
    }

    private static Map<String, Object> proposal(String resolution, String target, Evidence ev) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("resolution", resolution);
        m.put("target", target);
        m.putAll(ev.asMap());
        return m;
    }

    private Optional<Brk> lock(long id) {
        return jdbc.sql("""
                SELECT break_id, break_type, status, mx_txn_id, e2e_id, operator, resolution, proposed_target,
                       proposed_letter, proposed_record_file, proposed_record_no, proposed_note
                  FROM mx_recon_break WHERE break_id = :id FOR UPDATE""")
                .param("id", id).query((rs, i) -> new Brk(rs.getLong(1), rs.getString(2), rs.getString(3), rs.getString(4),
                        rs.getString(5), rs.getString(6), rs.getString(7), rs.getString(8),
                        new Evidence(rs.getString(9), (Long) rs.getObject(10, Long.class),
                                (Integer) rs.getObject(11, Integer.class), rs.getString(12)))).optional();
    }

    private static boolean blank(String s) {
        return s == null || s.isBlank();
    }
}
