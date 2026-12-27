package io.meridian.mxtl.repo;

import io.meridian.mxtl.domain.PaymentRequest;
import io.meridian.mxtl.domain.TxnState;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import java.util.stream.Collectors;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Repository;

/** All SQL for the ledger. Explicit SQL keeps locking behaviour reviewable (CH-37 §6). */
@Repository
public class LedgerRepository {

    private final JdbcClient jdbc;

    public LedgerRepository(JdbcClient jdbc) {
        this.jdbc = jdbc;
    }

    public void setLocalTimeouts(Duration lock, Duration statement) {
        // SET LOCAL cannot be parameterised; values come from typed config, not input.
        jdbc.sql("SET LOCAL lock_timeout = '" + lock.toMillis() + "ms'").update();
        jdbc.sql("SET LOCAL statement_timeout = '" + statement.toMillis() + "ms'").update();
    }

    public boolean tryXactLock(long key) {
        return Boolean.TRUE.equals(jdbc.sql("SELECT pg_try_advisory_xact_lock(:k)").param("k", key)
                .query(Boolean.class).single());
    }

    /**
     * Decimal places this partner may send per currency (D-CH35-1): its profile where it has one, else the currency's
     * default. Currencies outside mx_currency are absent (unsupported-currency).
     */
    public Map<String, Integer> currencyDecimals(String clientId) {
        return jdbc.sql("""
                SELECT c.code, coalesce(p.max_accept_decimals, c.max_accept_decimals)
                  FROM mx_currency c
                  LEFT JOIN mx_partner_currency_profile p ON p.currency = c.code AND p.client_id = :c""")
                .param("c", clientId)
                .query((rs, i) -> Map.entry(rs.getString(1), rs.getInt(2)))
                .list().stream().collect(Collectors.toMap(Map.Entry::getKey, Map.Entry::getValue));
    }

    /** Waits on a concurrent uncommitted insert of the same key, then returns false if it committed. */
    public boolean insertIdempotency(String clientId, UUID key, short fpVersion, byte[] fp, String mxTxnId,
                                     int status, String mediaType, byte[] body) {
        return jdbc.sql("""
                INSERT INTO mx_idempotency (client_id, idem_key, fp_version, fingerprint, mx_txn_id,
                                            stored_status, stored_media_type, stored_body)
                VALUES (:c, :k, :v, :fp, :id, :s, :mt, :b)
                ON CONFLICT (client_id, idem_key) DO NOTHING""")
                .param("c", clientId).param("k", key).param("v", fpVersion).param("fp", fp)
                .param("id", mxTxnId).param("s", status).param("mt", mediaType).param("b", body)
                .update() == 1;
    }

    public record StoredResponse(short fpVersion, byte[] fingerprint, String mxTxnId, int status,
                                 String mediaType, byte[] body) {}

    public Optional<StoredResponse> findIdempotency(String clientId, UUID key) {
        return jdbc.sql("""
                SELECT fp_version, fingerprint, mx_txn_id, stored_status, stored_media_type, stored_body
                  FROM mx_idempotency WHERE client_id = :c AND idem_key = :k""")
                .param("c", clientId).param("k", key)
                .query((rs, i) -> new StoredResponse(rs.getShort(1), rs.getBytes(2), rs.getString(3),
                        rs.getInt(4), rs.getString(5), rs.getBytes(6)))
                .optional();
    }

    public void insertTransaction(String mxTxnId, String clientId, PaymentRequest r, TxnState state) {
        jdbc.sql("""
                INSERT INTO mx_transaction (mx_txn_id, e2e_id, client_id, op_payment_ref, amount, amount_text,
                                            currency, creditor_ngb_account, purpose, state, quote_id)
                VALUES (:id, 'MXE' || :id, :c, :ref, CAST(:amt AS numeric), :amt, :cur, :acct, :p, :s, :q)""")
                .param("id", mxTxnId).param("c", clientId).param("ref", r.opPaymentRef())
                .param("amt", r.amount()).param("cur", r.currency()).param("acct", r.creditorNgbAccount())
                .param("p", r.purpose()).param("s", state.name())
                // A REJECTED row never holds the quote (its raw quote_id stays in the evidence, CH-45 §4.2).
                .param("q", state == TxnState.REJECTED ? null : r.quoteId())
                .update();
    }

