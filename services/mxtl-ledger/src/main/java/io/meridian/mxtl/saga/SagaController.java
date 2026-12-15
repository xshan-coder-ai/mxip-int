package io.meridian.mxtl.saga;

import io.meridian.mxtl.approval.ApprovalVerifier;
import io.meridian.mxtl.domain.Json;
import io.meridian.mxtl.repo.SagaRepository;
import io.meridian.mxtl.service.SagaService;
import io.meridian.mxtl.web.Problems;
import jakarta.validation.Valid;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.Pattern;
import jakarta.validation.constraints.Size;
import java.time.OffsetDateTime;
import java.util.LinkedHashMap;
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

/**
 * Fee-saga endpoints. MI (Z2): quote recording and lookup (§3), CPR step claim/attempt/outcome (TBL-CH45-04).
 * Operations (four-eyes, journalled): refund release (D-CH45-2) and mx_saga_resolve (§5.3).
 */
@RestController
@RequestMapping("/v1")
public class SagaController {

    private final SagaService sagas;
    private final SagaRepository repo;
    private final ApprovalVerifier approvals;

    public SagaController(SagaService sagas, SagaRepository repo, ApprovalVerifier approvals) {
        this.sagas = sagas;
        this.repo = repo;
        this.approvals = approvals;
    }

    // ---------------------------------------------------------------- quotes (MI)

    public record QuoteBody(@NotBlank @Size(max = 64) String permitId, @NotBlank @Size(max = 64) String cprQuoteRef,
                            @NotBlank @Pattern(regexp = "^[0-9]+(\\.[0-9]+)?$") String amount,
                            @NotBlank @Pattern(regexp = "^[A-Z]{3}$") String currency,
                            OffsetDateTime expiresAt, String cprResponse) {}

    @PostMapping("/quotes")
    public ResponseEntity<byte[]> record(@RequestHeader("X-MX-Client-Id") String clientId, @Valid @RequestBody QuoteBody b) {
        SagaService.QuoteResult r;
        try {
            r = sagas.recordQuote(clientId, b.permitId(), b.cprQuoteRef(), b.amount(), b.currency(), b.expiresAt(),
                    b.cprResponse());
        } catch (SagaService.FeeInProgressException e) {
            return Problems.of(409, "fee-payment-in-progress", "a fee payment for this permit is in progress", null);
        }
        return quoteResponse(r);
    }

    @GetMapping("/quotes/live")
    public ResponseEntity<byte[]> live(@RequestHeader("X-MX-Client-Id") String clientId,
                                       @RequestParam("permit_id") String permitId) {
        return quoteResponse(sagas.liveQuote(clientId, permitId));
    }

    private ResponseEntity<byte[]> quoteResponse(SagaService.QuoteResult r) {
        if (r.quote() == null && r.status() == 503) {                     // T43-04: CPR window, Retry-After to reopen
            ResponseEntity<byte[]> p = Problems.of(503, r.problemType(), r.detail(), null);
            return ResponseEntity.status(503).headers(p.getHeaders())
                    .header(HttpHeaders.RETRY_AFTER, Long.toString(sagas.cprReopensInSeconds())).body(p.getBody());
        }
        if (r.quote() == null) return Problems.of(r.status(), r.problemType(), r.detail(), null);
        SagaRepository.QuoteView q = r.quote();
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("quote_id", q.quoteId());
        m.put("permit_id", q.permitId());
        m.put("amount", q.amountText());
        m.put("currency", q.currency());
        m.put("expires_at", q.expiresAt());
        return json(r.status(), Json.object(m));
    }

    // ---------------------------------------------------------------- CPR steps (MI)

    public record VersionBody(@Min(1) long stepVersion, String reason) {}

    @PostMapping("/saga-steps/{id}/claim")
    public ResponseEntity<byte[]> claim(@PathVariable String id, @Valid @RequestBody VersionBody b) {
        SagaService.StepClaim c = sagas.claimStep(id, b.stepVersion());
        return c.status() == 200 ? json(200, Json.object(c.body())) : Problems.of(c.status(), c.problem(), null, null);
    }

