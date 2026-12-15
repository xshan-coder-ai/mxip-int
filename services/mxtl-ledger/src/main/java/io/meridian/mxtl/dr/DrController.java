package io.meridian.mxtl.dr;

import io.meridian.mxtl.approval.ApprovalVerifier;
import io.meridian.mxtl.web.Problems;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.List;
import org.springframework.http.HttpHeaders;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

/**
 * Operations endpoints for the DR lost-window register (internal, Z3 only). Every write carries the operator's token
 * (X-MX-Operator) and an approver's (X-MX-Approval), both verified, distinct people; body names are never used.
 */
@RestController
@RequestMapping("/v1/dr/lost-window")
public class DrController {

    private final DrRegisterService register;
    private final ApprovalVerifier approvals;

    public DrController(DrRegisterService register, ApprovalVerifier approvals) {
        this.register = register;
        this.approvals = approvals;
    }

    public record EntryBody(String mxTxnId, String clientId, String opPaymentRef, String amount, String currency,
                            String creditorAccount, String acceptedAt, String idempotencyKey) {}

    public record Registration(String declarationId, String source, List<EntryBody> entries) {}

    public record Presence(Long recordFileId, Integer recordNo) {}

    public record Absence(String ngbLetter) {}

    @PostMapping
    public ResponseEntity<byte[]> declare(@RequestHeader(value = ApprovalVerifier.OPERATOR_HEADER, required = false) String op,
                                          @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token,
                                          @RequestBody Registration b) {
        if (b.declarationId() == null || b.declarationId().isBlank()) return Problems.of(422, "validation", "declaration_id", null);
        String operator = approvals.verifyOperator(op, "dr.register", b.declarationId()).subject();
        String approver = approvals.verify(token, "dr.register", b.declarationId(), operator).subject();
        List<DrRegisterService.Entry> entries = b.entries() == null ? List.of() : b.entries().stream()
                .map(e -> new DrRegisterService.Entry(e.mxTxnId(), e.clientId(), e.opPaymentRef(), e.amount(), e.currency(),
                        e.creditorAccount(), parse(e.acceptedAt()), e.idempotencyKey()))
                .toList();
        return answer(register.register(b.declarationId(), b.source(), operator, approver, entries));
    }

    @GetMapping
    public ResponseEntity<byte[]> list(@RequestParam(value = "status", required = false) String status) {
        return json(200, register.list(status));
    }

    @GetMapping("/{id}")
    public ResponseEntity<byte[]> get(@PathVariable long id) {
        return register.get(id).map(j -> json(200, j)).orElseGet(() -> Problems.of(404, "not-found", null, null));
    }

    @PostMapping("/{id}/present")
    public ResponseEntity<byte[]> present(@PathVariable long id,
                                          @RequestHeader(value = ApprovalVerifier.OPERATOR_HEADER, required = false) String op,
                                          @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token,
                                          @RequestBody Presence b) {
        String operator = approvals.verifyOperator(op, "dr.present", String.valueOf(id)).subject();
        String approver = approvals.verify(token, "dr.present", String.valueOf(id), operator).subject();
        return answer(register.present(id, operator, approver, b.recordFileId(), b.recordNo()));
    }

    @PostMapping("/{id}/absent")
    public ResponseEntity<byte[]> absent(@PathVariable long id,
                                         @RequestHeader(value = ApprovalVerifier.OPERATOR_HEADER, required = false) String op,
                                         @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token,
                                         @RequestBody Absence b) {
        String operator = approvals.verifyOperator(op, "dr.absent", String.valueOf(id)).subject();
        String approver = approvals.verify(token, "dr.absent", String.valueOf(id), operator).subject();
        return answer(register.absent(id, operator, approver, b.ngbLetter(), Instant.now()));
    }

    private static OffsetDateTime parse(String at) {
        try {
            return at == null ? null : OffsetDateTime.parse(at);
        } catch (java.time.format.DateTimeParseException e) {
            throw new DrRegisterService.InvalidEntry("accepted_at must be RFC 3339 with offset");
        }
    }

    @ExceptionHandler(DrRegisterService.InvalidEntry.class)
    public ResponseEntity<byte[]> invalid(DrRegisterService.InvalidEntry e) {
        return Problems.of(422, "validation", e.getMessage(), null);
    }

    private static ResponseEntity<byte[]> answer(DrRegisterService.Result r) {
        return r.status() < 300 ? json(r.status(), r.json()) : Problems.of(r.status(), r.problem(), r.detail(), null);
    }

    private static ResponseEntity<byte[]> json(int status, String body) {
        return ResponseEntity.status(status).header(HttpHeaders.CONTENT_TYPE, "application/json")
                .body(body.getBytes(StandardCharsets.UTF_8));
    }
}
