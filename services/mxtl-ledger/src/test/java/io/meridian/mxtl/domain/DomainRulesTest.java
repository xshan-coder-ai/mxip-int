package io.meridian.mxtl.domain;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.util.HashSet;
import java.util.HexFormat;
import java.util.Map;
import java.util.Set;
import org.junit.jupiter.api.Test;

class DomainRulesTest {

    private static final Map<String, Integer> DECIMALS = Map.of("IQD", 0, "USD", 2);
    private static final PaymentRequest REQ =
            new PaymentRequest("OP-1001", "250000", "IQD", "NGB0012345678", "TRANSFER");

    // --- state machine (CASE_STUDY §6, I2) ---

    @Test
    void timeoutNeverBecomesFailureDirectly() {
        assertTrue(TxnState.SUBMITTING.canTransitionTo(TxnState.UNKNOWN));
        assertTrue(TxnState.RECEIVED.canTransitionTo(TxnState.FAILED), "CANCELLED_BEFORE_DISPATCH (CH-45 §4.3)");
        assertFalse(TxnState.RECEIVED.canTransitionTo(TxnState.COMPLETED));
        assertTrue(TxnState.UNKNOWN.canTransitionTo(TxnState.COMPLETED));
        assertFalse(TxnState.UNKNOWN.canTransitionTo(TxnState.RECEIVED), "UNKNOWN must never be re-dispatched");
    }

    @Test
    void finalStatesHaveNoExit() {
        for (TxnState s : TxnState.values()) {
            if (s == TxnState.REJECTED || s == TxnState.REVERSED) {
                for (TxnState t : TxnState.values()) assertFalse(s.canTransitionTo(t), s + "->" + t);
            }
        }
        // FAILED leaves only by a settlement break (CH-40 BREAK_FOUND_AFTER_FAILED), never to a success state.
        for (TxnState t : TxnState.values()) {
            assertEquals(t == TxnState.RECON_EXCEPTION, TxnState.FAILED.canTransitionTo(t), "FAILED->" + t);
        }
    }

    @Test
    void partnersNeverSeeInternalStates() {
        assertEquals("PENDING", TxnState.UNKNOWN.partnerStatus());
        assertEquals("PENDING", TxnState.SUBMITTING.partnerStatus());
        assertEquals("COMPLETED", TxnState.SETTLED.partnerStatus());
        assertEquals("REVERSING", TxnState.REVERSAL_PENDING.partnerStatus());           // CH-06 §7C
        assertEquals("REVERSED", TxnState.REVERSED.partnerStatus());
    }

    @Test
    void reversalOnlyFromAPostedRowAndRefusalGoesBack() {                              // CH-36 TBL-CH36-04
        for (TxnState s : TxnState.values()) {
            boolean expected = s == TxnState.COMPLETED || s == TxnState.SETTLED || s == TxnState.RECON_EXCEPTION;
            assertEquals(expected, s.canTransitionTo(TxnState.REVERSAL_PENDING), s + "->REVERSAL_PENDING");
        }
        assertTrue(TxnState.REVERSAL_PENDING.canTransitionTo(TxnState.REVERSED));
        assertTrue(TxnState.REVERSAL_PENDING.canTransitionTo(TxnState.SETTLED), "REVERSAL_REFUSED");
        assertFalse(TxnState.REVERSAL_PENDING.canTransitionTo(TxnState.FAILED));
    }

    // --- dispatch outcome mapping (I1) ---

    @Test
    void unclassifiableOutcomeIsAmbiguous() {
        assertEquals(DispatchOutcome.AMBIGUOUS, DispatchOutcome.parse("TIMEOUT"));
        assertEquals(DispatchOutcome.AMBIGUOUS, DispatchOutcome.parse(null));
        assertEquals(TxnState.UNKNOWN, DispatchOutcome.AMBIGUOUS.targetState());
        assertEquals(TxnState.RECEIVED, DispatchOutcome.NOT_SENT.targetState());
    }

    // --- fingerprint fp1 (D-CH37-2) ---

