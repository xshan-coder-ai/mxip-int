package io.meridian.mxtl.service;

import io.meridian.mxtl.config.MxtlProperties;
import io.meridian.mxtl.domain.Fingerprint;
import io.meridian.mxtl.domain.Json;
import io.meridian.mxtl.domain.PaymentRequest;
import io.meridian.mxtl.domain.TxnState;
import io.meridian.mxtl.domain.Ulid;
import io.meridian.mxtl.repo.LedgerRepository;
import io.meridian.mxtl.repo.SagaRepository;
import io.meridian.mxtl.repo.SagaRepository.SagaRow;
import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;

/**
 * The permit-fee Process Manager (CH-45; D-026, D-CH45-1, D-CH45-2). The saga moves in the payment's own
 * transaction (S7); every CPR attempt is a fenced step row (S2); a refund needs CPR's definitive refusal (S1)
 * and exists once per saga (S3). CPR operating windows (D-CH43-2, CprWindowService) refuse new quotes whose validity
 * plus the payment's resolution bound reaches a window, refuse step claims while CPR is closed and hold new steps until
 * the window ends; SagaTimers drives the window's pause and release before the saga timers.
 */
@Service
public class SagaService {

    private static final Logger log = LoggerFactory.getLogger(SagaService.class);

    static final String FEE_QUOTED = "FEE_QUOTED", PAYMENT_PENDING = "PAYMENT_PENDING", PAID = "PAID",
            LATE_REG_REQUESTED = "LATE_REG_REQUESTED", CPR_UNKNOWN = "CPR_UNKNOWN", MANUAL_REVIEW = "MANUAL_REVIEW",
            COMPENSATING = "COMPENSATING", REGISTERED = "REGISTERED", ABANDONED = "ABANDONED", CLOSED = "CLOSED",
            REFUNDED = "REFUNDED";
    /** States in which a CPR step may run. */
    private static final Set<String> STEP_STATES = Set.of(PAID, LATE_REG_REQUESTED);
    /** Non-final states after PAID: a payment correction sends these to MANUAL_REVIEW (CH-45 §5.1). */
    private static final Set<String> AFTER_PAID_LIVE = Set.of(PAID, LATE_REG_REQUESTED, CPR_UNKNOWN, COMPENSATING);
    public static final String SAGA_CLIENT = "mx-saga";

    private final LedgerRepository ledger;
    private final SagaRepository sagas;
    private final MxtlProperties props;
    private final io.meridian.mxtl.saga.CprWindowService windows;

    public SagaService(LedgerRepository ledger, SagaRepository sagas, MxtlProperties props,
                       io.meridian.mxtl.saga.CprWindowService windows) {
        this.windows = windows;
        this.ledger = ledger;
        this.sagas = sagas;
        this.props = props;
    }

    private Duration review() {
        return props.saga().reviewAfter();
    }

    // ================================================================ quote Q (§3, D-026)

    public record QuoteResult(int status, String problemType, String detail, SagaRepository.QuoteView quote) {}

