package io.meridian.mxtl.service;

import io.meridian.mxtl.config.MxtlProperties;
import io.meridian.mxtl.domain.TxnState;
import io.meridian.mxtl.repo.LedgerRepository;
import io.meridian.mxtl.domain.Json;
import java.time.Duration;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * UNKNOWN resolution by status inquiry (CH-39). MI's scheduled task leases a batch, asks NGB
 * GetTransferStatus by e2e_id and reports the answer here. Only POSTED or a not-found after the
 * finality window are definitive; anything else is retried with capped exponential backoff.
 */
@Service
public class InquiryService {

    public enum InquiryAnswer { POSTED, NOT_FOUND, PROCESSING, ERROR }

    private final LedgerRepository repo;
    private final DispatchService dispatch;
    private final MxtlProperties props;
    private final SagaService sagas;

    public InquiryService(LedgerRepository repo, DispatchService dispatch, MxtlProperties props, SagaService sagas) {
        this.repo = repo;
        this.dispatch = dispatch;
        this.props = props;
        this.sagas = sagas;
    }

    @Transactional
    public List<LedgerRepository.InquiryItem> lease(int limit) {
        return repo.leaseInquiries(Math.min(Math.max(limit, 1), 50), props.inquiry().lease());
    }

    /** Returns the resulting state, or null when the claim_version is stale or the row is not UNKNOWN. */
    @Transactional
    public TxnState record(String mxTxnId, int claimVersion, InquiryAnswer answer, String ngbRef, String correlationId) {
        // Timing comes from the ledger's own row, never from values echoed by the caller.
        LedgerRepository.InquiryItem ctx = repo.inquiryContext(mxTxnId, claimVersion).orElse(null);
        if (ctx == null) return null;
        int attempts = ctx.attempts();
        long unknownForSeconds = ctx.unknownForSeconds();
        TxnState target = switch (answer) {
            case POSTED -> ngbRef == null || ngbRef.isBlank() ? null : TxnState.COMPLETED;
            case NOT_FOUND -> unknownForSeconds >= props.inquiry().finalityWindow().toSeconds() ? TxnState.FAILED : null;
            case PROCESSING, ERROR -> null;
        };
        if (target == null) {
            repo.rescheduleInquiry(mxTxnId, claimVersion, backoff(attempts));
            repo.journal(mxTxnId, "INQUIRY_" + answer.name(), TxnState.UNKNOWN, TxnState.UNKNOWN, claimVersion,
                    "{}", correlationId);
            return TxnState.UNKNOWN;
        }
        if (!repo.transition(mxTxnId, claimVersion, TxnState.UNKNOWN, target, ngbRef, null)) {
            return null;  // stale: a late response or reconciliation got there first
        }
        Map<String, Object> ev = new LinkedHashMap<>();
        if (target == TxnState.FAILED) {
            ev.put("evidence_type", "NGB_NOT_FOUND_AFTER_FINALITY");
            ev.put("unknown_for_s", unknownForSeconds);
        } else {
            ev.put("evidence_type", "NGB_INQUIRY_POSTED");
            ev.put("ngb_ref", ngbRef);
        }
        String evidence = Json.objectString(ev);
        repo.journal(mxTxnId, "INQUIRY_RESOLVED", TxnState.UNKNOWN, target, claimVersion, evidence, correlationId);
        dispatch.emitIfPartnerVisible(mxTxnId, target);
        sagas.onPaymentState(mxTxnId, target);
        return target;
    }

    Duration backoff(int attempts) {
        long base = props.inquiry().firstDelay().toMillis();
        long ms = base << Math.min(attempts, 10);
        return Duration.ofMillis(Math.min(ms, props.inquiry().backoffMax().toMillis()));
    }
}
