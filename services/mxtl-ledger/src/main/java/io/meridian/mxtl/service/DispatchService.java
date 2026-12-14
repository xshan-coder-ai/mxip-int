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
    private final SagaService sagas;

    public DispatchService(LedgerRepository repo, MxtlProperties props, SagaService sagas) {
        this.repo = repo;
        this.props = props;
        this.sagas = sagas;
    }

    /** claim is empty when refused; quoteExpired then says whether the refusal was an expired quote (409 quote-expired). */
    public record ClaimResult(Optional<LedgerRepository.Claim> claim, boolean quoteExpired) {}

    @Transactional
    public ClaimResult claim(String mxTxnId, String correlationId) {
        Optional<LedgerRepository.Claim> claim = repo.claim(mxTxnId);
        claim.ifPresent(c -> repo.journal(mxTxnId, "ATTEMPT_STARTED", TxnState.RECEIVED, TxnState.SUBMITTING,
                c.claimVersion(), Json.objectString(Map.of("e2e_id", c.e2eId())), correlationId));
        if (claim.isPresent()) return new ClaimResult(claim, false);
        // The claim's compare-and-set refuses an expired quote (S5); the same transaction cancels a provably
        // unsent row (CH-45 §4.3). Other payments are untouched (D-021 fence and re-drive as before).
        return new ClaimResult(claim, sagas.expireBeforeDispatch(mxTxnId));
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
        if (outcome == DispatchOutcome.NOT_SENT) {
            scheduleRetry(mxTxnId, correlationId);
        }
        emitIfPartnerVisible(mxTxnId, target);
        sagas.onPaymentState(mxTxnId, target);          // S7: the saga moves in the payment's transaction
        return Result.APPLIED;
    }

    /**
     * Nothing reached NGB, so the payment is retried with the same e2e_id. The ledger owns the retry:
     * MI 4.6's RabbitMQ inbound decides ack/nack when injection returns, before a non-blocking call's
     * response or fault, so a rollback set after the call is ignored (RabbitMQInjectHandler#onMessage).
     * payment.retry is routed to ngb-dispatch.retry (TTL) and dead-letters back as payment.received.
     * Bounded; beyond the bound the D-021 re-drive picks the payment up.
     */
    void scheduleRetry(String mxTxnId, String correlationId) {
        int attempts = repo.countJournal(mxTxnId, "OUTCOME_NOT_SENT");
        if (attempts > props.dispatch().maxNotSentRetries()) {
            return;
        }
        Map<String, Object> event = new LinkedHashMap<>();
        event.put("mx_txn_id", mxTxnId);
        event.put("correlation_id", correlationId);
        event.put("retry", attempts);
        repo.outbox(mxTxnId, "payment.retry", Json.objectString(event));
    }

    void emitIfPartnerVisible(String mxTxnId, TxnState target) {
        repo.emitPaymentFinal(mxTxnId, target);          // payment.final + webhook delivery, same transaction
    }
}
