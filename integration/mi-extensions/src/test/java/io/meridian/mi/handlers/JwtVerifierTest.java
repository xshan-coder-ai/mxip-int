package io.meridian.mi.handlers;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.nio.charset.StandardCharsets;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.Signature;
import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.Base64;
import org.junit.jupiter.api.Test;

class JwtVerifierTest {
    private static final long NOW = 1_800_000_000L;
    private static final Clock CLOCK = Clock.fixed(Instant.ofEpochSecond(NOW), ZoneOffset.UTC);
    private static final String CLAIM = "http://wso2.org/claims/applicationUUId";

    private static String b64(String s) {
        return Base64.getUrlEncoder().withoutPadding().encodeToString(s.getBytes(StandardCharsets.UTF_8));
    }

    private static String sign(KeyPair kp, String header, String payload) throws Exception {
        String input = b64(header) + "." + b64(payload);
        Signature s = Signature.getInstance("SHA256withRSA");
        s.initSign(kp.getPrivate());
        s.update(input.getBytes(StandardCharsets.US_ASCII));
        return input + "." + Base64.getUrlEncoder().withoutPadding().encodeToString(s.sign());
    }

    private static KeyPair keys() throws Exception {
        KeyPairGenerator g = KeyPairGenerator.getInstance("RSA");
        g.initialize(2048);
        return g.generateKeyPair();
    }

    private static String payload(long exp) {
        return "{\"iss\":\"wso2.org/products/am\",\"exp\":" + exp + ",\"nested\":{\"" + CLAIM + "\":\"evil\"},\""
                + CLAIM + "\":\"app-123\"}";
    }

    @Test
    void acceptsValidTokenAndReadsTopLevelClaimOnly() throws Exception {
        KeyPair kp = keys();
        JwtVerifier v = new JwtVerifier(kp.getPublic(), "wso2.org/products/am", CLAIM, 30, CLOCK);
        JwtVerifier.Result r = v.verify(sign(kp, "{\"alg\":\"RS256\",\"typ\":\"JWT\"}", payload(NOW + 60)));
        assertTrue(r.valid(), r.reason());
        assertEquals("app-123", r.clientId());
    }

    @Test
    void rejectsWrongKeyExpiredWrongIssuerAndAlgNone() throws Exception {
        KeyPair kp = keys();
        KeyPair other = keys();
        JwtVerifier v = new JwtVerifier(kp.getPublic(), "wso2.org/products/am", CLAIM, 30, CLOCK);
        assertEquals("bad signature", v.verify(sign(other, "{\"alg\":\"RS256\"}", payload(NOW + 60))).reason());
        assertEquals("expired", v.verify(sign(kp, "{\"alg\":\"RS256\"}", payload(NOW - 31))).reason());
        assertEquals("alg not allowed", v.verify(b64("{\"alg\":\"none\"}") + "." + b64(payload(NOW + 60)) + ".").reason());
        String wrongIss = "{\"iss\":\"someone\",\"exp\":" + (NOW + 60) + ",\"" + CLAIM + "\":\"a\"}";
        assertEquals("wrong issuer", v.verify(sign(kp, "{\"alg\":\"RS256\"}", wrongIss)).reason());
        assertFalse(v.verify(null).valid());
        assertFalse(v.verify("a.b").valid());
    }

    /** Gateway style: standard Base64 with padding, exp as a string, claim value forcing '+' and '/'. */
    @Test
    void acceptsApimGatewayStandardBase64Encoding() throws Exception {
        KeyPair kp = keys();
        String header = "{\"alg\":\"RS256\",\"typ\":\"JWT\",\"x5t\":\"??>>\"}";
        String body = "{\"iss\":\"wso2.org/products/am\",\"exp\":\"" + (NOW + 60) + "\",\"" + CLAIM
                + "\":\"app-~~~???\"}";
        String h = Base64.getEncoder().encodeToString(header.getBytes(StandardCharsets.UTF_8));
        String p = Base64.getEncoder().encodeToString(body.getBytes(StandardCharsets.UTF_8));
        Signature s = Signature.getInstance("SHA256withRSA");
        s.initSign(kp.getPrivate());
        s.update((h + "." + p).getBytes(StandardCharsets.US_ASCII));
        String token = h + "." + p + "." + Base64.getEncoder().encodeToString(s.sign());
        assertTrue(token.contains("+") || token.contains("/") || token.contains("="), "vector must exercise the standard alphabet");
        JwtVerifier.Result r = new JwtVerifier(kp.getPublic(), "wso2.org/products/am", CLAIM, 30, CLOCK).verify(token);
        assertTrue(r.valid(), r.reason());
        assertEquals("app-~~~???", r.clientId());
    }

    @Test
    void tamperedPayloadFails() throws Exception {
        KeyPair kp = keys();
        JwtVerifier v = new JwtVerifier(kp.getPublic(), null, CLAIM, 30, CLOCK);
        String[] p = sign(kp, "{\"alg\":\"RS256\"}", payload(NOW + 60)).split("\\.");
        String forged = p[0] + "." + b64(payload(NOW + 60).replace("app-123", "app-999")) + "." + p[2];
        assertEquals("bad signature", v.verify(forged).reason());
    }
}
