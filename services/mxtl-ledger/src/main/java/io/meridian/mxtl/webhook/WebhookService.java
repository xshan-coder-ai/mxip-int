package io.meridian.mxtl.webhook;

import io.meridian.mxtl.config.MxtlProperties;
import io.meridian.mxtl.domain.Json;
import io.meridian.mxtl.repo.LedgerRepository;
import java.time.Instant;
import java.util.LinkedHashMap;
import java.util.List;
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
        m.put("status", t.partnerStatus());
        m.put("amount", t.amount());
        m.put("currency", t.currency());
        m.put("ngb_ref", "COMPLETED".equals(t.partnerStatus()) ? t.ngbRef() : null);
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

    // ---------------------------------------------------------------- partner "not before" (CH-27 §5.1)

    public record Parked(int status, String problem, String detail) {}

    /**
     * A partner asked for a long pause (Retry-After, seconds or HTTP-date): the delivery waits until then without
     * spending retries; shorter values are left to the normal retry (422). Capped at not-before-max.
     */
    @Transactional
    public Parked notBefore(String mxTxnId, String retryAfter, String status, String correlationId) {
        Optional<LedgerRepository.WebhookDelivery> d = repo.lockWebhookDelivery(mxTxnId);
        if (d.isEmpty()) return new Parked(404, "not-found", null);
        Long seconds = retryAfterSeconds(retryAfter);
        if (seconds == null) return new Parked(422, "retry-after-invalid", retryAfter);
        java.time.Duration min = props.webhooks().notBeforeMin() == null ? java.time.Duration.ofSeconds(60) : props.webhooks().notBeforeMin();
        java.time.Duration max = props.webhooks().notBeforeMax() == null ? java.time.Duration.ofHours(24) : props.webhooks().notBeforeMax();
        if (seconds < min.toSeconds()) return new Parked(422, "retry-after-short", seconds + " s: normal retry");
        long s = Math.min(seconds, max.toSeconds());
        Instant until = Instant.now().plusSeconds(s);
        if (!repo.webhookParkUntil(mxTxnId, until, status)) return new Parked(409, "not-pending", d.get().status());
        Map<String, Object> ev = evidence(d.get().eventId(), d.get().sequence(), "POST", status, "not-before");
        ev.put("retry_after_s", s);
        ev.put("not_before_ms", until.toEpochMilli());
        repo.journal(mxTxnId, "WEBHOOK_NOT_BEFORE", null, null, null, Json.objectString(ev), correlationId);
        return new Parked(204, null, null);
    }

    static Long retryAfterSeconds(String raw) {
        if (raw == null || raw.isBlank()) return null;
        String v = raw.trim();
        if (v.matches("^[0-9]{1,9}$")) return Long.parseLong(v);
        try {
            Instant at = java.time.ZonedDateTime.parse(v, java.time.format.DateTimeFormatter.RFC_1123_DATE_TIME).toInstant();
            return Math.max(0, java.time.Duration.between(Instant.now(), at).toSeconds());
        } catch (java.time.format.DateTimeParseException e) {
            return null;
        }
    }

    /** Deliveries whose "not before" passed get a webhook-dispatch trigger (payment.webhook-retry only). */
    @Transactional
    public int releaseNotBefore() {
        List<String> due = repo.releaseNotBefore(100);
        for (String id : due) repo.outbox(id, "payment.webhook-retry", "{\"mx_txn_id\":\"" + id + "\",\"reason\":\"not-before\"}");
        return due.size();
    }

    // ---------------------------------------------------------------- re-delivery marking (TBL-CH36-09)

    /**
     * Operator + approver (verified by the controller): an undelivered webhook is sent again with its original event_id
     * and sequence (never a new one), through a webhook-dispatch trigger only. Already delivered: 409.
     */
    @Transactional
    public Parked redeliver(String mxTxnId, String operator, String approver, String correlationId) {
        Optional<LedgerRepository.WebhookDelivery> d = repo.lockWebhookDelivery(mxTxnId);
        if (d.isEmpty()) return new Parked(404, "not-found", null);
        LedgerRepository.WebhookDelivery del = d.get();
        if (del.deliveredSequence() != null && del.deliveredSequence() >= del.sequence()) {
            return new Parked(409, "already-delivered", "sequence " + del.sequence());
        }
        if (!repo.webhookMarkRedelivery(mxTxnId)) return new Parked(409, "not-redeliverable", del.status());
        repo.outbox(mxTxnId, "payment.webhook-retry", "{\"mx_txn_id\":\"" + mxTxnId + "\",\"reason\":\"redelivery\"}");
        Map<String, Object> ev = evidence(del.eventId(), del.sequence(), null, del.status(), "redelivery-marked");
        ev.put("operator", operator);
        ev.put("approver", approver);
        repo.journal(mxTxnId, "WEBHOOK_REDELIVERY_MARKED", null, null, null, Json.objectString(ev), correlationId);
        return new Parked(204, null, null);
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
