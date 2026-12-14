package io.meridian.mxtl.webhook;

import io.meridian.mxtl.config.MxtlProperties;
import io.meridian.mxtl.domain.Json;
import io.meridian.mxtl.repo.LedgerRepository;
import java.time.Instant;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * Webhook render and delivery records (CH-27 D-CH27-2; CH-36 TBL-CH36-09). Every attempt renders the
 * LATEST state from the ledger and gets a fresh timestamp and signature, so a retry is never stale and
 * never a downgrade. The event that triggered the attempt is only a trigger (CH-08 §8C).
 */
@Service
public class WebhookService {

    public sealed interface Render permits Rendered, AlreadyDelivered, Busy, NotFound, NotDeliverable {}
    public record Rendered(byte[] body, long timestamp, String signature, String eventId, int sequence,
                           String target) implements Render {}
    public record AlreadyDelivered() implements Render {}
    public record Busy(String reason) implements Render {}
    public record NotFound() implements Render {}
    public record NotDeliverable(String reason) implements Render {}

    private final LedgerRepository repo;
    private final SignerClient signer;
    private final MxtlProperties props;

    public WebhookService(LedgerRepository repo, SignerClient signer, MxtlProperties props) {
        this.repo = repo;
        this.signer = signer;
        this.props = props;
    }

    @Transactional
    public Render render(String mxTxnId) {
        Optional<LedgerRepository.WebhookDelivery> d = repo.lockWebhookDelivery(mxTxnId);
        if (d.isEmpty()) return new NotFound();
        LedgerRepository.WebhookDelivery del = d.get();
        if (del.deliveredSequence() != null && del.deliveredSequence() >= del.sequence()) return new AlreadyDelivered();
        if ("UNDELIVERABLE".equals(del.status())) return new NotDeliverable("recorded undeliverable");
        if (del.leaseHeld()) return new Busy("lease-held");
        if (del.notBeforeFuture()) return new Busy("not-before");
        LedgerRepository.TxnView t = repo.find(mxTxnId).orElseThrow();
        String target = props.webhooks().targets().getOrDefault(t.clientId(), props.webhooks().defaultTarget());
        if (target == null || target.isBlank()) return new NotDeliverable("no registered webhook target");

        Map<String, Object> m = new LinkedHashMap<>();
        m.put("event_id", del.eventId());
        m.put("sequence", del.sequence());
        m.put("type", "payment.status");
        m.put("mx_txn_id", t.mxTxnId());
        m.put("op_payment_ref", t.opPaymentRef());
        m.put("status", t.state().partnerStatus());
        m.put("amount", t.amount());
        m.put("currency", t.currency());
        m.put("ngb_ref", "COMPLETED".equals(t.state().partnerStatus()) ? t.ngbRef() : null);
        m.put("occurred_at", t.updatedAt());
        byte[] body = Json.object(m);
        long ts = Instant.now().getEpochSecond();
        String signature = signer.sign(t.clientId(), ts, body);   // throws -> 503, retryable
        repo.takeWebhookLease(mxTxnId, props.webhooks().lease());
        return new Rendered(body, ts, signature, del.eventId(), del.sequence(), target);
    }

    @Transactional
    public boolean delivered(String mxTxnId, String eventId, int sequence, String correlationId) {
        if (repo.lockWebhookDelivery(mxTxnId).isEmpty()) return false;
        repo.webhookDelivered(mxTxnId, sequence);
        repo.journal(mxTxnId, "WEBHOOK_DELIVERED", null, null, null,
                Json.objectString(evidence(eventId, sequence, null, null, null)), correlationId);
        return true;
    }

    @Transactional
    public boolean attemptFailed(String mxTxnId, String phase, String status) {
        if (repo.lockWebhookDelivery(mxTxnId).isEmpty()) return false;
        repo.webhookAttemptFailed(mxTxnId, phase, status);   // releases the lease so the retry can render
        return true;
    }

    @Transactional
    public boolean undeliverable(String mxTxnId, String eventId, String phase, String status, String reason,
                                 String correlationId) {
        Optional<LedgerRepository.WebhookDelivery> d = repo.lockWebhookDelivery(mxTxnId);
        if (d.isEmpty()) return false;
        if (d.get().deliveredSequence() != null && d.get().deliveredSequence() >= d.get().sequence()) {
            return true;   // a late "undeliverable" after a RECORD retry must not overwrite a delivery
        }
        repo.webhookUndeliverable(mxTxnId, phase, status, reason);
        repo.journal(mxTxnId, "WEBHOOK_UNDELIVERABLE", null, null, null,
                Json.objectString(evidence(eventId, d.get().sequence(), phase, status, reason)), correlationId);
        return true;
    }

    private static Map<String, Object> evidence(String eventId, Integer seq, String phase, String status, String reason) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("event_id", eventId);
        m.put("sequence", seq);
        m.put("phase", phase);
        m.put("status", status);
        m.put("reason", reason);
        return m;
    }
}
