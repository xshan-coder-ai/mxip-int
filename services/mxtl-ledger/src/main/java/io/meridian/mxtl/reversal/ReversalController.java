package io.meridian.mxtl.reversal;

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
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/** Operations console endpoints for reversals (internal; Z3 only, never through the partner gateway). */
@RestController
@RequestMapping("/v1/transactions/{id}")
public class ReversalController {

    private final ReversalService reversals;

    public ReversalController(ReversalService reversals) {
        this.reversals = reversals;
    }

    public record ReversalBody(@NotBlank String operator, @NotBlank String approver, @NotBlank String reason) {}

    public record RefuseBody(@NotBlank String operator, @NotBlank String approver, @NotBlank String evidence) {}

    @PostMapping("/reversal-request")
    public ResponseEntity<byte[]> request(@PathVariable String id, @Valid @RequestBody ReversalBody b) {
        return answer(id, reversals.request(id, b.operator(), b.approver(), b.reason()));
    }

    public record ConfirmBody(@NotBlank String operator, @NotBlank String approver, String ngbLetter,
                              Long recordFileId, Integer recordNo) {}

    @PostMapping("/reversal-confirmation")
    public ResponseEntity<byte[]> confirm(@PathVariable String id, @Valid @RequestBody ConfirmBody b) {
        return answer(id, reversals.confirm(id, b.operator(), b.approver(), b.ngbLetter(), b.recordFileId(), b.recordNo()));
    }

    @PostMapping("/reversal-refusal")
    public ResponseEntity<byte[]> refuse(@PathVariable String id, @Valid @RequestBody RefuseBody b) {
        return answer(id, reversals.refuse(id, b.operator(), b.approver(), b.evidence()));
    }

    private static ResponseEntity<byte[]> answer(String id, ReversalService.Result r) {
        if (r.status() != 200) return Problems.of(r.status(), r.problem(), r.detail(), id);
        return ResponseEntity.ok().header(HttpHeaders.CONTENT_TYPE, "application/json")
                .body(Json.object(Map.of("mx_txn_id", id, "state", r.state())));
    }
}
