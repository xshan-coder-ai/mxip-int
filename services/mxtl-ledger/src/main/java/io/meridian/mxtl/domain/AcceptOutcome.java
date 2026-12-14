package io.meridian.mxtl.domain;

import java.util.Arrays;

/**
 * Result of the accept transaction. Only 202 and ledger-side 422 are stored for replay
 * (D-016, D-CH37-4); 409 and 503 are never stored.
 */
public record AcceptOutcome(int status, String mediaType, byte[] body, String mxTxnId, boolean replayed) {

    public static final String JSON = "application/json";
    public static final String PROBLEM = "application/problem+json";

    /** Decide what to do when a record already exists for (client_id, key). */
    public static Decision onExisting(byte[] storedFingerprint, short storedFpVersion, byte[] requestFingerprint) {
        // A record from another fingerprint version is not comparable. Versions are rolled only
        // after a grace period >= key retention (24 h, D-010), so this branch should never fire;
        // if it does, refuse rather than risk replaying another request's answer.
        if (storedFpVersion != Fingerprint.VERSION) return Decision.MISMATCH;
        return Arrays.equals(storedFingerprint, requestFingerprint) ? Decision.REPLAY : Decision.MISMATCH;
    }

    public enum Decision { REPLAY, MISMATCH }
}
