package io.meridian.mxtl.domain;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;

/**
 * Request fingerprint fp1 (D-CH37-2): SHA-256 over a versioned, length-prefixed field list.
 * Headers and correlation IDs are excluded on purpose. Changing the field list means a new
 * version (fp2), never an edit to fp1.
 */
public final class Fingerprint {
    public static final short VERSION = 1;
    /** fp2 (D-026): fp1's fields plus quote_id after purpose; used for requests that carry a quote_id. */
    public static final short VERSION_QUOTE = 2;

    private Fingerprint() {}

    /** The version a request is fingerprinted with: fp2 only when it names a quote, so fp1 rows stay comparable. */
    public static short versionFor(PaymentRequest r) {
        return r.quoteId() == null ? VERSION : VERSION_QUOTE;
    }

    public static byte[] of(String api, PaymentRequest r) {
        return versionFor(r) == VERSION ? v1(api, r) : v2(api, r);
    }

    public static byte[] v2(String api, PaymentRequest r) {
        return digest(new String[] {"fp2", api, r.opPaymentRef(), r.amount(), r.currency(),
                r.creditorNgbAccount(), r.purpose(), r.quoteId()});
    }

    public static byte[] v1(String api, PaymentRequest r) {
        return digest(new String[] {"fp1", api, r.opPaymentRef(), r.amount(), r.currency(),
                r.creditorNgbAccount(), r.purpose()});
    }

    private static byte[] digest(String[] fields) {
        StringBuilder sb = new StringBuilder();
        for (String v : fields) {
            if (v == null) {
                sb.append('-');
            } else {
                // length in UTF-16 code units would differ from SQL length(); use code points
                sb.append(v.codePointCount(0, v.length())).append(':').append(v);
            }
        }
        try {
            return MessageDigest.getInstance("SHA-256").digest(sb.toString().getBytes(StandardCharsets.UTF_8));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException("SHA-256 unavailable", e);
        }
    }
}