    /** POST /v1/quotes: MI records CPR's mapped QuoteFee fields before it answers Orbit Pay. */
    @Transactional
    public QuoteResult recordQuote(String clientId, String permitId, String cprQuoteRef, String amount, String currency,
                                   OffsetDateTime cprExpiresAt, String cprResponse) {
        Optional<SagaRepository.QuoteView> existing = sagas.findQuoteByRef(clientId, cprQuoteRef);
        if (existing.isPresent()) return new QuoteResult(200, null, null, existing.get());   // idempotent
        // T43-04 and the CH-45 §3 cut-off: no quote while CPR is closed, nor one whose validity plus the payment's
        // resolution bound reaches a window's drain margin
        OffsetDateTime capAt = OffsetDateTime.now(ZoneOffset.UTC).plus(props.saga().quoteValidity());
        OffsetDateTime validTo = cprExpiresAt == null || cprExpiresAt.isAfter(capAt) ? capAt : cprExpiresAt;
        if (windows.quoteCutOff(validTo.toInstant().plus(resolutionBound()))) {
            return new QuoteResult(503, "cpr-window", "a CPR window falls within the quote's validity", null);
        }

        int exp = sagas.currencyExponent(currency);
        if (exp < 0) return new QuoteResult(422, "validation", "unknown currency", null);
        long minor;
        try {
            minor = new BigDecimal(amount).movePointRight(exp).longValueExact();
        } catch (ArithmeticException | NumberFormatException e) {
            return new QuoteResult(422, "validation", "amount is not a valid " + currency + " amount", null);
        }
        if (minor <= 0) return new QuoteResult(422, "validation", "amount must be positive", null);
        // The partner pays the quote as stated, so state it at the precision partners may send (IQD: 0 places);
        // a CPR fee with more significant decimals than that cannot be paid and is not recorded.
        BigDecimal payable = new BigDecimal(amount).stripTrailingZeros();
        if (payable.scale() < 0) payable = payable.setScale(0);
        if (payable.scale() > sagas.maxAcceptDecimals(clientId, currency)) {
            return new QuoteResult(422, "validation", "fee is not payable at the partner precision for " + currency, null);
        }
        String payableText = payable.toPlainString();

        sagas.closeExpiredQuotedForPermit(permitId);                                      // S9 first closes an expired quote
        if (sagas.findLiveForPermit(permitId).isPresent()) {
            return new QuoteResult(409, "fee-payment-in-progress", "a fee payment for this permit is in progress", null);
        }
        OffsetDateTime now = OffsetDateTime.now(ZoneOffset.UTC);
        OffsetDateTime cap = now.plus(props.saga().quoteValidity());
        OffsetDateTime expires = (cprExpiresAt == null || cprExpiresAt.isAfter(cap) ? cap : cprExpiresAt)
                .minus(props.saga().quoteSkew());                                        // never valid here when expired at CPR
        String quoteId = Ulid.next();
        String sagaId = Ulid.next();
        sagas.insertQuote(quoteId, clientId, permitId, cprQuoteRef, minor, payableText, currency, expires,
                sha256(cprResponse == null ? "" : cprResponse));
        try {
            sagas.insertSaga(sagaId, quoteId, permitId, clientId, expires);
        } catch (org.springframework.dao.DuplicateKeyException e) {
            throw new FeeInProgressException();                                           // mx_one_live_saga backstop
        }
        sagas.journal(sagaId, "QUOTE_RECORDED", null, FEE_QUOTED, null, "PERMIT_FEE_QUOTE", "mi",
                Json.objectString(Map.of("cpr_quote_ref", cprQuoteRef, "amount_minor", minor, "currency", currency)));
        return new QuoteResult(201, null, null, sagas.findQuoteByRef(clientId, cprQuoteRef).orElseThrow());
    }

    /** Rolls the quote transaction back when the unique live-saga index fires under a race. */
    public static class FeeInProgressException extends RuntimeException {
        public FeeInProgressException() { super("fee-payment-in-progress", null, false, false); }
    }

    /** GET /v1/quotes/live: MI reuses an unexpired FEE_QUOTED quote of the same client; another live saga is 409. */
    @Transactional(readOnly = true)
    public QuoteResult liveQuote(String clientId, String permitId) {
        Optional<SagaRepository.QuoteView> live = sagas.findLiveForPermit(permitId);
        if (live.isEmpty()) return closedOr404("no live quote");
        SagaRepository.QuoteView q = live.get();
        if (FEE_QUOTED.equals(q.sagaState()) && !q.expired() && q.clientId().equals(clientId)) {
            return new QuoteResult(200, null, null, q);
        }
        if (FEE_QUOTED.equals(q.sagaState()) && q.expired()) {
            return closedOr404("the live quote has expired");   // recording closes it
        }
        return new QuoteResult(409, "fee-payment-in-progress", "a fee payment for this permit is in progress", null);
    }

    /** A new quote would follow (MI calls CPR): refused while CPR is closed (T43-04); a live quote is still reused. */
    private QuoteResult closedOr404(String detail) {
        if (windows.quoteCutOff(liveHorizon())) {
            return new QuoteResult(503, "cpr-window", "a CPR window falls within a new quote's validity", null);
        }
        return new QuoteResult(404, "not-found", detail, null);
    }

    private java.time.Duration resolutionBound() {
        java.time.Duration d = props.saga().cprQuoteResolutionBound();
        return d == null ? java.time.Duration.ofMinutes(15) : d;
    }

