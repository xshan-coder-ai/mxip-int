package io.meridian.mxtl.webhook;

import io.meridian.mxtl.web.Problems;
import jakarta.validation.Valid;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.NotBlank;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/** Render and record APIs used only by MI's webhook consumers (CH-36 TBL-CH36-09). */
@RestController
@RequestMapping("/v1/webhooks/{id}")
public class WebhookController {

    private final WebhookService webhooks;

    public WebhookController(WebhookService webhooks) {
        this.webhooks = webhooks;
    }

    /** 200 raw body + X-MX-* headers; 204 already delivered; 409 lease held / not before; 404; 422; 503 signer down. */
    @PostMapping("/render")
    public ResponseEntity<byte[]> render(@PathVariable String id) {
        try {
            return switch (webhooks.render(id)) {
                case WebhookService.Rendered r -> ResponseEntity.ok()
                        .header("Content-Type", "application/json")
                        .header("X-MX-Timestamp", Long.toString(r.timestamp()))
                        .header("X-MX-Signature", r.signature())
                        .header("X-MX-Event-Id", r.eventId())
                        .header("X-MX-Sequence", Integer.toString(r.sequence()))
                        .header("X-MX-Webhook-Target", r.target())
                        .body(r.body());
                case WebhookService.AlreadyDelivered a -> ResponseEntity.noContent().build();
                case WebhookService.Busy b -> Problems.of(409, b.reason(), "delivery in progress or deferred", id);
                case WebhookService.NotFound n -> Problems.of(404, "not-found", "no webhook for this payment", id);
                case WebhookService.NotDeliverable n -> Problems.of(422, "not-deliverable", n.reason(), id);
            };
        } catch (SignerClient.SignerUnavailableException e) {
            return Problems.of(503, "signer-unavailable", "webhook signing service unavailable", id);
        }
    }

    public record Delivered(@NotBlank String eventId, @Min(1) int sequence) {}

    @PostMapping("/delivered")
    public ResponseEntity<byte[]> delivered(@PathVariable String id, @Valid @RequestBody Delivered body,
                                            @RequestHeader(name = "X-Correlation-ID", required = false) String corr) {
        return webhooks.delivered(id, body.eventId(), body.sequence(), corr)
                ? ResponseEntity.noContent().build() : Problems.of(404, "not-found", "no webhook for this payment", id);
    }

    public record AttemptFailed(@NotBlank String phase, String status) {}

    @PostMapping("/attempt-failed")
    public ResponseEntity<byte[]> attemptFailed(@PathVariable String id, @Valid @RequestBody AttemptFailed body) {
        return webhooks.attemptFailed(id, body.phase(), body.status())
                ? ResponseEntity.noContent().build() : Problems.of(404, "not-found", "no webhook for this payment", id);
    }

    public record NotBefore(String retryAfter, String status) {}

    /** MI reports a partner Retry-After: 204 parked until then (MI acks); 422 too short (MI retries normally). */
    @PostMapping("/not-before")
    public ResponseEntity<byte[]> notBefore(@PathVariable String id, @RequestBody NotBefore body,
                                            @RequestHeader(name = "X-Correlation-ID", required = false) String corr) {
        WebhookService.Parked p = webhooks.notBefore(id, body.retryAfter(), body.status(), corr);
        return p.status() == 204 ? ResponseEntity.noContent().build() : Problems.of(p.status(), p.problem(), p.detail(), id);
    }

    public record Undeliverable(String eventId, @NotBlank String phase, String status, String reason) {}

    @PostMapping("/undeliverable")
    public ResponseEntity<byte[]> undeliverable(@PathVariable String id, @Valid @RequestBody Undeliverable body,
                                                @RequestHeader(name = "X-Correlation-ID", required = false) String corr) {
        return webhooks.undeliverable(id, body.eventId(), body.phase(), body.status(), body.reason(), corr)
                ? ResponseEntity.noContent().build() : Problems.of(404, "not-found", "no webhook for this payment", id);
    }
}
