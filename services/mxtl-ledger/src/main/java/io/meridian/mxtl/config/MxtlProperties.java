package io.meridian.mxtl.config;

import java.time.Duration;
import org.springframework.boot.context.properties.ConfigurationProperties;

@ConfigurationProperties(prefix = "mxtl")
public record MxtlProperties(Accept accept, Idempotency idempotency, Outbox outbox, Inquiry inquiry, Redrive redrive,
                             Dispatch dispatch, Webhooks webhooks, Saga saga, Recon recon) {

    public record Accept(Duration lockTimeout, Duration statementTimeout) {}

    public record Idempotency(Duration retention, int cleanupBatch) {}

    /**
     * @param batchConfirms publish a whole batch, then wait for all confirms (true, M12); false confirms each row before
     *                      sending the next (pre-M12, kept for the relay throughput comparison)
     */
    public record Outbox(String exchange, Duration pollInterval, int batchSize, Duration confirmTimeout,
                         boolean batchConfirms) {}

    public record Inquiry(Duration firstDelay, Duration backoffMax, Duration lease, Duration finalityWindow) {}

    /**
     * maxInFlight (M20, CH-32 §6: 2 x C + R <= L): the most payments in SUBMITTING at once across every MI node, i.e.
     * the SubmitTransfer calls NGB may see in parallel (claim to outcome, a superset of the call itself). 0 = no gate.
     * Production: L minus the inquiry budget R (placeholder until Q-041 gives L).
     */
    /**
     * inFlightWindow (M21): a SUBMITTING claim older than this cannot still have a call open at NGB (MI's NGB endpoint
     * times out first), so it no longer counts toward maxInFlight; otherwise claims stranded by an MXTL outage would
     * block the gate until the dispatch deadline. Must exceed MI's NGB timeout plus the outcome call.
     */
    public record Dispatch(int maxNotSentRetries, int maxInFlight, java.time.Duration inFlightWindow) {}

    /**
     * targets: client_id -> registered HTTPS URL (only registered URLs are ever posted to: SSRF guard,
     * CH-12 §7); defaultTarget is for labs only and empty in production.
     */
    public record Webhooks(String signerUrl, Duration signerTimeout, Duration lease, String defaultTarget,
                           java.util.Map<String, String> targets, Duration notBeforeMin, Duration notBeforeMax) {}

    /**
     * receivedOlderThan: D-021's backstop re-drive of RECEIVED rows; submittingDeadline: SUBMITTING -> UNKNOWN.
     * triggerStale (M21): a RECEIVED payment with no dispatch trigger (payment.received / payment.retry) created for
     * this long, none unpublished and its NOT_SENT bound not spent gets a fresh trigger on the next quick pass (every
     * 10 s, and right after start): a trigger dropped while MXTL was down is replaced within about a minute. 0 = off.
     */
    public record Redrive(Duration receivedOlderThan, Duration submittingDeadline, Duration triggerStale) {}

    /**
     * Fee saga (CH-45). quoteValidity: CPR's expiry when absent; quoteSkew subtracted from it (60 s).
     * stepEventDeadline: a DUE step without an attempt is re-driven after it; attemptDeadline: an OPEN attempt
     * becomes CPR_UNKNOWN after it (60 s); reviewAfter: MANUAL_REVIEW at this step clock (60 min).
     * lateRegistration: CPR offers the late-registration operation (Q-066 (6)); else MANUAL_REVIEW.
     * listedRefusalCodes: CPR refusals that are definitive (Q-069): empty in production until CPR writes them.
     * refundCreditorAccount: test profiles only (the debited account is Q-050); empty = guard fails.
     */
    public record Saga(Duration quoteValidity, Duration quoteSkew, Duration stepEventDeadline, Duration attemptDeadline,
                       Duration reviewAfter, Duration timerInterval, boolean lateRegistration,
                       java.util.List<String> listedRefusalCodes, String refundCreditorAccount,
                       Duration cprDrainMargin, String cprTestPermit, Duration cprProbeInterval,
                       Duration cprOverrunGrace, Duration cprQuoteResolutionBound) {}

    /**
     * Reconciliation (CH-40). missingToleranceDays: business days a COMPLETED row may be missing before it opens
     * RECON_EXCEPTION (2); debitAccount: the account NGB debits (Q-050), empty = not compared (test profiles).
     */
    /**
     * @param reversalMechanism NGB profile {@code reversal_mechanism} (Q-051): {@code unknown} refuses every
     *                          REVERSAL_REQUESTED (D-CH40-3); {@code file} expects NGB's REV record as confirmation
     */
    public record Recon(Duration interval, int missingToleranceDays, String debitAccount, String sender,
                        java.util.List<String> versions, String reversalMechanism) {
        public boolean reversalsAllowed() {
            return reversalMechanism != null && !reversalMechanism.isBlank() && !"unknown".equals(reversalMechanism);
        }
    }
}