    /** A new quote's horizon: now + quote validity + the payment's resolution bound (CH-45 §3). */
    private java.time.Instant liveHorizon() {
        return java.time.Instant.now().plus(props.saga().quoteValidity()).plus(resolutionBound());
    }

    /** Seconds until no window falls within a new quote's horizon (Retry-After on a 503 cpr-window). */
    public long cprReopensInSeconds() {
        return windows.quoteRetryAfterSeconds(liveHorizon());
    }

    // ================================================================ accept (TBL-CH45-03)

    /** Checked inside the accept transaction, before the idempotency record. Locks the quote's saga. */
    public Optional<String[]> checkAccept(String clientId, PaymentRequest req) {
        boolean fee = "PERMIT_FEE".equals(req.purpose());
        if (fee != (req.quoteId() != null)) {
            return Optional.of(new String[] {"validation", "quote_id is required for PERMIT_FEE and only for PERMIT_FEE"});
        }
        if (!fee) return Optional.empty();
        Optional<SagaRepository.QuoteView> q = sagas.lockQuoteForAccept(req.quoteId());
        if (q.isEmpty() || !q.get().clientId().equals(clientId)) {
            return Optional.of(new String[] {"quote-invalid", "unknown quote_id"});
        }
        SagaRepository.QuoteView v = q.get();
        if (!FEE_QUOTED.equals(v.sagaState())) return Optional.of(new String[] {"quote-invalid", "quote already used"});
        if (v.expired()) return Optional.of(new String[] {"quote-invalid", "quote expired"});
        long minor;
        try {
            minor = new BigDecimal(req.amount()).movePointRight(sagas.currencyExponent(req.currency())).longValueExact();
        } catch (ArithmeticException | NumberFormatException e) {
            minor = -1;
        }
        if (!v.currency().equals(req.currency()) || minor != v.amountMinor()) {
            return Optional.of(new String[] {"quote-invalid", "amount and currency must equal the quote"});
        }
        return Optional.empty();
    }

    /** Same transaction as the RECEIVED row: FEE_QUOTED -> PAYMENT_PENDING (CAS). */
    public void attachPayment(String quoteId, String mxTxnId) {
        SagaRepository.QuoteView q = sagas.lockQuoteForAccept(quoteId).orElseThrow();
        SagaRow s = sagas.lockSaga(q.sagaId(), review()).orElseThrow();
        OffsetDateTime expires = OffsetDateTime.parse(q.expiresAt());
        if (!sagas.attachPayment(s.sagaId(), s.sagaVersion(), mxTxnId, expires)) {
            throw new IllegalStateException("saga moved during accept");   // rolls the accept back; mx_quote_once backstop
        }
        sagas.journal(s.sagaId(), "PAYMENT_ACCEPTED", FEE_QUOTED, PAYMENT_PENDING, null, null, "mxtl",
                Json.objectString(Map.of("mx_txn_id", mxTxnId)));
    }

    // ================================================================ payment.state_changed (§5.1, S7)

    /** Called in the transaction that changed the payment, whatever wrote it. */
    public void onPaymentState(String mxTxnId, TxnState target) {
        Optional<SagaRow> original = sagas.lockByPayment(mxTxnId, review());
        if (original.isPresent()) {
            onOriginal(original.get(), target);
            return;
        }
        sagas.lockByRefund(mxTxnId, review()).ifPresent(s -> onRefund(s, target));
    }

    private void onOriginal(SagaRow s, TxnState target) {
        switch (target) {
            case COMPLETED -> {
                if (PAYMENT_PENDING.equals(s.state())) {
                    move(s, PAID, true, null, null, "PAYMENT_COMPLETED", null);
                    newStep(s.sagaId(), "REGISTER");
                } else if (ABANDONED.equals(s.state())) {
                    sagas.journal(s.sagaId(), "FINANCE_CASE", s.state(), s.state(), null, null, "mxtl",
                            "{\"reason\":\"COMPLETED_AFTER_ABANDONED\"}");                  // no CPR call
                }
            }
            case FAILED -> {
                if (PAYMENT_PENDING.equals(s.state())) move(s, ABANDONED, false, null, null, "PAYMENT_FAILED", null);
                else correction(s, target);
            }
            case RECON_EXCEPTION, REVERSAL_PENDING, REVERSED -> correction(s, target);
            default -> { /* SETTLED and in-flight states change nothing */ }
        }
    }

