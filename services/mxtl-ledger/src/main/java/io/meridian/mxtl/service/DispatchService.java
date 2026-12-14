package io.meridian.mxtl.service;

import io.meridian.mxtl.config.MxtlProperties;
import io.meridian.mxtl.domain.DispatchOutcome;
import io.meridian.mxtl.domain.TxnState;
import io.meridian.mxtl.repo.LedgerRepository;
import io.meridian.mxtl.domain.Json;
import java.time.Duration;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * Dispatch-side ledger operations called by MI (D-021). The ATTEMPT_STARTED journal row commits
 * before MI calls NGB, so every bank call has a durable record (oracle O1).
 */
@Service
public class DispatchService {

    private final LedgerRepository repo;
    private final MxtlProperties props;

    public DispatchService(LedgerRepository repo, MxtlProperties props) {
        this.repo = repo;
        this.props = props;
    }

    @Transactional
    public Optional<LedgerRepository.Claim> claim(String mxTxnId, String correlationId) {
        Optional<LedgerRepository.Claim> claim = repo.claim(mxTxnId);
        claim.ifPresent(c -> repo.journal(mxTxnId, "ATTEMPT_STARTED", TxnState.RECEIVED, TxnState.SUBMITTING,
                c.claimVersion(), Json.objectString(Map.of("e2e_id", c.e2eId())), correlationId));
        return claim;
    }

    public enum Result { APPLIED, STALE, EVIDENCE_REQUIRED }

    @Transactional
    public Result recordOutcome(String mxTxnId, int claimVersion, DispatchOutcome outcome, String ngbRef,
                                Map<String, String> evidence, String correlationId) {
        Map<String, String> ev = evidence == null ? Map.of() : evidence;
        if (outcome == DispatchOutcome.COMPLETED && (ngbRef == null || ngbRef.isBlank())) {
            // A success without the bank's reference is not proof of posting: treat as ambiguous.
            outcome = DispatchOutcome.AMBIGUOUS;
        }
        String faultCode = ev.get("fault_code");
        if (outcome == DispatchOutcome.REJECTED_BY_BANK && (faultCode == null || faultCode.isBlank())) {
            return Result.EVIDENCE_REQUIRED;   // I1: FAILED only with a definitive evidence type
        }
        TxnState target = outcome.targetState();
        Duration next = target == TxnState.UNKNOWN ? props.inquiry().firstDelay() : null;
        if (!repo.transition(mxTxnId, claimVersion, TxnState.SUBMITTING, target, ngbRef, next)) {
            return Result.STALE;
        }
        repo.journal(mxTxnId, "OUTCOME_" + outcome.name(), TxnState.SUBMITTING, target, claimVersion,
                Json.objectString(ev), correlationId);
        emitIfPartnerVisible(mxTxnId, target);
        return Result.APPLIED;
    }

    void emitIfPartnerVisible(String mxTxnId, TxnState target) {
        if (target == TxnState.COMPLETED || target == TxnState.FAILED) {
            Map<String, Object> event = new LinkedHashMap<>();
            event.put("mx_txn_id", mxTxnId);
            event.put("state", target.name());
            repo.outbox(mxTxnId, "payment.final", Json.objectString(event));
        }
    }
}
