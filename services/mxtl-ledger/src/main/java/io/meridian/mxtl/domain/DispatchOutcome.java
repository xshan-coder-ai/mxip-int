package io.meridian.mxtl.domain;

/**
 * What MI reports after an NGB call. The ledger, not MI, maps it to a state, and it refuses a
 * FAILED without definitive evidence (invariant I1): a timeout is never a failure.
 */
public enum DispatchOutcome {
    /** NGB confirmed the posting (ngb_ref present). */
    COMPLETED,
    /** NGB returned a documented business rejection: definitive evidence it did not post. */
    REJECTED_BY_BANK,
    /** Connection refused before any request byte was sent: safe to retry with the same e2e_id. */
    NOT_SENT,
    /** Read timeout, reset after send, 5xx, unparseable reply: outcome unknown. */
    AMBIGUOUS;

    public TxnState targetState() {
        return switch (this) {
            case COMPLETED -> TxnState.COMPLETED;
            case REJECTED_BY_BANK -> TxnState.FAILED;
            case NOT_SENT -> TxnState.RECEIVED;
            case AMBIGUOUS -> TxnState.UNKNOWN;
        };
    }

    public static DispatchOutcome parse(String s) {
        try {
            return valueOf(s);
        } catch (IllegalArgumentException | NullPointerException e) {
            // Anything MI cannot classify is ambiguous by definition.
            return AMBIGUOUS;
        }
    }
}