    /** A fee-saga refund (D-CH45-2): a new transaction linked by refund_of, created before dispatch. */
    public void insertRefund(String mxTxnId, String clientId, String opPaymentRef, String amountText, String currency,
                             String creditor, String refundOf) {
        jdbc.sql("""
                INSERT INTO mx_transaction (mx_txn_id, e2e_id, client_id, op_payment_ref, amount, amount_text,
                                            currency, creditor_ngb_account, purpose, state, refund_of)
                VALUES (:id, 'MXE' || :id, :c, :ref, CAST(:amt AS numeric), :amt, :cur, :acct, 'REFUND', 'RECEIVED', :of)""")
                .param("id", mxTxnId).param("c", clientId).param("ref", opPaymentRef).param("amt", amountText)
                .param("cur", currency).param("acct", creditor).param("of", refundOf).update();
    }

    /** A live DR hold on the partner reference or the idempotency key (TBL-CH36-09 `REF`, `KEY`). */
    public boolean drHeld(String clientId, String opPaymentRef, java.util.UUID key) {
        return jdbc.sql("""
                SELECT EXISTS (SELECT 1 FROM mx_dr_hold WHERE status = 'HELD'
                                 AND ((kind = 'REF' AND hold_value = :r) OR (kind = 'KEY' AND hold_value = :k)))""")
                .param("r", clientId + ":" + opPaymentRef).param("k", clientId + ":" + key).query(Boolean.class).single();
    }

    public Optional<String> findActiveByReference(String clientId, String opPaymentRef) {
        return jdbc.sql("""
                SELECT mx_txn_id FROM mx_transaction
                 WHERE client_id = :c AND op_payment_ref = :r AND state <> 'REJECTED'""")
                .param("c", clientId).param("r", opPaymentRef).query(String.class).optional();
    }

    public void journal(String mxTxnId, String type, TxnState from, TxnState to, Integer claimVersion,
                        String evidenceJson, String correlationId) {
        jdbc.sql("""
                INSERT INTO mx_journal (mx_txn_id, entry_type, from_state, to_state, claim_version, evidence, correlation_id)
                VALUES (:id, :t, :f, :to, :cv, CAST(:e AS jsonb), :corr)""")
                .param("id", mxTxnId).param("t", type)
                .param("f", from == null ? null : from.name()).param("to", to == null ? null : to.name())
                .param("cv", claimVersion).param("e", evidenceJson == null ? "{}" : evidenceJson)
                .param("corr", correlationId)
                .update();
    }

    public int countJournal(String mxTxnId, String entryType) {
        return jdbc.sql("SELECT count(*) FROM mx_journal WHERE mx_txn_id = :id AND entry_type = :t")
                .param("id", mxTxnId).param("t", entryType).query(Integer.class).single();
    }

    /** Returns the outbox id, which doubles as the event's message id (event_id = "evt-" + id). */
    public long outbox(String mxTxnId, String routingKey, String payloadJson) {
        return jdbc.sql("INSERT INTO mx_outbox (aggregate_id, routing_key, payload) VALUES (:id, :rk, CAST(:p AS jsonb)) RETURNING id")
                .param("id", mxTxnId).param("rk", routingKey).param("p", payloadJson).query(Long.class).single();
    }

    // ---- webhook delivery (CH-27) ----

    /** A new partner-visible state: next sequence, new event_id, delivery back to PENDING. */
    public void upsertWebhookDelivery(String mxTxnId, String eventId) {
        jdbc.sql("""
                INSERT INTO mx_webhook_delivery (mx_txn_id, event_id, sequence, status)
                VALUES (:id, :ev, greatest(1, (SELECT coalesce(max(webhook_floor), 0) FROM mx_dr_site)), 'PENDING')
                ON CONFLICT (mx_txn_id) DO UPDATE
                   -- after DR_EPOCH every sequence is at least the floor, above anything DC1 delivered (CH-36 T36-12)
                   SET event_id = EXCLUDED.event_id,
                       sequence = greatest(mx_webhook_delivery.sequence + 1, (SELECT coalesce(max(webhook_floor), 0) FROM mx_dr_site)),
                       status = 'PENDING', delivering_until = NULL, updated_at = now()""")
                .param("id", mxTxnId).param("ev", eventId).update();
    }

    public record WebhookDelivery(String mxTxnId, String eventId, int sequence, String status,
                                  Integer deliveredSequence, boolean leaseHeld, boolean notBeforeFuture) {}

    public Optional<WebhookDelivery> lockWebhookDelivery(String mxTxnId) {
        return jdbc.sql("""
                SELECT mx_txn_id, event_id, sequence, status, delivered_sequence,
                       coalesce(delivering_until > now(), false), coalesce(not_before > now(), false)
                  FROM mx_webhook_delivery WHERE mx_txn_id = :id FOR UPDATE""")
                .param("id", mxTxnId)
                .query((rs, i) -> new WebhookDelivery(rs.getString(1), rs.getString(2), rs.getInt(3), rs.getString(4),
                        (Integer) rs.getObject(5), rs.getBoolean(6), rs.getBoolean(7)))
                .optional();
    }