    private void correction(SagaRow s, TxnState target) {
        if (AFTER_PAID_LIVE.contains(s.state())) {
            sagas.holdLiveSteps(s.sagaId(), "PAYMENT_CORRECTION");
            move(s, MANUAL_REVIEW, false, null, null, "PAYMENT_CORRECTION", Map.of("payment_state", target.name()));
        } else if (REGISTERED.equals(s.state())) {
            sagas.journal(s.sagaId(), "CPR_JOINS_CASE", s.state(), s.state(), null, null, "mxtl",
                    Json.objectString(Map.of("payment_state", target.name())));
        }
    }

    private void onRefund(SagaRow s, TxnState target) {
        if (!COMPENSATING.equals(s.state())) return;
        if (target == TxnState.COMPLETED) move(s, REFUNDED, false, null, null, "REFUND_COMPLETED", null);
        else if (target == TxnState.FAILED) move(s, MANUAL_REVIEW, false, null, null, "REFUND_FAILED", null);
    }

    private void move(SagaRow s, String to, boolean markPaid, OffsetDateTime dueAt, String registrationRef,
                      String entry, Map<String, ?> evidence) {
        if (!sagas.setState(s.sagaId(), s.sagaVersion(), to, markPaid, dueAt, registrationRef)) {
            throw new IllegalStateException("saga " + s.sagaId() + " moved concurrently");   // under its row lock: a bug
        }
        sagas.journal(s.sagaId(), entry, s.state(), to, null, null, "mxtl",
                evidence == null ? "{}" : Json.objectString(evidence));
    }

    private void newStep(String sagaId, String kind) {
        String stepId = Ulid.next();
        sagas.insertStep(stepId, sagaId, kind, sagas.nextAttemptNo(sagaId, kind), props.saga().stepEventDeadline());
        if (windows.closed()) {                       // CPR window (D-CH43-2): no step event; released when it ends
            sagas.holdStep(stepId, "CPR_WINDOW");
            sagas.journal(sagaId, "STEP_HELD", null, null, stepId, null, "mxtl", "{\"reason\":\"CPR_WINDOW\"}");
            return;
        }
        publishStep(sagaId, stepId, 1);
    }

    private void publishStep(String sagaId, String stepId, long version) {
        Map<String, Object> ev = new LinkedHashMap<>();
        ev.put("saga_id", sagaId);
        ev.put("step_id", stepId);
        ev.put("step_version", version);
        ledger.outbox(sagaId, "saga.cpr_step", Json.objectString(ev));
    }

    // ================================================================ expired quote before dispatch (§4.3)

    /**
     * One function for the PAYMENT_PENDING timer and a claim refused for expiry: cancels a provably unsent row
     * (RECEIVED, unflagged, no posting hint), else clears the timer and waits. Returns true when it cancelled.
     */
    public boolean expireBeforeDispatch(String mxTxnId) {
        Optional<LedgerRepository.TxnRow> t = ledger.lockTxn(mxTxnId);
        if (t.isEmpty() || t.get().quoteId() == null) return false;
        Optional<SagaRow> s = sagas.lockByPayment(mxTxnId, review());
        if (s.isEmpty() || !PAYMENT_PENDING.equals(s.get().state()) || !s.get().quoteExpired()) return false;
        if (ledger.cancelReceived(mxTxnId)) {
            ledger.journal(mxTxnId, "CANCELLED_BEFORE_DISPATCH", TxnState.RECEIVED, TxnState.FAILED,
                    t.get().claimVersion(), "{\"evidence_type\":\"CANCELLED_BEFORE_DISPATCH\",\"reason\":\"QUOTE_EXPIRED\"}", null);
            ledger.emitPaymentFinal(mxTxnId, TxnState.FAILED);
            onOriginal(s.get(), TxnState.FAILED);                                        // ABANDONED
            return true;
        }
        sagas.clearDue(s.get().sagaId());                                                // attempt open, flagged, or past RECEIVED
        sagas.journal(s.get().sagaId(), "QUOTE_EXPIRED_NOT_CANCELLED", PAYMENT_PENDING, PAYMENT_PENDING, null, null,
                "mxtl", Json.objectString(Map.of("payment_state", t.get().state().name())));
        return false;
    }

