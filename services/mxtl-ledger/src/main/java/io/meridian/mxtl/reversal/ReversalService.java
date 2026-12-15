package io.meridian.mxtl.reversal;

import io.meridian.mxtl.config.MxtlProperties;
import io.meridian.mxtl.domain.Json;
import io.meridian.mxtl.domain.TxnState;
import io.meridian.mxtl.repo.LedgerRepository;
import io.meridian.mxtl.service.SagaService;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * Operator side of reversals (CH-40 D-CH40-3, CH-36 TBL-CH36-04). A reversal undoes a posting that should not exist
 * and needs NGB's evidence: operations request it four-eyes, NGB's REV record confirms it (ReconService REVERSE), and
 * NGB's written refusal returns the row to the state before the request. Refused outright while NGB's mechanism is
 * unknown (Q-051), while a non-FAILED refund is linked, or on any row that is not COMPLETED or SETTLED.
 */
@Service
public class ReversalService {

    public record Result(int status, String problem, String detail, String state) {}

    private final LedgerRepository ledger;
    private final SagaService sagas;
    private final MxtlProperties props;

    public ReversalService(LedgerRepository ledger, SagaService sagas, MxtlProperties props) {
        this.ledger = ledger;
        this.sagas = sagas;
        this.props = props;
    }

    @Transactional
    public Result request(String mxTxnId, String operator, String approver, String reason) {
        if (!fourEyes(operator, approver)) return new Result(422, "four-eyes", "operator and approver must differ", null);
        if (!props.recon().reversalsAllowed()) {
            return new Result(409, "reversal-mechanism-unknown", "NGB reversal mechanism is unknown (Q-051)", null);
        }
        Optional<LedgerRepository.TxnRow> found = ledger.lockTxn(mxTxnId);
        if (found.isEmpty()) return new Result(404, "not-found", null, null);
        LedgerRepository.TxnRow t = found.get();
        if (t.state() != TxnState.COMPLETED && t.state() != TxnState.SETTLED) {
            return new Result(409, "reversal-not-allowed", "payment is " + t.state(), t.state().name());
        }
        if (t.flagged() != null) return new Result(409, "reversal-not-allowed", "payment is flagged", t.state().name());
        if (ledger.hasLiveRefund(mxTxnId)) {
            return new Result(409, "refund-linked", "a refund is linked; never both (D-CH40-3)", t.state().name());
        }
        if (!ledger.transition(mxTxnId, t.claimVersion(), t.state(), TxnState.REVERSAL_PENDING, null, null)) {
            return new Result(409, "stale", "payment changed; re-read", null);
        }
        Map<String, Object> ev = evidence(operator, approver);
        ev.put("reason", reason);
        ev.put("ngb_ref", t.ngbRef());
        ev.put("mechanism", props.recon().reversalMechanism());
        ledger.journal(mxTxnId, "REVERSAL_REQUESTED", t.state(), TxnState.REVERSAL_PENDING, t.claimVersion(),
                Json.objectString(ev), null);
        ledger.emitPaymentFinal(mxTxnId, TxnState.REVERSAL_PENDING);          // customer status REVERSING
        sagas.onPaymentState(mxTxnId, TxnState.REVERSAL_PENDING);
        return new Result(200, null, null, TxnState.REVERSAL_PENDING.name());
    }