    public void takeWebhookLease(String mxTxnId, Duration lease) {
        jdbc.sql("""
                UPDATE mx_webhook_delivery SET delivering_until = now() + CAST(:l AS interval),
                       attempts = attempts + 1, last_phase = 'RENDER', updated_at = now()
                 WHERE mx_txn_id = :id""")
                .param("l", lease.toMillis() + " milliseconds").param("id", mxTxnId).update();
    }

    public void webhookAttemptFailed(String mxTxnId, String phase, String status) {
        jdbc.sql("""
                UPDATE mx_webhook_delivery SET delivering_until = NULL, last_phase = :p, last_status = :s, updated_at = now()
                 WHERE mx_txn_id = :id AND status = 'PENDING'""")
                .param("p", phase).param("s", status).param("id", mxTxnId).update();
    }

    public void webhookDelivered(String mxTxnId, int sequence) {
        jdbc.sql("""
                UPDATE mx_webhook_delivery
                   SET status = CASE WHEN :seq >= sequence THEN 'DELIVERED' ELSE status END,
                       delivered_sequence = greatest(coalesce(delivered_sequence, 0), :seq),
                       delivering_until = NULL, last_phase = 'RECORD', last_status = '2xx',
                       delivered_at = now(), updated_at = now()
                 WHERE mx_txn_id = :id""")
                .param("seq", sequence).param("id", mxTxnId).update();
    }

    /** Partner "not before" (CH-27 §5.1): the delivery waits, lease released; the sweep re-triggers it after. */
    public boolean webhookParkUntil(String mxTxnId, java.time.Instant notBefore, String status) {
        return jdbc.sql("""
                UPDATE mx_webhook_delivery SET not_before = :nb, delivering_until = NULL, last_phase = 'POST',
                       last_status = :s, last_reason = 'not-before', attempts = attempts + 1, updated_at = now()
                 WHERE mx_txn_id = :id AND status = 'PENDING'""")
                .param("nb", java.sql.Timestamp.from(notBefore)).param("s", status).param("id", mxTxnId).update() == 1;
    }

    /** Deliveries whose "not before" passed: cleared and returned for a webhook-dispatch trigger. */
    public List<String> releaseNotBefore(int limit) {
        return jdbc.sql("""
                UPDATE mx_webhook_delivery SET not_before = NULL, updated_at = now()
                 WHERE mx_txn_id IN (SELECT mx_txn_id FROM mx_webhook_delivery
                                      WHERE status = 'PENDING' AND not_before <= now()
                                      ORDER BY not_before LIMIT :n FOR UPDATE SKIP LOCKED)
                RETURNING mx_txn_id""").param("n", limit).query(String.class).list();
    }

    /** Re-delivery marking (TBL-CH36-09): same event_id and sequence, back to PENDING, nothing else changes. */
    public boolean webhookMarkRedelivery(String mxTxnId) {
        return jdbc.sql("""
                UPDATE mx_webhook_delivery SET status = 'PENDING', delivering_until = NULL, not_before = NULL,
                       last_reason = 'redelivery-marked', updated_at = now()
                 WHERE mx_txn_id = :id AND status IN ('UNDELIVERABLE', 'PENDING')
                   AND (delivered_sequence IS NULL OR delivered_sequence < sequence)""")
                .param("id", mxTxnId).update() == 1;
    }

    public void webhookUndeliverable(String mxTxnId, String phase, String status, String reason) {
        jdbc.sql("""
                UPDATE mx_webhook_delivery
                   SET status = 'UNDELIVERABLE', delivering_until = NULL, last_phase = :p, last_status = :s,
                       last_reason = :r, updated_at = now()
                 WHERE mx_txn_id = :id AND status = 'PENDING'""")
                .param("p", phase).param("s", status).param("r", reason).param("id", mxTxnId).update();
    }

    public record TxnView(String mxTxnId, String clientId, String opPaymentRef, String amount, String currency,
                          String purpose, TxnState state, String ngbRef, String createdAt, String updatedAt,
                          String statusBeforeException) {
        /** Partner status; RECON_EXCEPTION keeps the status the partner already had (CH-06 §7C). */
        public String partnerStatus() {
            return state == TxnState.RECON_EXCEPTION && statusBeforeException != null
                    ? statusBeforeException : state.partnerStatus();
        }
    }

