package io.meridian.mxtl.dr;

import io.meridian.mxtl.approval.ApprovalVerifier;
import io.meridian.mxtl.web.Problems;
import java.nio.charset.StandardCharsets;
import org.springframework.http.HttpHeaders;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RestController;

/** DR runbook endpoints (internal, Z3 only); each step needs verified operator and approver tokens. */
@RestController
public class DrRunbookController {

    private final DrRunbookService runbook;
    private final ApprovalVerifier approvals;

    public DrRunbookController(DrRunbookService runbook, ApprovalVerifier approvals) {
        this.runbook = runbook;
        this.approvals = approvals;
    }

    public record Step(String declarationId, String mode) {}

    @GetMapping("/v1/dr/site")
    public ResponseEntity<byte[]> site() {
        return json(runbook.view());
    }

    @PostMapping("/v1/dr/site/declare")
    public ResponseEntity<byte[]> declare(@RequestHeader(value = ApprovalVerifier.OPERATOR_HEADER, required = false) String op,
                                          @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token,
                                          @RequestBody Step b) {
        String[] who = who(op, token, "dr.declare", b);
        return answer(runbook.declare(b.declarationId(), b.mode(), who[0], who[1]));
    }

    @PostMapping("/v1/dr/site/epoch")
    public ResponseEntity<byte[]> epoch(@RequestHeader(value = ApprovalVerifier.OPERATOR_HEADER, required = false) String op,
                                        @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token,
                                        @RequestBody Step b) {
        String[] who = who(op, token, "dr.epoch", b);
        return answer(runbook.epoch(b.declarationId(), who[0], who[1]));
    }

    @PostMapping("/v1/dr/site/full-mode")
    public ResponseEntity<byte[]> fullMode(@RequestHeader(value = ApprovalVerifier.OPERATOR_HEADER, required = false) String op,
                                           @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token,
                                           @RequestBody Step b) {
        String[] who = who(op, token, "dr.full-mode", b);
        return answer(runbook.fullMode(b.declarationId(), who[0], who[1]));
    }

    @PostMapping("/v1/dr/site/resume")
    public ResponseEntity<byte[]> resume(@RequestHeader(value = ApprovalVerifier.OPERATOR_HEADER, required = false) String op,
                                         @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token,
                                         @RequestBody Step b) {
        String[] who = who(op, token, "dr.resume", b);
        return answer(runbook.resume(b.declarationId(), who[0], who[1]));
    }

    @PostMapping("/v1/dr/lost-window/{id}/recreate")
    public ResponseEntity<byte[]> recreate(@PathVariable long id,
                                           @RequestHeader(value = ApprovalVerifier.OPERATOR_HEADER, required = false) String op,
                                           @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token) {
        String operator = approvals.verifyOperator(op, "dr.recreate", String.valueOf(id)).subject();
        String approver = approvals.verify(token, "dr.recreate", String.valueOf(id), operator).subject();
        return answer(runbook.recreate(id, operator, approver));
    }

    private String[] who(String op, String token, String action, Step b) {
        if (b == null || b.declarationId() == null || b.declarationId().isBlank()) {
            throw new io.meridian.mxtl.approval.ApprovalException(422, "validation", "declaration_id required");
        }
        String operator = approvals.verifyOperator(op, action, b.declarationId()).subject();
        String approver = approvals.verify(token, action, b.declarationId(), operator).subject();
        return new String[] {operator, approver};
    }

    private static ResponseEntity<byte[]> answer(DrRunbookService.Result r) {
        return r.status() < 300 ? json(r.json()) : Problems.of(r.status(), r.problem(), r.detail(), null);
    }

    private static ResponseEntity<byte[]> json(String body) {
        return ResponseEntity.ok().header(HttpHeaders.CONTENT_TYPE, "application/json").body(body.getBytes(StandardCharsets.UTF_8));
    }
}
