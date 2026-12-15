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
    private final SagaService sagas;

    public AcceptService(LedgerRepository repo, MxtlProperties props, SagaService sagas) {
        this.repo = repo;
        this.props = props;
        this.sagas = sagas;
    }

    /** Thrown inside the transaction so it rolls back; carries nothing that is stored. */
    public static class DuplicateReferenceException extends RuntimeException {
        public DuplicateReferenceException() { super("duplicate op_payment_ref", null, false, false); }
    }

    public static final String DR_HOLD = "dr-hold";

    @Transactional
    public AcceptOutcome accept(String clientId, UUID key, PaymentRequest req, String correlationId) {
        repo.setLocalTimeouts(props.accept().lockTimeout(), props.accept().statementTimeout());

        short fpVersion = Fingerprint.versionFor(req);
        byte[] fp = Fingerprint.of(API, req);
        String mxTxnId = Ulid.next();
        Optional<MoneyRules.Violation> violation = MoneyRules.check(req.amount(), req.currency(), repo.currencyDecimals(clientId));
        // Quote Q checks (D-026, TBL-CH45-03); locks the quote's saga so a concurrent accept waits, then fails.
        Optional<String[]> quoteViolation = violation.isPresent() ? Optional.empty() : sagas.checkAccept(clientId, req);

        int status;
        String mediaType;
        byte[] body;
        String problemType = null;
        if (violation.isPresent()) {
            status = 422;
            mediaType = AcceptOutcome.PROBLEM;
            problemType = violation.get().problemType();
            body = Json.problem(422, problemType, "Payment rejected", violation.get().detail(), mxTxnId);
        } else if (quoteViolation.isPresent()) {
            status = 422;
            mediaType = AcceptOutcome.PROBLEM;
            problemType = quoteViolation.get()[0];
            body = Json.problem(422, problemType, "Payment rejected", quoteViolation.get()[1], mxTxnId);
        } else {
            status = 202;
            mediaType = AcceptOutcome.JSON;
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("mx_txn_id", mxTxnId);
            m.put("op_payment_ref", req.opPaymentRef());
            m.put("status", "PENDING");
            body = Json.object(m);
        }

        // DR hold (D-CH33-3, TBL-CH36-09; D-011/D-016 extended by P-010): a key or reference on the lost-window
        // register is refused until reconciliation ends its entry. Nothing is stored (409 is never stored, D-016).
        if (repo.drHeld(clientId, req.opPaymentRef(), key)) {
            return new AcceptOutcome(409, AcceptOutcome.PROBLEM, Json.problem(409, DR_HOLD, "Payment held by DR reconciliation",
                    "this reference or key is on the DR lost-window register; retry later", null), null, false);
        }

        if (!repo.insertIdempotency(clientId, key, fpVersion, fp, mxTxnId, status, mediaType, body)) {
            // The key exists and its first request committed: replay or refuse, store nothing new.
            LedgerRepository.StoredResponse stored = repo.findIdempotency(clientId, key)
                    .orElseThrow(() -> new IllegalStateException("conflict without a committed row"));
            return switch (AcceptOutcome.onExisting(stored.fingerprint(), stored.fpVersion(), fp, fpVersion)) {
                case REPLAY -> new AcceptOutcome(stored.status(), stored.mediaType(), stored.body(), stored.mxTxnId(), true);
                case MISMATCH -> new AcceptOutcome(422, AcceptOutcome.PROBLEM,
                        Json.problem(422, "idempotency-key-reused", "Idempotency-Key reused",
                                "this key was used with a different request", null), null, false);
            };
        }

        if (status == 422) {
            repo.insertTransaction(mxTxnId, clientId, req, TxnState.REJECTED);
            Map<String, Object> ev = new LinkedHashMap<>();
            ev.put("problem", problemType);
            ev.put("quote_id", req.quoteId());            // raw, as sent; the REJECTED row never holds the quote
            repo.journal(mxTxnId, "REJECTED_AT_ACCEPT", null, TxnState.REJECTED, 0, Json.objectString(ev), correlationId);
            return new AcceptOutcome(status, mediaType, body, mxTxnId, false);
        }

        try {
            repo.insertTransaction(mxTxnId, clientId, req, TxnState.RECEIVED);
        } catch (DuplicateKeyException e) {
            throw new DuplicateReferenceException();
        }
        if (req.quoteId() != null) sagas.attachPayment(req.quoteId(), mxTxnId);   // FEE_QUOTED -> PAYMENT_PENDING, same tx
        repo.journal(mxTxnId, "ACCEPTED", null, TxnState.RECEIVED, 0, "{}", correlationId);
        Map<String, Object> event = new LinkedHashMap<>();
        event.put("mx_txn_id", mxTxnId);
        event.put("correlation_id", correlationId);
        repo.outbox(mxTxnId, "payment.received", Json.objectString(event));
        return new AcceptOutcome(status, mediaType, body, mxTxnId, false);
    }
}