    public Optional<TxnView> find(String mxTxnId) {
        return jdbc.sql("""
                SELECT mx_txn_id, client_id, op_payment_ref, amount_text, currency, purpose, state, ngb_ref,
                       to_char(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'),
                       to_char(updated_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'), status_before_exception
                  FROM mx_transaction WHERE mx_txn_id = :id""")
                .param("id", mxTxnId)
                .query((rs, i) -> new TxnView(rs.getString(1), rs.getString(2), rs.getString(3), rs.getString(4),
                        rs.getString(5), rs.getString(6), TxnState.valueOf(rs.getString(7)), rs.getString(8),
                        rs.getString(9), rs.getString(10), rs.getString(11)))
                .optional();
    }

    public record Claim(String mxTxnId, int claimVersion, String e2eId, String amount, String currency,
                        String creditorNgbAccount) {}

    /** RECEIVED -> SUBMITTING with a version fence. Empty when another consumer already claimed it. */
    public Optional<Claim> claim(String mxTxnId) {
        return jdbc.sql("""
                UPDATE mx_transaction SET state = 'SUBMITTING', claim_version = claim_version + 1, updated_at = now(),
                       gate_waiting_since = NULL
                 WHERE mx_txn_id = :id AND state = 'RECEIVED' AND flagged IS NULL
                   -- DR hold (D-021 extended by P-010): no claim while the site hold is on or the row is held
                   AND NOT EXISTS (SELECT 1 FROM mx_dr_site s WHERE s.mode = 'DR_HOLD')
                   AND NOT EXISTS (SELECT 1 FROM mx_dr_hold h
                                    WHERE h.kind = 'ROW' AND h.hold_value = mx_transaction.mx_txn_id AND h.status = 'HELD')
                   -- S5 (CH-13 §4 rule 7): a fee payment is never dispatched with an expired quote
                   AND (quote_id IS NULL OR EXISTS (SELECT 1 FROM mx_quote q
                                                     WHERE q.quote_id = mx_transaction.quote_id AND q.expires_at > now()))
                RETURNING mx_txn_id, claim_version, e2e_id, amount_text, currency, creditor_ngb_account""")
                .param("id", mxTxnId)
                .query((rs, i) -> new Claim(rs.getString(1), rs.getInt(2), rs.getString(3), rs.getString(4),
                        rs.getString(5), rs.getString(6)))
                .optional();
    }

    /**
     * Dispatch gate (M20): serialises claims for the rest of the transaction so the in-flight count cannot be
     * overtaken by a concurrent claim. A transaction-scoped advisory lock: released at commit or rollback.
     */
    /**
     * Serialises the inserts of extra dispatch triggers (gate pump, quick and D-021 re-drives) for the rest of the
     * transaction (M26, oracle O24). Each checks "nothing unpublished for this payment" first; without the lock two
     * transactions could both insert for one payment, take outbox ids in one order and commit in the other, and the relay
     * would publish the higher id first. The second inserter now waits, and its statement sees the first one's row.
     */
    public void lockTriggerInserts() {
        jdbc.sql("SELECT pg_advisory_xact_lock(5573297251264442934)").query(Object.class).list();   // 'MXTRIG26'
    }

    public void lockDispatchGate() {
        jdbc.sql("SELECT pg_advisory_xact_lock(4995138123776327681)").query(Object.class).list();
    }

    /** Payments claimed and not yet given an outcome: the SubmitTransfer calls NGB may be handling now. */
    public int countSubmitting() {
        return jdbc.sql("SELECT count(*) FROM mx_transaction WHERE state = 'SUBMITTING'").query(Integer.class).single();
    }

    /** Claims within {@code window}: older ones cannot still have a call open at NGB (M21). */
    public int countSubmittingSince(java.time.Duration window) {
        return jdbc.sql("SELECT count(*) FROM mx_transaction WHERE state = 'SUBMITTING' AND updated_at > now() - CAST(:w AS interval)")
                .param("w", window.toMillis() + " milliseconds").query(Integer.class).single();
    }

    /** True when the row could be claimed now apart from the gate (RECEIVED and not flagged). */
    public boolean claimable(String mxTxnId) {
        return jdbc.sql("SELECT count(*) FROM mx_transaction WHERE mx_txn_id = :id AND state = 'RECEIVED' AND flagged IS NULL")
                .param("id", mxTxnId).query(Integer.class).single() == 1;
    }

