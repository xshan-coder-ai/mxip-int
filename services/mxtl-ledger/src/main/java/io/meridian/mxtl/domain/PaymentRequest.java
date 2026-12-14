package io.meridian.mxtl.domain;

/**
 * Validated significant fields of POST /payments (CS-PAY). Amount stays a string end to end
 * (never binary floating point, D-CH24-1).
 */
public record PaymentRequest(
        String opPaymentRef,
        String amount,
        String currency,
        String creditorNgbAccount,
        String purpose) {
}
