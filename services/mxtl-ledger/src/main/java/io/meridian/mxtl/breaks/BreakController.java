package io.meridian.mxtl.breaks;

import io.meridian.mxtl.approval.ApprovalVerifier;
import java.util.List;

import io.meridian.mxtl.web.Problems;
import jakarta.validation.Valid;
import jakarta.validation.constraints.NotBlank;
import java.nio.charset.StandardCharsets;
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
 * Break register endpoints for the operations console (internal, Z3 only; CH-40 §6). Every write names who acts;
 * closures are four-eyes and write-offs need two finance approvers distinct from the operator (T40-20).
 */
@RestController
@RequestMapping("/v1/recon/breaks")
public class BreakController {

    private final BreakService breaks;
    private final ApprovalVerifier approvals;

    public BreakController(BreakService breaks, ApprovalVerifier approvals) {
        this.breaks = breaks;
        this.approvals = approvals;
    }

    public record Actor(@NotBlank String actor, String note) {}

    /** {@code record_file_id}/{@code record_no} cite one of the payment's settlement records (POST or REV). */
    public record Proposal(@NotBlank String operator, String resolution, String target, String ngbLetter,
                           Long recordFileId, Integer recordNo, String note) {
        BreakService.Evidence evidence() {
            return new BreakService.Evidence(ngbLetter, recordFileId, recordNo, note);
        }
    }

    /** The approvers are the signed tokens' subjects (X-MX-Approval, X-MX-Approval-2); body names are ignored. */
    public record Approval(String approver, String approver2, String reason) {}

    @GetMapping
    public ResponseEntity<byte[]> list(@RequestParam(value = "status", required = false) String status) {
        return json(200, breaks.list(status));
    }

    @GetMapping("/{id}")
    public ResponseEntity<byte[]> get(@PathVariable long id) {
        return breaks.get(id).map(j -> json(200, j)).orElseGet(() -> Problems.of(404, "not-found", null, null));
    }

    @PostMapping("/{id}/acknowledge")
    public ResponseEntity<byte[]> acknowledge(@PathVariable long id, @Valid @RequestBody Actor a) {
        return answer(breaks.acknowledge(id, a.actor()));
    }

    @PostMapping("/{id}/bank-query")
    public ResponseEntity<byte[]> bankQuery(@PathVariable long id, @Valid @RequestBody Actor a) {
        return answer(breaks.bankQuery(id, a.actor(), a.note()));
    }

    @PostMapping("/{id}/bank-answer")
    public ResponseEntity<byte[]> bankAnswer(@PathVariable long id, @Valid @RequestBody Actor a) {
        return answer(breaks.bankAnswer(id, a.actor(), a.note()));
    }

    @PostMapping("/{id}/propose")
    public ResponseEntity<byte[]> propose(@PathVariable long id, @Valid @RequestBody Proposal p) {
        String resolution = p.resolution() == null ? (p.target() == null ? "NO_STATE_CHANGE" : "MANUAL_RESOLUTION") : p.resolution();
        return answer(breaks.propose(id, p.operator(), resolution, p.target(), p.evidence()));
    }

    @PostMapping("/{id}/approve")
    public ResponseEntity<byte[]> approve(@PathVariable long id, @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token,
                                          @RequestBody(required = false) Approval a) {
        String approver = approvals.verify(token, "break.approve", String.valueOf(id), null).subject();
        return answer(breaks.approve(id, approver));
    }

    @PostMapping("/{id}/reject")
    public ResponseEntity<byte[]> reject(@PathVariable long id, @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token,
                                         @RequestBody(required = false) Approval a) {
        String approver = approvals.verify(token, "break.reject", String.valueOf(id), null).subject();
        return answer(breaks.reject(id, approver, a == null ? null : a.reason()));
    }

    @PostMapping("/{id}/write-off")
    public ResponseEntity<byte[]> proposeWriteOff(@PathVariable long id, @Valid @RequestBody Proposal p) {
        return answer(breaks.proposeWriteOff(id, p.operator(), p.target(), p.evidence()));
    }

    @PostMapping("/{id}/write-off/approve")
    public ResponseEntity<byte[]> approveWriteOff(@PathVariable long id,
                                                  @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token,
                                                  @RequestHeader(value = ApprovalVerifier.HEADER_2, required = false) String token2,
                                                  @RequestBody(required = false) Approval a) {
        List<ApprovalVerifier.Approval> two = approvals.verifyTwo(token, token2, "break.write-off", String.valueOf(id), null);
        return answer(breaks.approveWriteOff(id, two.get(0).subject(), two.get(1).subject()));
    }

    private static ResponseEntity<byte[]> answer(BreakService.Result r) {
        return r.status() == 200 ? json(200, r.json()) : Problems.of(r.status(), r.problem(), r.detail(), null);
    }

    private static ResponseEntity<byte[]> json(int status, String body) {
        return ResponseEntity.status(status).header(HttpHeaders.CONTENT_TYPE, "application/json")
                .body(body.getBytes(StandardCharsets.UTF_8));
    }
}
