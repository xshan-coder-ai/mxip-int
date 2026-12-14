package io.meridian.mi.handlers;

import java.nio.charset.StandardCharsets;
import java.security.PublicKey;
import java.security.Signature;
import java.time.Clock;
import java.util.Base64;
import java.util.Optional;

/**
 * Verifies the APIM backend JWT (RS256) that the gateway attaches to each request. JDK only, so it
 * is unit-testable outside MI. Rejects anything that is not RS256 ("none", HS256 key confusion).
 */
public final class JwtVerifier {

    public record Result(boolean valid, String reason, String clientId) {
        static Result fail(String reason) { return new Result(false, reason, null); }
    }

    private final PublicKey key;
    private final String expectedIssuer;
    private final String clientIdClaim;
    private final long leewaySeconds;
    private final Clock clock;

    public JwtVerifier(PublicKey key, String expectedIssuer, String clientIdClaim, long leewaySeconds, Clock clock) {
        this.key = key;
        this.expectedIssuer = expectedIssuer;
        this.clientIdClaim = clientIdClaim;
        this.leewaySeconds = leewaySeconds;
        this.clock = clock;
    }

    public Result verify(String jwt) {
        if (jwt == null || jwt.isBlank()) return Result.fail("missing token");
        String[] parts = jwt.split("\\.", -1);
        if (parts.length != 3) return Result.fail("malformed token");
        String header;
        String payload;
        byte[] sig;
        try {
            header = new String(decode(parts[0]), StandardCharsets.UTF_8);
            payload = new String(decode(parts[1]), StandardCharsets.UTF_8);
            sig = decode(parts[2]);
        } catch (IllegalArgumentException e) {
            return Result.fail("bad encoding");
        }
        if (!"RS256".equals(stringClaim(header, "alg").orElse(null))) return Result.fail("alg not allowed");
        try {
            Signature v = Signature.getInstance("SHA256withRSA");
            v.initVerify(key);
            v.update((parts[0] + "." + parts[1]).getBytes(StandardCharsets.US_ASCII));
            if (!v.verify(sig)) return Result.fail("bad signature");
        } catch (Exception e) {
            return Result.fail("signature check failed");
        }
        long now = clock.instant().getEpochSecond();
        Optional<Long> exp = numberClaim(payload, "exp");
        if (exp.isEmpty() || exp.get() + leewaySeconds < now) return Result.fail("expired");
        Optional<Long> nbf = numberClaim(payload, "nbf");
        if (nbf.isPresent() && nbf.get() - leewaySeconds > now) return Result.fail("not yet valid");
        if (expectedIssuer != null && !expectedIssuer.equals(stringClaim(payload, "iss").orElse(null))) {
            return Result.fail("wrong issuer");
        }
        Optional<String> clientId = stringClaim(payload, clientIdClaim);
        if (clientId.isEmpty() || clientId.get().isBlank()) return Result.fail("no client id claim");
        return new Result(true, null, clientId.get());
    }

    /**
     * APIM's gateway JWT generator encodes with standard Base64 (AbstractAPIMgtGatewayJWTGenerator#encode),
     * optionally padded; RFC 7515 uses base64url. Accept both alphabets, padded or not.
     */
    static byte[] decode(String segment) {
        String s = segment.replace('+', '-').replace('/', '_');
        int end = s.length();
        while (end > 0 && s.charAt(end - 1) == '=') end--;
        return Base64.getUrlDecoder().decode(s.substring(0, end));
    }

    // --- minimal flat-JSON claim readers (top-level string and number members only) ---

    static Optional<String> stringClaim(String json, String name) {
        int i = findValue(json, name);
        if (i < 0 || json.charAt(i) != '"') return Optional.empty();
        StringBuilder sb = new StringBuilder();
        for (int j = i + 1; j < json.length(); j++) {
            char c = json.charAt(j);
            if (c == '"') return Optional.of(sb.toString());
            if (c == '\\' && j + 1 < json.length()) {
                char n = json.charAt(++j);
                switch (n) {
                    case 'n' -> sb.append('\n');
                    case 't' -> sb.append('\t');
                    case 'r' -> sb.append('\r');
                    case 'b' -> sb.append('\b');
                    case 'f' -> sb.append('\f');
                    case 'u' -> {
                        if (j + 4 >= json.length()) return Optional.empty();
                        sb.append((char) Integer.parseInt(json.substring(j + 1, j + 5), 16));
                        j += 4;
                    }
                    default -> sb.append(n);
                }
            } else {
                sb.append(c);
            }
        }
        return Optional.empty();
    }

    static Optional<Long> numberClaim(String json, String name) {
        int i = findValue(json, name);
        if (i < 0) return Optional.empty();
        if (json.charAt(i) == '"') i++;               // tolerate numbers serialised as strings
        int j = i;
        while (j < json.length() && (Character.isDigit(json.charAt(j)) || json.charAt(j) == '-')) j++;
        try {
            return j == i ? Optional.empty() : Optional.of(Long.parseLong(json.substring(i, j)));
        } catch (NumberFormatException e) {
            return Optional.empty();
        }
    }

    /** Index of the first value character of top-level member {@code name}, or -1. */
    private static int findValue(String json, String name) {
        int depth = 0;
        boolean inString = false;
        StringBuilder current = null;
        for (int i = 0; i < json.length(); i++) {
            char c = json.charAt(i);
            if (inString) {
                if (c == '\\') { if (current != null && i + 1 < json.length()) current.append(json.charAt(i + 1)); i++; continue; }
                if (c == '"') {
                    inString = false;
                    if (depth == 1 && current != null) {
                        int k = i + 1;
                        while (k < json.length() && Character.isWhitespace(json.charAt(k))) k++;
                        if (k < json.length() && json.charAt(k) == ':') {
                            if (current.toString().equals(name)) {
                                k++;
                                while (k < json.length() && Character.isWhitespace(json.charAt(k))) k++;
                                return k;
                            }
                        }
                    }
                    current = null;
                } else if (current != null) {
                    current.append(c);
                }
                continue;
            }
            if (c == '"') { inString = true; current = new StringBuilder(); }
            else if (c == '{' || c == '[') depth++;
            else if (c == '}' || c == ']') depth--;
        }
        return -1;
    }
}