    @PostMapping("/saga-steps/{id}/attempt")
    public ResponseEntity<byte[]> attempt(@PathVariable String id, @Valid @RequestBody VersionBody b) {
        int s = sagas.openAttempt(id, b.stepVersion());
        return s == 200 ? json(200, "{\"attempt\":\"OPEN\"}".getBytes()) : Problems.of(s, "not-attemptable", null, null);
    }

    @PostMapping("/saga-steps/{id}/defect")
    public ResponseEntity<byte[]> defect(@PathVariable String id, @Valid @RequestBody VersionBody b) {
        int s = sagas.defect(id, b.stepVersion(), b.reason());
        return s == 200 ? ResponseEntity.noContent().build() : Problems.of(s, "stale-step", null, null);
    }

    public record OutcomeBody(@Min(1) long stepVersion, @NotBlank String outcome, String code, String registrationRef,
                              String businessRef, String permitId, String amount, String currency) {}

    @PostMapping("/saga-steps/{id}/outcome")
    public ResponseEntity<byte[]> outcome(@PathVariable String id, @Valid @RequestBody OutcomeBody b) {
        int s = sagas.recordOutcome(id, b.stepVersion(), b.outcome(), b.code(), b.registrationRef(),
                new SagaService.Mapped(b.businessRef(), b.permitId(), b.amount(), b.currency()));
        return s == 200 ? ResponseEntity.noContent().build() : Problems.of(s, "stale-step", "fenced out", null);
    }

    // ---------------------------------------------------------------- operations (four-eyes) and reads

    public record ReleaseBody(String operator, String approver) {}

    @PostMapping("/sagas/{id}/refund-release")
    public ResponseEntity<byte[]> release(@PathVariable String id, @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token,
                                          @RequestHeader(value = ApprovalVerifier.OPERATOR_HEADER, required = false) String op, @RequestBody(required = false) ReleaseBody b) {
        String operator = approvals.verifyOperator(op, "refund.release", id).subject();
        String approver = approvals.verify(token, "refund.release", id, operator).subject();
        SagaService.OpResult r = sagas.releaseRefund(id, operator, approver);
        if (r.refundTxnId() == null) return Problems.of(r.status(), r.problem(), r.detail(), null);
        return json(r.status(), Json.object(Map.of("refund_txn_id", r.refundTxnId())));
    }

    public record ResolveBody(@NotBlank String decision, String operator, String approver,
                              @NotBlank String evidence) {}

    @PostMapping("/sagas/{id}/resolve")
    public ResponseEntity<byte[]> resolve(@PathVariable String id, @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token,
                                          @RequestHeader(value = ApprovalVerifier.OPERATOR_HEADER, required = false) String op, @Valid @RequestBody ResolveBody b) {
        String operator = approvals.verifyOperator(op, "saga.resolve", id).subject();
        String approver = approvals.verify(token, "saga.resolve", id, operator).subject();
        SagaService.OpResult r = sagas.resolve(id, b.decision(), operator, approver, b.evidence());
        return r.status() == 200 ? ResponseEntity.noContent().build() : Problems.of(r.status(), r.problem(), r.detail(), null);
    }

    @GetMapping("/sagas/{id}")
    public ResponseEntity<byte[]> get(@PathVariable String id) {
        return repo.sagaJson(id).map(j -> json(200, j.getBytes()))
                .orElseGet(() -> Problems.of(404, "not-found", null, null));
    }

    @GetMapping("/sagas/by-payment/{mxTxnId}")
    public ResponseEntity<byte[]> byPayment(@PathVariable String mxTxnId) {
        return repo.sagaIdForPayment(mxTxnId).flatMap(repo::sagaJson).map(j -> json(200, j.getBytes()))
                .orElseGet(() -> Problems.of(404, "not-found", null, null));
    }

    @GetMapping("/sagas")
    public ResponseEntity<byte[]> all() {
        return json(200, sagas.allSagas().getBytes());
    }

    private static ResponseEntity<byte[]> json(int status, byte[] body) {
        return ResponseEntity.status(status).header(HttpHeaders.CONTENT_TYPE, "application/json").body(body);
    }
}
