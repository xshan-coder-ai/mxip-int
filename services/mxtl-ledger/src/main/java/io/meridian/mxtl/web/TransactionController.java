package io.meridian.mxtl.web;

import io.meridian.mxtl.domain.DispatchOutcome;
import io.meridian.mxtl.domain.Json;
import io.meridian.mxtl.domain.TxnState;
import io.meridian.mxtl.repo.LedgerRepository;
import io.meridian.mxtl.service.DispatchService;
import io.meridian.mxtl.service.InquiryService;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.NotBlank;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.springframework.http.HttpHeaders;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

/** Status read (partner-scoped), dispatch claim/outcome and inquiry endpoints used by MI. */
@RestController
@RequestMapping("/v1")
public class TransactionController {

    private final LedgerRepository repo;
    private final DispatchService dispatch;
    private final InquiryService inquiry;

    public TransactionController(LedgerRepository repo, DispatchService dispatch, InquiryService inquiry) {
        this.repo = repo;
        this.dispatch = dispatch;
        this.inquiry = inquiry;
    }

    @GetMapping("/transactions/{id}")
    public ResponseEntity<byte[]> get(@PathVariable String id, @RequestHeader("X-MX-Client-Id") String clientId) {
        return repo.find(id)
                .filter(t -> t.clientId().equals(clientId))   // another partner's id reads as not found
                .map(t -> {
                    Map<String, Object> m = new LinkedHashMap<>();
                    m.put("mx_txn_id", t.mxTxnId());
                    m.put("op_payment_ref", t.opPaymentRef());
                    m.put("status", t.partnerStatus());
                    m.put("amount", t.amount());
                    m.put("currency", t.currency());
                    m.put("purpose", t.purpose());
                    m.put("ngb_ref", t.partnerStatus().equals("COMPLETED") ? t.ngbRef() : null);
                    m.put("created_at", t.createdAt());
                    m.put("updated_at", t.updatedAt());
                    return json(200, Json.object(m));
                })
                .orElseGet(() -> Problems.of(404, "not-found", "no such payment", null));
    }

    @PostMapping("/transactions/{id}/claim")
    public ResponseEntity<byte[]> claim(@PathVariable String id,
                                        @RequestHeader(name = "X-Correlation-ID", required = false) String corr) {
        DispatchService.ClaimResult result = dispatch.claim(id, corr);
        if (result.saturated()) {
            // M20 dispatch gate full: nothing was claimed or sent; the ledger re-triggers the payment (payment.retry).
            ResponseEntity<byte[]> p = Problems.of(429, "dispatch-saturated", "too many SubmitTransfer calls in flight", id);
            return ResponseEntity.status(429).headers(p.getHeaders()).header("Retry-After", "5").body(p.getBody());
        }
        if (result.quoteExpired()) {
            // Cancelled in the claim's transaction (CANCELLED_BEFORE_DISPATCH, QUOTE_EXPIRED); MI acks, no send.
            return Problems.of(409, "quote-expired", "the fee quote expired before dispatch", id);
        }
        return result.claim()
                .map(c -> {
                    Map<String, Object> m = new LinkedHashMap<>();
                    m.put("mx_txn_id", c.mxTxnId());
                    m.put("claim_version", c.claimVersion());
                    m.put("e2e_id", c.e2eId());
                    m.put("amount", c.amount());
                    m.put("currency", c.currency());
                    m.put("creditor_ngb_account", c.creditorNgbAccount());
                    return json(200, Json.object(m));
                })
                // Already claimed or no longer RECEIVED: duplicate delivery, MI acks and drops it.
                .orElseGet(() -> Problems.of(409, "not-claimable", "payment is not in RECEIVED", id));
    }

    public record OutcomeBody(@Min(1) int claimVersion, @NotBlank String outcome, String ngbRef,
                              Map<String, String> evidence) {}

    @PostMapping("/transactions/{id}/outcome")
    public ResponseEntity<byte[]> outcome(@PathVariable String id, @jakarta.validation.Valid @RequestBody OutcomeBody body,
                                          @RequestHeader(name = "X-Correlation-ID", required = false) String corr) {
        return switch (dispatch.recordOutcome(id, body.claimVersion(), DispatchOutcome.parse(body.outcome()),
                body.ngbRef(), body.evidence(), corr)) {
            case APPLIED -> ResponseEntity.noContent().build();
            case STALE -> Problems.of(409, "stale-claim", "claim_version is stale or state moved on", id);
            case EVIDENCE_REQUIRED -> Problems.of(422, "evidence-required",
                    "REJECTED_BY_BANK needs evidence.fault_code", id);
        };
    }

    @PostMapping("/inquiry/lease")
    public ResponseEntity<byte[]> lease(@RequestParam(defaultValue = "10") int limit) {
        List<LedgerRepository.InquiryItem> items = inquiry.lease(limit);
        StringBuilder sb = new StringBuilder("{\"items\":[");
        for (int i = 0; i < items.size(); i++) {
            LedgerRepository.InquiryItem it = items.get(i);
            if (i > 0) sb.append(',');
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("mx_txn_id", it.mxTxnId());
            m.put("e2e_id", it.e2eId());
            m.put("claim_version", it.claimVersion());
            m.put("creditor_ngb_account", it.creditorNgbAccount());      // MI chooses the bank by it (P-020)
            sb.append(Json.objectString(m));
        }
        return json(200, sb.append("]}").toString().getBytes(java.nio.charset.StandardCharsets.UTF_8));
    }

    public record InquiryBody(@Min(1) int claimVersion, @NotBlank String answer, String ngbRef) {}

    @PostMapping("/transactions/{id}/inquiry-result")
    public ResponseEntity<byte[]> inquiryResult(@PathVariable String id, @jakarta.validation.Valid @RequestBody InquiryBody body,
                                                @RequestHeader(name = "X-Correlation-ID", required = false) String corr) {
        InquiryService.InquiryAnswer answer;
        try {
            answer = InquiryService.InquiryAnswer.valueOf(body.answer());
        } catch (IllegalArgumentException e) {
            answer = InquiryService.InquiryAnswer.ERROR;
        }
        TxnState s = inquiry.record(id, body.claimVersion(), answer, body.ngbRef(), corr);
        if (s == null) return Problems.of(409, "stale-claim", "payment is no longer UNKNOWN at this version", id);
        return json(200, Json.object(Map.of("state", s.name())));
    }

    private static ResponseEntity<byte[]> json(int status, byte[] body) {
        return ResponseEntity.status(status).header(HttpHeaders.CONTENT_TYPE, "application/json").body(body);
    }
}