    /** Compare-and-set transition; returns false on a stale claim_version or unexpected state (L1, L2). */
    public boolean transition(String mxTxnId, int claimVersion, TxnState from, TxnState to, String ngbRef,
                              Duration nextInquiryIn) {
        return jdbc.sql("""
                UPDATE mx_transaction
                   SET state = :to, ngb_ref = COALESCE(:ref, ngb_ref), updated_at = now(),
                       completed_at = CASE WHEN :to = 'COMPLETED' THEN now() ELSE completed_at END,
                       status_before_exception = CASE WHEN :to = 'RECON_EXCEPTION' THEN
                           CASE state WHEN 'COMPLETED' THEN 'COMPLETED' WHEN 'SETTLED' THEN 'COMPLETED'
                                      WHEN 'FAILED' THEN 'FAILED' WHEN 'REVERSAL_PENDING' THEN 'REVERSING'
                                      WHEN 'REVERSED' THEN 'REVERSED' ELSE 'PENDING' END
                           ELSE status_before_exception END,
                       state_before_reversal = CASE WHEN :to = 'REVERSAL_PENDING' AND state IN ('COMPLETED', 'SETTLED')
                           THEN state ELSE state_before_reversal END,
                       unknown_since   = CASE WHEN :to = 'UNKNOWN' THEN COALESCE(unknown_since, now()) ELSE unknown_since END,
                       next_inquiry_at = CASE WHEN :to = 'UNKNOWN' THEN now() + CAST(:nxt AS interval) ELSE NULL END,
                       inquiry_lease_until = NULL
                 WHERE mx_txn_id = :id AND claim_version = :cv AND state = :from""")
                .param("to", to.name()).param("ref", ngbRef)
                .param("nxt", (nextInquiryIn == null ? 0 : nextInquiryIn.toMillis()) + " milliseconds")
                .param("id", mxTxnId).param("cv", claimVersion).param("from", from.name())
                .update() == 1;
    }

    public record InquiryItem(String mxTxnId, String e2eId, int claimVersion, int attempts, long unknownForSeconds,
                              String creditorNgbAccount) {}

    /** Leases due UNKNOWN payments to one inquiry worker (D-017); SKIP LOCKED keeps workers apart. */
    public List<InquiryItem> leaseInquiries(int limit, Duration lease) {
        return jdbc.sql("""
                UPDATE mx_transaction t SET inquiry_lease_until = now() + CAST(:lease AS interval)
                  FROM (SELECT mx_txn_id FROM mx_transaction
                         WHERE state = 'UNKNOWN' AND next_inquiry_at <= now()
                           AND (inquiry_lease_until IS NULL OR inquiry_lease_until < now())
                         ORDER BY next_inquiry_at LIMIT :lim FOR UPDATE SKIP LOCKED) due
                 WHERE t.mx_txn_id = due.mx_txn_id
                RETURNING t.mx_txn_id, t.e2e_id, t.claim_version, t.inquiry_attempts,
                          CAST(EXTRACT(EPOCH FROM now() - t.unknown_since) AS bigint), t.creditor_ngb_account""")
                .param("lease", lease.toMillis() + " milliseconds").param("lim", limit)
                .query((rs, i) -> new InquiryItem(rs.getString(1), rs.getString(2), rs.getInt(3), rs.getInt(4),
                        rs.getLong(5), rs.getString(6)))
                .list();
    }

    public Optional<InquiryItem> inquiryContext(String mxTxnId, int claimVersion) {
        return jdbc.sql("""
                SELECT mx_txn_id, e2e_id, claim_version, inquiry_attempts,
                       CAST(EXTRACT(EPOCH FROM now() - unknown_since) AS bigint), creditor_ngb_account
                  FROM mx_transaction
                 WHERE mx_txn_id = :id AND claim_version = :cv AND state = 'UNKNOWN' FOR UPDATE""")
                .param("id", mxTxnId).param("cv", claimVersion)
                .query((rs, i) -> new InquiryItem(rs.getString(1), rs.getString(2), rs.getInt(3), rs.getInt(4),
                        rs.getLong(5), rs.getString(6)))
                .optional();
    }

    public void rescheduleInquiry(String mxTxnId, int claimVersion, Duration delay) {
        jdbc.sql("""
                UPDATE mx_transaction
                   SET inquiry_attempts = inquiry_attempts + 1, inquiry_lease_until = NULL,
                       next_inquiry_at = now() + CAST(:d AS interval), updated_at = now()
                 WHERE mx_txn_id = :id AND claim_version = :cv AND state = 'UNKNOWN'""")
                .param("d", delay.toMillis() + " milliseconds").param("id", mxTxnId).param("cv", claimVersion)
                .update();
    }

    public record OutboxRow(long id, String routingKey, String payload) {}