    // ================================================================ CPR steps (TBL-CH45-04, TBL-CH45-05)

    public record StepClaim(int status, String problem, Map<String, Object> body) {}

    @Transactional
    public StepClaim claimStep(String stepId, long version) {
        Optional<SagaRepository.StepRow> st = sagas.lockStep(stepId);
        if (st.isEmpty()) return new StepClaim(404, "not-found", null);
        SagaRow s = sagas.lockSaga(st.get().sagaId(), review()).orElseThrow();
        if (!STEP_STATES.contains(s.state())) return new StepClaim(409, "saga-not-runnable", null);
        if (sagas.hasOpenStep(s.sagaId())) return new StepClaim(409, "attempt-open", null);
        if (windows.closed()) return new StepClaim(409, "cpr-window", null);   // claims refused while CPR is closed
        if (!sagas.claimStep(stepId, version, props.saga().stepEventDeadline())) return new StepClaim(409, "stale-step", null);
        LedgerRepository.TxnRow pay = ledger.lockTxn(s.mxTxnId()).orElseThrow();
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("step_id", stepId);
        m.put("step_version", version + 1);
        m.put("kind", st.get().kind());
        m.put("attempt_no", st.get().attemptNo());
        m.put("business_ref", s.sagaId());                       // CPR dedupes on it (Q-062 (5))
        m.put("cpr_quote_ref", s.cprQuoteRef());
        m.put("permit_id", s.permitId());
        m.put("amount", s.amountText());
        m.put("currency", s.currency());
        m.put("ngb_ref", pay.ngbRef());
        return new StepClaim(200, null, m);
    }

    /** cpr_attempt_started, fenced: MI calls CPR only on 200. */
    @Transactional
    public int openAttempt(String stepId, long version) {
        Optional<SagaRepository.StepRow> st = sagas.lockStep(stepId);
        if (st.isEmpty()) return 404;
        SagaRow s = sagas.lockSaga(st.get().sagaId(), review()).orElseThrow();
        if (!STEP_STATES.contains(s.state())) return 409;
        if (!sagas.openAttempt(stepId, version, props.saga().attemptDeadline())) return 409;
        sagas.journal(s.sagaId(), "CPR_ATTEMPT_STARTED", s.state(), s.state(), stepId, "PERMIT_FEE_REGISTRATION", "mi",
                Json.objectString(Map.of("kind", st.get().kind(), "attempt_no", st.get().attemptNo(), "step_version", version)));
        return 200;
    }

    /** An invalid request (pinned XSD) is an MX defect: no attempt, DEFECT, alert (D-CH43-1). */
    @Transactional
    public int defect(String stepId, long version, String reason) {
        Optional<SagaRepository.StepRow> st = sagas.lockStep(stepId);
        if (st.isEmpty()) return 404;
        if (!sagas.closeStep(stepId, version, "DUE", "DEFECT", "XSD_INVALID")) return 409;
        sagas.journal(st.get().sagaId(), "STEP_DEFECT", null, null, stepId, "PERMIT_FEE_REGISTRATION", "mi",
                Json.objectString(Map.of("reason", reason == null ? "" : reason)));
        log.error("CPR step {} is DEFECT: {}", stepId, reason);
        return 200;
    }

    public record Mapped(String businessRef, String permitId, String amount, String currency) {}

