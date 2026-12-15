package io.meridian.mxtl.service;

import io.meridian.mxtl.config.MxtlProperties;
import io.meridian.mxtl.domain.DispatchOutcome;
import io.meridian.mxtl.domain.TxnState;
import io.meridian.mxtl.repo.LedgerRepository;
import io.meridian.mxtl.domain.Json;
import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.MeterRegistry;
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

    private final Counter saturated;

    public DispatchService(LedgerRepository repo, MxtlProperties props, SagaService sagas, MeterRegistry registry) {
        this.repo = repo;
        this.props = props;
        this.sagas = sagas;
        this.saturated = Counter.builder("mx_dispatch_saturated_total")
                .description("Claims refused because max-in-flight SubmitTransfer calls were open (M20)").register(registry);
    }

    /**
     * claim is empty when refused; quoteExpired then says whether the refusal was an expired quote (409 quote-expired);
     * saturated that the dispatch gate was full (429 dispatch-saturated, nothing journalled, retried by the ledger).
     */
    public record ClaimResult(Optional<LedgerRepository.Claim> claim, boolean quoteExpired, boolean saturated) {

        public ClaimResult(Optional<LedgerRepository.Claim> claim, boolean quoteExpired) {
            this(claim, quoteExpired, false);
        }
    }

    @Transactional
    public ClaimResult claim(String mxTxnId, String correlationId) {
        int max = props.dispatch().maxInFlight();
        if (max > 0) {
            // Dispatch gate (M20, CH-32 §6 2 x C + R <= L): at most max payments between claim and outcome, across every
            // MI node. A refused claim changes nothing (no ATTEMPT_STARTED, still RECEIVED): it is not an attempt, so
            // NOT_SENT/UNKNOWN keep their meaning; the ledger re-triggers it through payment.retry (5 s TTL) as for
            // NOT_SENT, and D-021's re-drive stays the backstop.
            repo.lockDispatchGate();
            Duration window = props.dispatch().inFlightWindow() == null ? Duration.ofSeconds(30) : props.dispatch().inFlightWindow();
            if (repo.countSubmittingSince(window) >= max && repo.claimable(mxTxnId)) {
                saturated.increment();
                // M21: duplicate triggers (a quick re-drive racing a retry) must not multiply: one retry per cycle
                if (!repo.retryScheduledWithin(mxTxnId, Duration.ofSeconds(4))) {
                    Map<String, Object> event = new LinkedHashMap<>();
                    event.put("mx_txn_id", mxTxnId);
                    event.put("correlation_id", correlationId);
                    event.put("reason", "dispatch-saturated");
                    repo.outbox(mxTxnId, "payment.retry", Json.objectString(event));
                }
                return new ClaimResult(Optional.empty(), false, true);
            }
        }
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