    public List<OutboxRow> lockUnpublished(int batch) {
        return jdbc.sql("""
                SELECT o.id, o.routing_key, o.payload::text FROM mx_outbox o
                 WHERE o.published_at IS NULL
                   -- only the earliest unpublished row of each aggregate: per-aggregate order holds across batches,
                   -- batch confirms and competing relay replicas (D-023, CH-08 §8C)
                   AND NOT EXISTS (SELECT 1 FROM mx_outbox e
                                    WHERE e.aggregate_id = o.aggregate_id AND e.id < o.id AND e.published_at IS NULL)
                 ORDER BY o.id LIMIT :n FOR UPDATE SKIP LOCKED""")
                .param("n", batch)
                .query((rs, i) -> new OutboxRow(rs.getLong(1), rs.getString(2), rs.getString(3)))
                .list();
    }

    public void markPublished(List<Long> ids) {
        if (ids.isEmpty()) return;
        jdbc.sql("UPDATE mx_outbox SET published_at = now() WHERE id IN (:ids)").param("ids", ids).update();
    }

    /** D-021 re-drive: RECEIVED payments whose dispatch trigger was lost get a fresh event. */
    public int redriveStaleReceived(Duration olderThan) {
        lockTriggerInserts();
        return jdbc.sql("""
                INSERT INTO mx_outbox (aggregate_id, routing_key, payload)
                SELECT mx_txn_id, 'payment.received',
                       jsonb_build_object('mx_txn_id', mx_txn_id, 'redrive', true)
                  FROM mx_transaction
                 WHERE state = 'RECEIVED' AND updated_at < now() - CAST(:d AS interval)
                   AND NOT EXISTS (SELECT 1 FROM mx_outbox o
                                    WHERE o.aggregate_id = mx_transaction.mx_txn_id AND o.published_at IS NULL)""")
                .param("d", olderThan.toMillis() + " milliseconds")
                .update();
    }

    /**
     * Quick re-drive (M21, D-021 adapted): RECEIVED payments whose last dispatch trigger was created more than
     * {@code stale} ago, with nothing unpublished, gets a fresh payment.received. Skips rows the claim would refuse
     * anyway (flagged, DR site or row hold) and rows whose NOT_SENT retries are spent (left to the backstop re-drive,
     * so NOT_SENT's bound is unchanged). Duplicates are harmless: the claim's compare-and-set lets one through.
     */
    public int redriveLostTriggers(Duration stale, int maxNotSentRetries, int limit) {
        lockTriggerInserts();
        return jdbc.sql("""
                INSERT INTO mx_outbox (aggregate_id, routing_key, payload)
                SELECT t.mx_txn_id, 'payment.received', jsonb_build_object('mx_txn_id', t.mx_txn_id, 'redrive', 'lost-trigger')
                  FROM mx_transaction t
                 WHERE t.state = 'RECEIVED' AND t.flagged IS NULL
                   AND t.updated_at < now() - CAST(:d AS interval)
                   AND NOT EXISTS (SELECT 1 FROM mx_dr_site s WHERE s.mode = 'DR_HOLD')
                   AND NOT EXISTS (SELECT 1 FROM mx_dr_hold h
                                    WHERE h.kind = 'ROW' AND h.hold_value = t.mx_txn_id AND h.status = 'HELD')
                   AND NOT EXISTS (SELECT 1 FROM mx_outbox o WHERE o.aggregate_id = t.mx_txn_id
                                      AND (o.published_at IS NULL
                                           OR (o.routing_key IN ('payment.received', 'payment.retry')
                                               AND o.created_at > now() - CAST(:d AS interval))))
                   AND (SELECT count(*) FROM mx_journal j
                         WHERE j.mx_txn_id = t.mx_txn_id AND j.entry_type = 'OUTCOME_NOT_SENT') <= :max
                 ORDER BY t.updated_at
                 LIMIT :n""")
                .param("d", stale.toMillis() + " milliseconds").param("max", maxNotSentRetries).param("n", limit)
                .update();
    }

    /**
     * Quick re-drive for webhooks (M21): a PENDING delivery untouched for {@code stale}, with no lease, no partner
     * not-before ahead, nothing unpublished and no webhook trigger created within {@code stale}, lost its trigger
     * (MI's retries ran out while MXTL could not record them): a fresh payment.webhook-retry (webhook-dispatch only)
     * with the same event_id and sequence, as for re-delivery marking.
     */
    public int redriveLostWebhooks(Duration stale, int limit) {
        return jdbc.sql("""
                INSERT INTO mx_outbox (aggregate_id, routing_key, payload)
                SELECT d.mx_txn_id, 'payment.webhook-retry', jsonb_build_object('mx_txn_id', d.mx_txn_id, 'reason', 'lost-trigger')
                  FROM mx_webhook_delivery d
                 WHERE d.status = 'PENDING' AND d.updated_at < now() - CAST(:d AS interval)
                   AND (d.delivering_until IS NULL OR d.delivering_until < now())
                   AND (d.not_before IS NULL OR d.not_before <= now())
                   AND NOT EXISTS (SELECT 1 FROM mx_outbox o WHERE o.aggregate_id = d.mx_txn_id
                                      AND (o.published_at IS NULL
                                           OR (o.routing_key IN ('payment.final', 'payment.webhook-retry')
                                               AND o.created_at > now() - CAST(:d AS interval))))
                 ORDER BY d.updated_at
                 LIMIT :n""")
                .param("d", stale.toMillis() + " milliseconds").param("n", limit).update();
    }