    @Transactional
    public int recordOutcome(String stepId, long version, String outcome, String code, String registrationRef, Mapped mapped) {
        Optional<SagaRepository.StepRow> st = sagas.lockStep(stepId);
        if (st.isEmpty()) return 404;
        SagaRepository.StepRow step = st.get();
        SagaRow s = sagas.lockSaga(step.sagaId(), review()).orElseThrow();
        String normalized = normalize(s, outcome, code, mapped);
        Map<String, Object> ev = new LinkedHashMap<>();
        ev.put("outcome", outcome);
        ev.put("classified", normalized);
        ev.put("code", code);
        ev.put("registration_ref", registrationRef);

        if (!sagas.closeStep(stepId, version, "OPEN", "DONE", normalized)) {
            // Fenced out: note, never a second call. A late "registered" for an attempt closed by its deadline
            // (version + 1) moves CPR_UNKNOWN -> REGISTERED (TBL-CH45-04 step 8).
            sagas.journal(s.sagaId(), "CPR_OUTCOME_FENCED", s.state(), s.state(), stepId, "PERMIT_FEE_REGISTRATION", "mi",
                    Json.objectString(ev));
            if ("CPR_REGISTERED".equals(normalized) && CPR_UNKNOWN.equals(s.state())
                    && "DEADLINE_OPEN_ATTEMPT".equals(step.outcome()) && step.stepVersion() == version + 1) {
                move(s, REGISTERED, false, null, registrationRef, "LATE_ANSWER_REGISTERED", ev);
                return 200;
            }
            return 409;
        }
        sagas.journal(s.sagaId(), "CPR_OUTCOME", s.state(), s.state(), stepId, "PERMIT_FEE_REGISTRATION", "mi",
                Json.objectString(ev));
        switch (normalized) {
            case "CPR_REGISTERED" -> move(s, REGISTERED, false, null, registrationRef, "REGISTERED", ev);
            case "CPR_QUOTE_EXPIRED" -> {
                if ("REGISTER".equals(step.kind()) && props.saga().lateRegistration()) {
                    move(s, LATE_REG_REQUESTED, false, null, null, "LATE_REG_REQUESTED", ev);
                    newStep(s.sagaId(), "LATE_REG");
                } else if ("REGISTER".equals(step.kind())) {
                    move(s, MANUAL_REVIEW, false, null, null, "NO_LATE_REG_OPERATION", ev);   // written request (Q-066 (6))
                } else {
                    move(s, CPR_UNKNOWN, false, null, null, "CPR_AMBIGUOUS", ev);
                }
            }
            case "CPR_REFUSED" -> move(s, COMPENSATING, false, null, null, "CPR_DEFINITIVE_REFUSAL", ev);   // S1
            default -> move(s, CPR_UNKNOWN, false, null, null, "CPR_AMBIGUOUS", ev);                   // never a refund
        }
        return 200;
    }

    /** TBL-CH45-05: only mapped fields count; a refusal is definitive only when listed (Q-069). */
    private String normalize(SagaRow s, String outcome, String code, Mapped m) {
        if (outcome == null) return "CPR_AMBIGUOUS";
        return switch (outcome) {
            case "CPR_REGISTERED", "CPR_QUOTE_EXPIRED" -> outcome;
            case "CPR_REFUSED" -> code != null && props.saga().listedRefusalCodes() != null
                    && props.saga().listedRefusalCodes().contains(code) ? "CPR_REFUSED" : "CPR_AMBIGUOUS";
            case "CPR_ALREADY" -> m != null && s.sagaId().equals(m.businessRef()) && s.permitId().equals(m.permitId())
                    && s.currency().equals(m.currency()) && sameAmount(m.amount(), s.amountMinor(), s.currency())
                    ? "CPR_REGISTERED" : "CPR_AMBIGUOUS";                                       // never a refusal
            default -> "CPR_AMBIGUOUS";
        };
    }

    private boolean sameAmount(String amount, long minor, String currency) {
        try {
            return new BigDecimal(amount).movePointRight(sagas.currencyExponent(currency)).longValueExact() == minor;
        } catch (RuntimeException e) {
            return false;
        }
    }

    // ================================================================ timers (D-CH45-1)

    @Transactional
    public int closeExpiredQuotes() {
        int n = 0;
        for (String id : sagas.dueSagas(FEE_QUOTED, 100)) {
            SagaRow s = sagas.lockSaga(id, review()).orElseThrow();
            if (s.quoteExpired()) {
                move(s, CLOSED, false, null, null, "QUOTE_EXPIRED", null);
                n++;
            } else {
                sagas.clearDue(id);
            }
        }
        return n;
    }

    @Transactional
    public int expirePendingPayments() {
        int n = 0;
        for (String id : sagas.dueSagas(PAYMENT_PENDING, 50)) {
            SagaRow s = sagas.lockSaga(id, review()).orElseThrow();
            if (s.mxTxnId() != null && expireBeforeDispatch(s.mxTxnId())) n++;
            else sagas.clearDue(id);
        }
        return n;
    }

