package io.meridian.mxtl.web;

import io.meridian.mxtl.domain.Json;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.dao.DataAccessResourceFailureException;
import org.springframework.dao.PessimisticLockingFailureException;
import org.springframework.dao.QueryTimeoutException;
import org.springframework.http.HttpHeaders;
import org.springframework.http.ResponseEntity;
import org.springframework.transaction.CannotCreateTransactionException;
import org.springframework.web.bind.MethodArgumentNotValidException;
import org.springframework.web.bind.MissingRequestHeaderException;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;

/** Maps failures to RFC 9457 problems with the D-011 / D-016 codes. Nothing here is stored. */
@RestControllerAdvice
public class Problems {
    private static final Logger log = LoggerFactory.getLogger(Problems.class);

    public static ResponseEntity<byte[]> of(int status, String type, String detail, String mxTxnId) {
        ResponseEntity.BodyBuilder b = ResponseEntity.status(status)
                .header(HttpHeaders.CONTENT_TYPE, "application/problem+json");
        if (mxTxnId != null) b.header("X-MX-Txn-Id", mxTxnId);
        return b.body(Json.problem(status, type, detail, detail, mxTxnId));
    }

    /** lock_timeout (55P03) or statement_timeout (57014) while a same-key request is uncommitted. */
    @ExceptionHandler({PessimisticLockingFailureException.class, QueryTimeoutException.class})
    ResponseEntity<byte[]> inFlight(Exception e) {
        ResponseEntity<byte[]> r = of(409, "in-flight", "a request with this key is still being processed", null);
        return ResponseEntity.status(409).headers(r.getHeaders()).header(HttpHeaders.RETRY_AFTER, "1").body(r.getBody());
    }

    @ExceptionHandler({DataAccessResourceFailureException.class, CannotCreateTransactionException.class})
    ResponseEntity<byte[]> unavailable(Exception e) {
        log.error("ledger persistence unavailable: {}", e.toString());
        // Persistence unconfirmed: partner retries with the same key (F30-01).
        return of(503, "ledger-unavailable", "ledger temporarily unavailable", null);
    }

    @ExceptionHandler({MethodArgumentNotValidException.class, MissingRequestHeaderException.class})
    ResponseEntity<byte[]> invalid(Exception e) {
        return of(400, "invalid-request", "request failed validation", null);
    }
}
