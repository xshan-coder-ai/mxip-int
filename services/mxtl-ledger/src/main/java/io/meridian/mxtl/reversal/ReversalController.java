package io.meridian.mxtl.reversal;

import io.meridian.mxtl.approval.ApprovalVerifier;
import io.meridian.mxtl.domain.Json;
import io.meridian.mxtl.web.Problems;
import jakarta.validation.Valid;
import jakarta.validation.constraints.NotBlank;
import java.util.Map;
import org.springframework.http.HttpHeaders;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/** Operations console endpoints for reversals (internal; Z3 only, never through the partner gateway). */
@RestController
@RequestMapping("/v1/transactions/{id}")
public class ReversalController {

    private final ReversalService reversals;
    private final ApprovalVerifier approvals;

    public ReversalController(ReversalService reversals, ApprovalVerifier approvals) {
        this.reversals = reversals;
        this.approvals = approvals;
    }

    public record ReversalBody(String operator, String approver, @NotBlank String reason) {}

    public record RefuseBody(String operator, String approver, @NotBlank String evidence) {}

    @PostMapping("/reversal-request")
    public ResponseEntity<byte[]> request(@PathVariable String id, @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token,
                                          @RequestHeader(value = ApprovalVerifier.OPERATOR_HEADER, required = false) String op, @Valid @RequestBody ReversalBody b) {
        String operator = approvals.verifyOperator(op, "reversal.request", id).subject();
        String approver = approvals.verify(token, "reversal.request", id, operator).subject();
        return answer(id, reversals.request(id, operator, approver, b.reason()));
    }

    public record ConfirmBody(String operator, String approver, String ngbLetter,
                              Long recordFileId, Integer recordNo) {}

    @PostMapping("/reversal-confirmation")
    public ResponseEntity<byte[]> confirm(@PathVariable String id, @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token,
                                          @RequestHeader(value = ApprovalVerifier.OPERATOR_HEADER, required = false) String op, @Valid @RequestBody ConfirmBody b) {
        String operator = approvals.verifyOperator(op, "reversal.confirmation", id).subject();
        String approver = approvals.verify(token, "reversal.confirmation", id, operator).subject();
        return answer(id, reversals.confirm(id, operator, approver, b.ngbLetter(), b.recordFileId(), b.recordNo()));
    }

    @PostMapping("/reversal-refusal")
    public ResponseEntity<byte[]> refuse(@PathVariable String id, @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token,
                                         @RequestHeader(value = ApprovalVerifier.OPERATOR_HEADER, required = false) String op, @Valid @RequestBody RefuseBody b) {
        String operator = approvals.verifyOperator(op, "reversal.refusal", id).subject();
        String approver = approvals.verify(token, "reversal.refusal", id, operator).subject();
        return answer(id, reversals.refuse(id, operator, approver, b.evidence()));
    }

    private static ResponseEntity<byte[]> answer(String id, ReversalService.Result r) {
        if (r.status() != 200) return Problems.of(r.status(), r.problem(), r.detail(), id);
        return ResponseEntity.ok().header(HttpHeaders.CONTENT_TYPE, "application/json")
                .body(Json.object(Map.of("mx_txn_id", id, "state", r.state())));
    }
}