    @Transactional
    public int closeOpenAttemptsPastDeadline() {
        int n = 0;
        for (SagaRepository.StepRow st : sagas.stepsPastDeadline("OPEN", 50)) {
            sagas.closeStep(st.stepId(), st.stepVersion(), "OPEN", "DONE", "DEADLINE_OPEN_ATTEMPT");   // fences late answers
            SagaRow s = sagas.lockSaga(st.sagaId(), review()).orElseThrow();
            if (STEP_STATES.contains(s.state())) {
                move(s, CPR_UNKNOWN, false, null, null, "ATTEMPT_PAST_DEADLINE", Map.of("step_id", st.stepId()));
            }
            n++;
        }
        return n;
    }

    @Transactional
    public int redriveDueSteps() {
        int n = 0;
        for (SagaRepository.StepRow st : sagas.stepsPastDeadline("DUE", 50)) {
            sagas.resetStepDeadline(st.stepId(), props.saga().stepEventDeadline());
            publishStep(st.sagaId(), st.stepId(), st.stepVersion());                       // as D-021: current version
            sagas.journal(st.sagaId(), "STEP_REDRIVEN", null, null, st.stepId(), null, "mxtl",
                    Json.objectString(Map.of("step_version", st.stepVersion())));
            n++;
        }
        return n;
    }

    @Transactional
    public int reviewAged() {
        int n = 0;
        for (String id : sagas.sagasForReview(review(), 50)) {
            SagaRow s = sagas.lockSaga(id, review()).orElseThrow();
            sagas.holdLiveSteps(id, "REVIEW");
            move(s, MANUAL_REVIEW, false, null, null, "STEP_CLOCK_REVIEW", null);
            n++;
        }
        return n;
    }

    // ================================================================ four-eyes: refund release (§7) and resolve (§5.3)

    public record OpResult(int status, String problem, String detail, String refundTxnId) {}

    @Transactional
    public OpResult releaseRefund(String sagaId, String operator, String approver) {
        if (operator == null || approver == null || operator.isBlank() || operator.equals(approver)) {
            return new OpResult(422, "four-eyes", "operator and approver must be two people", null);
        }
        Optional<SagaRow> found = sagas.lockSaga(sagaId, review());
        if (found.isEmpty()) return new OpResult(404, "not-found", null, null);
        SagaRow s = found.get();
        if (!COMPENSATING.equals(s.state())) return new OpResult(409, "not-compensating", s.state(), null);
        if (s.refundTxnId() != null && ledger.hasLiveRefund(s.mxTxnId())) {
            return new OpResult(200, null, "refund exists", s.refundTxnId());           // S3: a restart finds it
        }
        // D-CH40-3 guards: lock the original, then check (a REVERSAL_REQUESTED locks it too).
        LedgerRepository.TxnRow orig = ledger.lockTxn(s.mxTxnId()).orElseThrow();
        String creditor = props.saga().refundCreditorAccount();
        String guard = null;
        if (orig.state() != TxnState.COMPLETED && orig.state() != TxnState.SETTLED) guard = "original is " + orig.state();
        else if (orig.flagged() != null) guard = "original is flagged";
        else if (ledger.hasLiveRefund(orig.mxTxnId())) guard = "a refund is already linked";
        else if (ledger.hasMatchedReversal(orig.e2eId())) guard = "NGB reversed the original";   // D-CH40-3
        else if (creditor == null || creditor.isBlank()) guard = "debited account unknown (Q-050)";
        if (guard != null) {
            move(s, MANUAL_REVIEW, false, null, null, "REFUND_GUARD_FAILED", Map.of("guard", guard));
            return new OpResult(409, "refund-guard", guard, null);
        }
        int n = 1 + ledger.countFailedRefunds(orig.mxTxnId());
        String key = sagaId + ":refund:" + n;
        UUID idem = UUID.nameUUIDFromBytes(key.getBytes(StandardCharsets.UTF_8));
        Optional<LedgerRepository.StoredResponse> stored = ledger.findIdempotency(SAGA_CLIENT, idem);
        if (stored.isPresent()) {
            sagas.setRefund(sagaId, stored.get().mxTxnId());
            return new OpResult(200, null, "refund exists", stored.get().mxTxnId());
        }
        String refundId = Ulid.next();
        String opRef = "RF-" + sagaId;
        PaymentRequest r = new PaymentRequest(opRef, orig.amountText(), orig.currency(), creditor, "REFUND");
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("mx_txn_id", refundId);
        body.put("op_payment_ref", opRef);
        body.put("status", "PENDING");
        ledger.insertIdempotency(SAGA_CLIENT, idem, Fingerprint.VERSION, Fingerprint.v1("refund.v1", r), refundId, 202,
                "application/json", Json.object(body));
        ledger.insertRefund(refundId, SAGA_CLIENT, opRef, orig.amountText(), orig.currency(), creditor, orig.mxTxnId());
        Map<String, Object> ev = new LinkedHashMap<>();
        ev.put("refund_of", orig.mxTxnId());
        ev.put("saga_id", sagaId);
        ev.put("key", key);
        ev.put("operator", operator);
        ev.put("approver", approver);
        ledger.journal(refundId, "ACCEPTED", null, TxnState.RECEIVED, 0, Json.objectString(ev), null);
        ledger.outbox(refundId, "payment.received", Json.objectString(Map.of("mx_txn_id", refundId)));
        sagas.setRefund(sagaId, refundId);
        sagas.journal(sagaId, "REFUND_RELEASED", COMPENSATING, COMPENSATING, null, null, operator + "+" + approver,
                Json.objectString(ev));
        return new OpResult(201, null, null, refundId);
    }

