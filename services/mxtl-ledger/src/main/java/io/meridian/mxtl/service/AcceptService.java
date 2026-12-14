package io.meridian.mxtl.service;

import io.meridian.mxtl.config.MxtlProperties;
import io.meridian.mxtl.domain.AcceptOutcome;
import io.meridian.mxtl.domain.Fingerprint;
import io.meridian.mxtl.domain.Json;
import io.meridian.mxtl.domain.MoneyRules;
import io.meridian.mxtl.domain.PaymentRequest;
import io.meridian.mxtl.domain.TxnState;
import io.meridian.mxtl.domain.Ulid;
import io.meridian.mxtl.repo.LedgerRepository;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * The accept transaction (D-015, D-016, D-CH37-1). One database transaction:
 * idempotency record -> money checks -> business reference -> transaction row, journal, outbox.
 * A concurrent same-key request waits on the primary key and replays once the first commits;
 * if the wait exceeds lock_timeout the caller maps SQLSTATE 55P03 to 409 in-flight.
 */
@Service
public class AcceptService {

    public static final String API = "payments.v1";

    private final LedgerRepository repo;
    private final MxtlProperties props;

    public AcceptService(LedgerRepository repo, MxtlProperties props) {
        this.repo = repo;
        this.props = props;
    }

    /** Thrown inside the transaction so it rolls back; carries nothing that is stored. */
    public static class DuplicateReferenceException extends RuntimeException {
        public DuplicateReferenceException() { super("duplicate op_payment_ref", null, false, false); }
    }

    @Transactional
    public AcceptOutcome accept(String clientId, UUID key, PaymentRequest req, String correlationId) {
        repo.setLocalTimeouts(props.accept().lockTimeout(), props.accept().statementTimeout());

        byte[] fp = Fingerprint.v1(API, req);
        String mxTxnId = Ulid.next();
        Optional<MoneyRules.Violation> violation = MoneyRules.check(req.amount(), req.currency(), repo.currencyDecimals());

        int status;
        String mediaType;
        byte[] body;
        if (violation.isPresent()) {
            status = 422;
            mediaType = AcceptOutcome.PROBLEM;
            body = Json.problem(422, violation.get().problemType(), "Payment rejected", violation.get().detail(), mxTxnId);
        } else {
            status = 202;
            mediaType = AcceptOutcome.JSON;
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("mx_txn_id", mxTxnId);
            m.put("op_payment_ref", req.opPaymentRef());
            m.put("status", "PENDING");
            body = Json.object(m);
        }

        if (!repo.insertIdempotency(clientId, key, Fingerprint.VERSION, fp, mxTxnId, status, mediaType, body)) {
            // The key exists and its first request committed: replay or refuse, store nothing new.
            LedgerRepository.StoredResponse stored = repo.findIdempotency(clientId, key)
                    .orElseThrow(() -> new IllegalStateException("conflict without a committed row"));
            return switch (AcceptOutcome.onExisting(stored.fingerprint(), stored.fpVersion(), fp)) {
                case REPLAY -> new AcceptOutcome(stored.status(), stored.mediaType(), stored.body(), stored.mxTxnId(), true);
                case MISMATCH -> new AcceptOutcome(422, AcceptOutcome.PROBLEM,
                        Json.problem(422, "idempotency-key-reused", "Idempotency-Key reused",
                                "this key was used with a different request", null), null, false);
            };
        }

        if (status == 422) {
            repo.insertTransaction(mxTxnId, clientId, req, TxnState.REJECTED);
            repo.journal(mxTxnId, "REJECTED_AT_ACCEPT", null, TxnState.REJECTED, 0,
                    Json.objectString(Map.of("problem", violation.get().problemType())), correlationId);
            return new AcceptOutcome(status, mediaType, body, mxTxnId, false);
        }

        try {
            repo.insertTransaction(mxTxnId, clientId, req, TxnState.RECEIVED);
        } catch (DuplicateKeyException e) {
            throw new DuplicateReferenceException();
        }
        repo.journal(mxTxnId, "ACCEPTED", null, TxnState.RECEIVED, 0, "{}", correlationId);
        Map<String, Object> event = new LinkedHashMap<>();
        event.put("mx_txn_id", mxTxnId);
        event.put("correlation_id", correlationId);
        repo.outbox(mxTxnId, "payment.received", Json.objectString(event));
        return new AcceptOutcome(status, mediaType, body, mxTxnId, false);
    }
}