    /** The dispatch gate refused this payment's claim: it waits in line (first refusal time kept). */
    public void markGateWaiting(String mxTxnId) {
        jdbc.sql("UPDATE mx_transaction SET gate_waiting_since = coalesce(gate_waiting_since, now()) WHERE mx_txn_id = :id AND state = 'RECEIVED'")
                .param("id", mxTxnId).update();
    }

    /**
     * Gate pump (M21): a fresh dispatch trigger for up to {@code n} of the longest-waiting payments (RECEIVED, nothing
     * unpublished for them). Called for each freed slot, so the gate stays full without a retry storm.
     */
    public int pumpGate(int n) {
        if (n <= 0) return 0;
        lockTriggerInserts();
        return jdbc.sql("""
                INSERT INTO mx_outbox (aggregate_id, routing_key, payload)
                SELECT t.mx_txn_id, 'payment.received', jsonb_build_object('mx_txn_id', t.mx_txn_id, 'redrive', 'gate')
                  FROM mx_transaction t
                 WHERE t.gate_waiting_since IS NOT NULL AND t.state = 'RECEIVED'
                   AND NOT EXISTS (SELECT 1 FROM mx_outbox o WHERE o.aggregate_id = t.mx_txn_id AND o.published_at IS NULL)
                 ORDER BY t.gate_waiting_since
                 LIMIT :n""").param("n", n).update();
    }

    /**
     * Dispatch deadline (D-021): a claim whose outcome never arrived may have reached NGB, so it
     * goes to UNKNOWN for inquiry, never back to RECEIVED.
     */
    public int sweepStaleSubmitting(Duration deadline, Duration firstInquiry) {
        return jdbc.sql("""
                WITH stale AS (
                  UPDATE mx_transaction
                     SET state = 'UNKNOWN', unknown_since = now(), next_inquiry_at = now() + CAST(:fi AS interval),
                         updated_at = now()
                   WHERE state = 'SUBMITTING' AND updated_at < now() - CAST(:d AS interval)
                  RETURNING mx_txn_id, claim_version)
                INSERT INTO mx_journal (mx_txn_id, entry_type, from_state, to_state, claim_version, evidence)
                SELECT mx_txn_id, 'DISPATCH_DEADLINE', 'SUBMITTING', 'UNKNOWN', claim_version,
                       '{"evidence_type":"NO_OUTCOME_BEFORE_DEADLINE"}'::jsonb
                  FROM stale""")
                .param("d", deadline.toMillis() + " milliseconds")
                .param("fi", firstInquiry.toMillis() + " milliseconds")
                .update();
    }

    public int deleteExpiredIdempotency(Duration retention, int batch) {
        return jdbc.sql("""
                DELETE FROM mx_idempotency WHERE ctid IN (
                  SELECT ctid FROM mx_idempotency WHERE created_at < now() - CAST(:r AS interval) LIMIT :n)""")
                .param("r", retention.toMillis() + " milliseconds").param("n", batch)
                .update();
    }

    // ---- shared by dispatch, inquiry, saga and reconciliation ----

    /**
     * Partner-visible status change (COMPLETED, FAILED, REVERSING, REVERSED; CH-06 §7C): payment.final event and
     * webhook delivery in the caller's transaction. Each change raises the delivery sequence (CH-17).
     */
    public void emitPaymentFinal(String mxTxnId, TxnState target) {
        if (target != TxnState.COMPLETED && target != TxnState.FAILED
                && target != TxnState.REVERSAL_PENDING && target != TxnState.REVERSED) return;
        long outboxId = outbox(mxTxnId, "payment.final",
                io.meridian.mxtl.domain.Json.objectString(java.util.Map.of("mx_txn_id", mxTxnId, "state", target.name())));
        upsertWebhookDelivery(mxTxnId, "evt-" + outboxId);
    }