    /**
     * mx_saga_resolve (§5.3 step 3): CPR's written answer, four-eyes. REGISTERED; NOT_RECORDED (a new attempt, same
     * business reference); WILL_NOT_REGISTER (COMPENSATING, the definitive refusal S1 needs).
     */
    @Transactional
    public OpResult resolve(String sagaId, String decision, String operator, String approver, String evidence) {
        if (operator == null || approver == null || operator.isBlank() || operator.equals(approver)) {
            return new OpResult(422, "four-eyes", "operator and approver must be two people", null);
        }
        if (evidence == null || evidence.isBlank()) return new OpResult(422, "evidence-required", "written evidence", null);
        Optional<SagaRow> found = sagas.lockSaga(sagaId, review());
        if (found.isEmpty()) return new OpResult(404, "not-found", null, null);
        SagaRow s = found.get();
        if (!Set.of(CPR_UNKNOWN, MANUAL_REVIEW).contains(s.state())) return new OpResult(409, "not-resolvable", s.state(), null);
        if (sagas.hasOpenStep(sagaId)) return new OpResult(409, "attempt-open", null, null);
        Map<String, Object> ev = new LinkedHashMap<>();
        ev.put("decision", decision);
        ev.put("evidence", evidence);
        ev.put("operator", operator);
        ev.put("approver", approver);
        if (!Set.of("REGISTERED", "NOT_RECORDED", "WILL_NOT_REGISTER").contains(decision == null ? "" : decision)) {
            return new OpResult(422, "validation", "decision", null);
        }
        // P-018: steps held (or released) while the saga waited are superseded by the decision; a NOT_RECORDED
        // resolution's new step would otherwise collide with a held one on the one-live-step index (S2).
        for (String retired : sagas.retireUnsentSteps(sagaId, "RESOLVED_" + decision)) {
            sagas.journal(sagaId, "STEP_RETIRED", null, null, retired, null, "mxtl",
                    Json.objectString(Map.of("decision", decision, "operator", operator, "approver", approver)));
        }
        switch (decision) {
            case "REGISTERED" -> move(s, REGISTERED, false, null, null, "RESOLVED_REGISTERED", ev);
            case "NOT_RECORDED" -> {
                boolean late = sagas.lastStepKind(sagaId).map("LATE_REG"::equals).orElse(false);
                move(s, late ? LATE_REG_REQUESTED : PAID, false, null, null, "RESOLVED_NOT_RECORDED", ev);
                newStep(sagaId, late ? "LATE_REG" : "REGISTER");
            }
            case "WILL_NOT_REGISTER" -> move(s, COMPENSATING, false, null, null, "RESOLVED_WILL_NOT_REGISTER", ev);
            default -> { return new OpResult(422, "validation", "decision", null); }
        }
        return new OpResult(200, null, null, null);
    }

    private static byte[] sha256(String s) {
        try {
            return MessageDigest.getInstance("SHA-256").digest(s.getBytes(StandardCharsets.UTF_8));
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    /** For the oracle and tests. */
    @Transactional(readOnly = true, propagation = Propagation.SUPPORTS)
    public String allSagas() {
        return sagas.allSagasJson();
    }

}
