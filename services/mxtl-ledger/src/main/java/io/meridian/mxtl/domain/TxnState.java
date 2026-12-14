package io.meridian.mxtl.domain;

import java.util.EnumSet;
import java.util.Map;
import java.util.Set;

/**
 * Canonical transaction states (CASE_STUDY §6). UNKNOWN is resolved only by inquiry,
 * a late response or reconciliation, never by a timeout rule (I2).
 */
public enum TxnState {
    RECEIVED, REJECTED, SUBMITTING, UNKNOWN, COMPLETED, FAILED,
    REVERSAL_PENDING, REVERSED, SETTLED, RECON_EXCEPTION;

    private static final Map<TxnState, Set<TxnState>> ALLOWED = Map.of(
            // RECEIVED -> FAILED only as CANCELLED_BEFORE_DISPATCH of a provably unsent row (CH-13 §3, CH-45 §4.3).
            RECEIVED, EnumSet.of(SUBMITTING, FAILED),
            // NOT_SENT (connect failure before any byte reached NGB) returns the claim to RECEIVED.
            SUBMITTING, EnumSet.of(COMPLETED, FAILED, UNKNOWN, RECEIVED),
            UNKNOWN, EnumSet.of(COMPLETED, FAILED, RECON_EXCEPTION),
            COMPLETED, EnumSet.of(SETTLED, RECON_EXCEPTION, REVERSAL_PENDING),
            // SETTLEMENT_BREAK on a resolved row (CH-40 TBL-CH40-04): the one automatic move off it.
            SETTLED, EnumSet.of(RECON_EXCEPTION),
            FAILED, EnumSet.of(RECON_EXCEPTION),
            REVERSAL_PENDING, EnumSet.of(REVERSED, RECON_EXCEPTION),
            RECON_EXCEPTION, EnumSet.of(COMPLETED, FAILED, SETTLED, REVERSED));

    public boolean canTransitionTo(TxnState target) {
        return ALLOWED.getOrDefault(this, Set.of()).contains(target);
    }

    public boolean isFinal() {
        return this == REJECTED || this == FAILED || this == SETTLED || this == REVERSED;
    }

    /** Partner-facing status (CH-06 §7C): partners never see internal dispatch states. */
    public String partnerStatus() {
        return switch (this) {
            case RECEIVED, SUBMITTING, UNKNOWN -> "PENDING";
            case COMPLETED, SETTLED -> "COMPLETED";
            case FAILED, REJECTED -> "FAILED";
            case REVERSAL_PENDING, REVERSED -> "REVERSED";
            case RECON_EXCEPTION -> "PENDING";
        };
    }
}