    public record TxnRow(String mxTxnId, String e2eId, String clientId, TxnState state, int claimVersion, String ngbRef,
                         java.math.BigDecimal amount, String amountText, String currency, String creditor,
                         String purpose, String flagged, String quoteId, String refundOf) {}

    private static final String TXN_COLS = """
            mx_txn_id, e2e_id, client_id, state, claim_version, ngb_ref, amount, amount_text, currency,
            creditor_ngb_account, purpose, flagged, quote_id, refund_of""";

    private static TxnRow txn(java.sql.ResultSet rs) throws java.sql.SQLException {
        return new TxnRow(rs.getString(1), rs.getString(2), rs.getString(3), TxnState.valueOf(rs.getString(4)),
                rs.getInt(5), rs.getString(6), rs.getBigDecimal(7), rs.getString(8), rs.getString(9), rs.getString(10),
                rs.getString(11), rs.getString(12), rs.getString(13), rs.getString(14));
    }

    public Optional<TxnRow> lockTxn(String mxTxnId) {
        return jdbc.sql("SELECT " + TXN_COLS + " FROM mx_transaction WHERE mx_txn_id = :id FOR UPDATE")
                .param("id", mxTxnId).query((rs, i) -> txn(rs)).optional();
    }

    public Optional<TxnRow> lockTxnByE2e(String e2eId) {
        return jdbc.sql("SELECT " + TXN_COLS + " FROM mx_transaction WHERE e2e_id = :e FOR UPDATE")
                .param("e", e2eId).query((rs, i) -> txn(rs)).optional();
    }

    /** CANCELLED_BEFORE_DISPATCH (CH-13 §3 step 2): lawful under I1 only for a provably unsent, unflagged row. */
    public boolean cancelReceived(String mxTxnId) {
        return jdbc.sql("""
                UPDATE mx_transaction SET state = 'FAILED', updated_at = now()
                 WHERE mx_txn_id = :id AND state = 'RECEIVED' AND flagged IS NULL AND posted_hint_at IS NULL""")
                .param("id", mxTxnId).update() == 1;
    }

    public void flag(String mxTxnId, String flag) {
        jdbc.sql("UPDATE mx_transaction SET flagged = coalesce(flagged, :f), posted_hint_at = coalesce(posted_hint_at, now()), updated_at = now() WHERE mx_txn_id = :id")
                .param("f", flag).param("id", mxTxnId).update();
    }

    public void setPostedHint(String mxTxnId) {
        jdbc.sql("UPDATE mx_transaction SET posted_hint_at = coalesce(posted_hint_at, now()) WHERE mx_txn_id = :id")
                .param("id", mxTxnId).update();
    }

    /** The state a REVERSAL_PENDING row had before REVERSAL_REQUESTED (COMPLETED or SETTLED). */
    public Optional<TxnState> stateBeforeReversal(String mxTxnId) {
        return jdbc.sql("SELECT state_before_reversal FROM mx_transaction WHERE mx_txn_id = :id")
                .param("id", mxTxnId).query(String.class).optional().map(TxnState::valueOf);
    }

    public boolean isReversalRecord(String e2eId, long fileId, int recNo) {
        return jdbc.sql("""
                SELECT EXISTS (SELECT 1 FROM mx_settlement_record
                                WHERE e2e_id = :e AND file_id = :f AND rec_no = :n AND rec_type = 'REV')""")
                .param("e", e2eId).param("f", fileId).param("n", recNo).query(Boolean.class).single();
    }

    /** A REV record for this e2e_id was already classified (D-CH40-3: no refund after a matched reversal). */
    public boolean hasMatchedReversal(String e2eId) {
        return jdbc.sql("""
                SELECT EXISTS (SELECT 1 FROM mx_settlement_record
                                WHERE e2e_id = :e AND rec_type = 'REV' AND outcome IS NOT NULL)""")
                .param("e", e2eId).query(Boolean.class).single();
    }

    public boolean hasLiveRefund(String mxTxnId) {
        return jdbc.sql("SELECT EXISTS (SELECT 1 FROM mx_transaction WHERE refund_of = :id AND state <> 'FAILED')")
                .param("id", mxTxnId).query(Boolean.class).single();
    }

    public int countFailedRefunds(String mxTxnId) {
        return jdbc.sql("SELECT count(*) FROM mx_transaction WHERE refund_of = :id AND state = 'FAILED'")
                .param("id", mxTxnId).query(Integer.class).single();
    }

    public int currencyExponent(String currency) {
        return jdbc.sql("SELECT iso_minor_units FROM mx_currency WHERE code = :c").param("c", currency)
                .query(Integer.class).optional().orElse(-1);
    }
}