    /** REVERSAL_REFUSED: NGB's written refusal; the row returns to COMPLETED or SETTLED, as before the request. */
    @Transactional
    public Result refuse(String mxTxnId, String operator, String approver, String evidence) {
        if (!fourEyes(operator, approver)) return new Result(422, "four-eyes", "operator and approver must differ", null);
        if (evidence == null || evidence.isBlank()) return new Result(422, "validation", "NGB's refusal is required", null);
        Optional<LedgerRepository.TxnRow> found = ledger.lockTxn(mxTxnId);
        if (found.isEmpty()) return new Result(404, "not-found", null, null);
        LedgerRepository.TxnRow t = found.get();
        if (t.state() != TxnState.REVERSAL_PENDING) {
            return new Result(409, "not-reversal-pending", "payment is " + t.state(), t.state().name());
        }
        TxnState back = ledger.stateBeforeReversal(mxTxnId).orElse(TxnState.COMPLETED);
        if (!ledger.transition(mxTxnId, t.claimVersion(), TxnState.REVERSAL_PENDING, back, null, null)) {
            return new Result(409, "stale", "payment changed; re-read", null);
        }
        Map<String, Object> ev = evidence(operator, approver);
        ev.put("ngb_refusal", evidence);
        ledger.journal(mxTxnId, "REVERSAL_REFUSED", TxnState.REVERSAL_PENDING, back, t.claimVersion(),
                Json.objectString(ev), null);
        ledger.emitPaymentFinal(mxTxnId, TxnState.COMPLETED);                 // customer status COMPLETED again
        return new Result(200, null, null, back.name());
    }

    /**
     * REVERSAL_CONFIRMED by operations (TBL-CH40-02 "Finished by"): REVERSAL_PENDING -> REVERSED on NGB's letter, or
     * citing NGB's REV record of this payment (UNEXPECTED_REVERSAL resolution, TBL-CH40-06). Four-eyes.
     */
    @Transactional
    public Result confirm(String mxTxnId, String operator, String approver, String letter, Long recordFileId, Integer recordNo) {
        if (!fourEyes(operator, approver)) return new Result(422, "four-eyes", "operator and approver must differ", null);
        boolean hasLetter = letter != null && !letter.isBlank();
        if (!hasLetter && recordFileId == null) {
            return new Result(422, "evidence", "NGB's letter or REV record is required (D-CH40-3)", null);
        }
        Optional<LedgerRepository.TxnRow> found = ledger.lockTxn(mxTxnId);
        if (found.isEmpty()) return new Result(404, "not-found", null, null);
        LedgerRepository.TxnRow t = found.get();
        if (t.state() != TxnState.REVERSAL_PENDING) {
            return new Result(409, "not-reversal-pending", "payment is " + t.state(), t.state().name());
        }
        if (recordFileId != null && !ledger.isReversalRecord(t.e2eId(), recordFileId, recordNo == null ? 0 : recordNo)) {
            return new Result(422, "evidence", "the cited record is not NGB's REV record of this payment", null);
        }
        if (!ledger.transition(mxTxnId, t.claimVersion(), TxnState.REVERSAL_PENDING, TxnState.REVERSED, null, null)) {
            return new Result(409, "stale", "payment changed; re-read", null);
        }
        Map<String, Object> ev = evidence(operator, approver);
        ev.put("evidence_type", hasLetter ? "NGB_LETTER" : "REV_RECORD");
        if (hasLetter) ev.put("ngb_letter", letter);
        if (recordFileId != null) {
            ev.put("record_file_id", recordFileId);
            ev.put("record_no", recordNo == null ? 0 : recordNo);
        }
        ledger.journal(mxTxnId, "REVERSAL_CONFIRMED", TxnState.REVERSAL_PENDING, TxnState.REVERSED, t.claimVersion(),
                Json.objectString(ev), null);
        ledger.emitPaymentFinal(mxTxnId, TxnState.REVERSED);
        sagas.onPaymentState(mxTxnId, TxnState.REVERSED);
        return new Result(200, null, null, TxnState.REVERSED.name());
    }

    private static boolean fourEyes(String operator, String approver) {
        return operator != null && approver != null && !operator.isBlank() && !approver.isBlank()
                && !operator.equals(approver);
    }

    private static Map<String, Object> evidence(String operator, String approver) {
        Map<String, Object> ev = new LinkedHashMap<>();
        ev.put("operator", operator);
        ev.put("approver", approver);
        return ev;
    }
}
