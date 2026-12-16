package io.meridian.mxtl.web;

import io.meridian.mxtl.domain.AcceptOutcome;
import io.meridian.mxtl.domain.PaymentRequest;
import io.meridian.mxtl.repo.LedgerRepository;
import io.meridian.mxtl.service.AcceptService;
import jakarta.validation.Valid;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Pattern;
import jakarta.validation.constraints.Size;
import java.util.UUID;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * Ledger accept endpoint, called only by MI's Payments API flow. client_id comes from the backend
 * JWT that the gateway issued and MI validated; network policy keeps everyone else out.
 */
@RestController
@RequestMapping("/v1")
public class AcceptController {

    public record Creditor(@NotBlank @Size(max = 34) String ngbAccount) {}

    public record AcceptBody(
            @NotBlank @Size(max = 64) String opPaymentRef,
            @NotBlank String amount,
            @NotBlank @Pattern(regexp = "^[A-Z]{3}$") String currency,
            @NotNull @Valid Creditor creditor,
            @NotBlank @Pattern(regexp = "^(TRANSFER|PERMIT_FEE)$") String purpose,
            // D-026: optional CS-PAY v1 field naming quote Q; present iff PERMIT_FEE (checked and stored at accept)
            @Pattern(regexp = "^[0-9A-HJKMNP-TV-Z]{26}$") String quoteId) {}

    private final AcceptService accept;
    private final LedgerRepository repo;

    private final io.micrometer.core.instrument.Timer acceptTx;

    public AcceptController(AcceptService accept, LedgerRepository repo, io.micrometer.core.instrument.MeterRegistry registry) {
        this.accept = accept;
        this.repo = repo;
        // M23: the accept transaction (pool acquire, SQL, commit) apart from HTTP and JSON handling
        this.acceptTx = io.micrometer.core.instrument.Timer.builder("mx.accept.tx")
                .description("Accept transaction: connection acquire, SQL and commit")
                .serviceLevelObjectives(ms(1), ms(2), ms(5), ms(10), ms(15), ms(20), ms(30), ms(50), ms(75), ms(100),
                        ms(150), ms(200), ms(300), ms(500), ms(1000), ms(2000), ms(5000))
                .register(registry);
    }

    private static java.time.Duration ms(long v) {
        return java.time.Duration.ofMillis(v);
    }

    @PostMapping(path = "/accept", consumes = MediaType.APPLICATION_JSON_VALUE)
    public ResponseEntity<byte[]> accept(@RequestHeader("X-MX-Client-Id") String clientId,
                                         @RequestHeader("Idempotency-Key") String rawKey,
                                         @RequestHeader(name = "X-Correlation-ID", required = false) String correlationId,
                                         @Valid @RequestBody AcceptBody body) {
        UUID key;
        try {
            key = UUID.fromString(rawKey);
        } catch (IllegalArgumentException e) {
            // Not stored (D-016): the partner resends with a valid key.
            return Problems.of(400, "invalid-idempotency-key", "Idempotency-Key must be a UUID", null);
        }
        PaymentRequest req = new PaymentRequest(body.opPaymentRef(), body.amount(), body.currency(),
                body.creditor().ngbAccount(), body.purpose(), body.quoteId());
        try {
            io.micrometer.core.instrument.Timer.Sample tx = io.micrometer.core.instrument.Timer.start();
            AcceptOutcome out;
            try {
                out = accept.accept(clientId, key, req, correlationId);
            } finally {
                tx.stop(acceptTx);
            }
            ResponseEntity.BodyBuilder b = ResponseEntity.status(out.status())
                    .header(HttpHeaders.CONTENT_TYPE, out.mediaType());
            if (out.mxTxnId() != null) b.header("X-MX-Txn-Id", out.mxTxnId());
            if (out.status() == 202 || (out.status() == 422 && out.mxTxnId() != null)) {
                b.header("X-MX-Stored-Status", Integer.toString(out.status()));
            }
            if (out.replayed()) b.header("X-MX-Replay", "true");
            if (out.status() == 409) b.header(HttpHeaders.RETRY_AFTER, "300");      // dr-hold (P-010)
            return b.body(out.body());
        } catch (AcceptService.DuplicateReferenceException e) {
            String existing = repo.findActiveByReference(clientId, req.opPaymentRef()).orElse(null);
            return Problems.of(409, "duplicate-reference",
                    "op_payment_ref already has an active payment", existing);
        }
    }
}