    @Test
    void fingerprintIsStableAndFieldSensitive() {
        byte[] a = Fingerprint.v1("payments.v1", REQ);
        assertEquals(32, a.length);
        assertArrayEquals(a, Fingerprint.v1("payments.v1", REQ));
        PaymentRequest other = new PaymentRequest("OP-1001", "250001", "IQD", "NGB0012345678", "TRANSFER");
        assertNotEquals(HexFormat.of().formatHex(a), HexFormat.of().formatHex(Fingerprint.v1("payments.v1", other)));
    }

    @Test
    void fingerprintLengthPrefixPreventsBoundaryCollisions() {
        PaymentRequest x = new PaymentRequest("AB", "1", "IQD", "C", "TRANSFER");
        PaymentRequest y = new PaymentRequest("A", "B1", "IQD", "C", "TRANSFER");
        assertNotEquals(HexFormat.of().formatHex(Fingerprint.v1("p", x)), HexFormat.of().formatHex(Fingerprint.v1("p", y)));
    }

    @Test
    void trailingZerosAreSignificant() {
        PaymentRequest x = new PaymentRequest("R", "10.5", "USD", "C", "TRANSFER");
        PaymentRequest y = new PaymentRequest("R", "10.50", "USD", "C", "TRANSFER");
        assertNotEquals(HexFormat.of().formatHex(Fingerprint.v1("p", x)), HexFormat.of().formatHex(Fingerprint.v1("p", y)));
    }

    @Test
    void replayOnlyOnSameFingerprintAndVersion() {
        byte[] fp = Fingerprint.v1("payments.v1", REQ);
        assertEquals(AcceptOutcome.Decision.REPLAY, AcceptOutcome.onExisting(fp, (short) 1, fp.clone()));
        assertEquals(AcceptOutcome.Decision.MISMATCH, AcceptOutcome.onExisting(fp, (short) 2, fp.clone()));
        assertEquals(AcceptOutcome.Decision.MISMATCH, AcceptOutcome.onExisting(fp, (short) 1, new byte[32]));
    }

    // --- money rules (D-CH35-1) ---

    @Test
    void moneyRules() {
        assertTrue(MoneyRules.check("250000", "IQD", DECIMALS).isEmpty());
        assertEquals("too-many-decimals", MoneyRules.check("250000.5", "IQD", DECIMALS).orElseThrow().problemType());
        assertTrue(MoneyRules.check("10.25", "USD", DECIMALS).isEmpty());
        assertEquals("invalid-amount", MoneyRules.check("1e5", "USD", DECIMALS).orElseThrow().problemType());
        assertEquals("invalid-amount", MoneyRules.check("-5", "USD", DECIMALS).orElseThrow().problemType());
        assertEquals("invalid-amount", MoneyRules.check("0", "USD", DECIMALS).orElseThrow().problemType());
        assertEquals("invalid-amount", MoneyRules.check("007", "USD", DECIMALS).orElseThrow().problemType());
        assertEquals("unsupported-currency", MoneyRules.check("5", "EUR", DECIMALS).orElseThrow().problemType());
    }

    // --- identifiers and stored bodies ---

    @Test
    void ulidsAreValidAndUnique() {
        Set<String> seen = new HashSet<>();
        for (int i = 0; i < 10_000; i++) {
            String id = Ulid.next();
            assertTrue(Ulid.isValid(id), id);
            assertTrue(seen.add(id));
        }
        assertEquals("01ARYZ6S41", Ulid.of(1469918176385L, new SecureRandom()).substring(0, 10));
    }

    @Test
    void storedBodiesAreDeterministicAndEscaped() {
        byte[] a = Json.problem(422, "too-many-decimals", "t", "say \"hi\"\n", "X");
        byte[] b = Json.problem(422, "too-many-decimals", "t", "say \"hi\"\n", "X");
        assertArrayEquals(a, b);
        String s = new String(a, StandardCharsets.UTF_8);
        assertTrue(s.contains("\\\"hi\\\"\\n"), s);
        assertFalse(new String(Json.problem(400, "x", "t", "d", null), StandardCharsets.UTF_8).contains("mx_txn_id"));
    }
}
