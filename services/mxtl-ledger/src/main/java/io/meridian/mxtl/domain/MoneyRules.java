package io.meridian.mxtl.domain;

import java.math.BigDecimal;
import java.util.Map;
import java.util.Optional;
import java.util.regex.Pattern;

/**
 * Accept-time money checks (D-CH35-1). The decimal limit per currency comes from the currency
 * reference table; this class holds the pure rule so it can be unit tested without a database.
 */
public final class MoneyRules {
    /** CS-PAY amount pattern: positive decimal, no exponent, no sign, no leading zeros. */
    private static final Pattern AMOUNT = Pattern.compile("^(0|[1-9][0-9]{0,17})(\\.[0-9]{1,6})?$");

    private MoneyRules() {}

    public record Violation(String problemType, String detail) {}

    public static Optional<Violation> check(String amount, String currency, Map<String, Integer> maxDecimals) {
        if (amount == null || !AMOUNT.matcher(amount).matches()) {
            return Optional.of(new Violation("invalid-amount", "amount must match the CS-PAY pattern"));
        }
        Integer max = maxDecimals.get(currency);
        if (max == null) {
            return Optional.of(new Violation("unsupported-currency", "currency " + currency + " is not accepted"));
        }
        BigDecimal value = new BigDecimal(amount);
        if (value.signum() <= 0) {
            return Optional.of(new Violation("invalid-amount", "amount must be greater than zero"));
        }
        int scale = amount.contains(".") ? amount.length() - amount.indexOf('.') - 1 : 0;
        if (scale > max) {
            return Optional.of(new Violation("too-many-decimals",
                    currency + " accepts at most " + max + " decimal places"));
        }
        return Optional.empty();
    }
}
