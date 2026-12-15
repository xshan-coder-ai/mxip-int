package io.meridian.mxtl.webhook;

import io.meridian.mxtl.approval.ApprovalVerifier;
import io.meridian.mxtl.web.Problems;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RestController;

/** Operations: webhook re-delivery marking (CH-36 TBL-CH36-09), operator + approver tokens (internal, Z3 only). */
@RestController
public class WebhookOpsController {

    private final WebhookService webhooks;
    private final ApprovalVerifier approvals;

    public WebhookOpsController(WebhookService webhooks, ApprovalVerifier approvals) {
        this.webhooks = webhooks;
        this.approvals = approvals;
    }

    public record Redelivery(String operator, String approver, String reason) {}

    @PostMapping("/v1/webhooks/{id}/redeliver")
    public ResponseEntity<byte[]> redeliver(@PathVariable String id,
                                            @RequestHeader(value = ApprovalVerifier.OPERATOR_HEADER, required = false) String op,
                                            @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token,
                                            @RequestHeader(name = "X-Correlation-ID", required = false) String corr,
                                            @RequestBody(required = false) Redelivery b) {
        String operator = approvals.verifyOperator(op, "webhook.redeliver", id).subject();
        String approver = approvals.verify(token, "webhook.redeliver", id, operator).subject();
        WebhookService.Parked p = webhooks.redeliver(id, operator, approver, corr);
        return p.status() == 204 ? ResponseEntity.noContent().build() : Problems.of(p.status(), p.problem(), p.detail(), id);
    }
}
