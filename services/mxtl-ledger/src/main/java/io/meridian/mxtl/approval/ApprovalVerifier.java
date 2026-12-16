package io.meridian.mxtl.approval;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.KeyFactory;
import java.security.PublicKey;
import java.security.Signature;
import java.security.interfaces.RSAPublicKey;
import java.security.spec.X509EncodedKeySpec;
import java.time.Clock;
import java.time.Duration;
import java.util.Base64;
import java.util.List;
import java.util.Map;
import java.util.Set;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Component;

/**
 * Verifies an approver's signed token (CH-47 TM47-03/TM47-04, G-02) and records its single use. The token is an RS256
 * JWT with {@code iss}, {@code aud}, {@code sub}, {@code iat}, {@code exp}, {@code jti}, {@code roles} (array),
 * {@code act} (the action approved) and {@code tgt} (the id it is approved for). A token approves one action on one
 * target once: the jti is written to {@code mx_approval_use} before the action runs, so a replay, or the same token
 * offered for a second approver, is refused. The approver is the token's {@code sub}, never a body field.
 */
@Component
public class ApprovalVerifier {

    private static final Logger log = LoggerFactory.getLogger(ApprovalVerifier.class);

    public static final String HEADER = "X-MX-Approval";
    public static final String OPERATOR_HEADER = "X-MX-Operator";
    public static final String OPERATOR = "ops-operator";
    /** P-015 (M25): role of a read token ({@code use=read}) for the operations GETs. */
    public static final String VIEWER = "ops-viewer";
    public static final String HEADER_2 = "X-MX-Approval-2";
    public static final String OPS = "ops-approver";
    public static final String FINANCE = "finance-approver";

    /** Who may approve which action: the action names are closed (they are also the oracle's vocabulary). */
    public static final Map<String, String> ROLE_FOR = Map.ofEntries(
            Map.entry("break.approve", OPS), Map.entry("break.reject", OPS), Map.entry("break.write-off", FINANCE),
            Map.entry("reversal.request", OPS), Map.entry("reversal.refusal", OPS),
            Map.entry("reversal.confirmation", OPS), Map.entry("refund.release", FINANCE),
            Map.entry("saga.resolve", OPS), Map.entry("file.revalidate", OPS),
            Map.entry("dr.register", OPS), Map.entry("dr.present", OPS), Map.entry("dr.absent", OPS),
            Map.entry("dr.declare", OPS), Map.entry("dr.epoch", OPS), Map.entry("dr.full-mode", OPS),
            Map.entry("dr.recreate", OPS), Map.entry("dr.resume", OPS), Map.entry("webhook.redeliver", OPS),
            Map.entry("cpr.window", OPS));

    /** Operations actions an operator performs (M9): each needs the operator's own signed token (use=operator). */
    public static final Set<String> OPERATOR_ACTIONS = Set.of(
            "break.acknowledge", "break.bank-query", "break.bank-answer", "break.propose", "break.write-off-propose",
            "reversal.request", "reversal.refusal", "reversal.confirmation", "refund.release", "saga.resolve",
            "file.revalidate", "dr.register", "dr.present", "dr.absent", "dr.declare", "dr.epoch", "dr.full-mode",
            "dr.recreate", "dr.resume", "webhook.redeliver", "cpr.window");

    public record Approval(String subject, String jti, List<String> roles) {}

    private final ApprovalProperties props;
    private final JdbcClient jdbc;
    private final Clock clock;
    private volatile PublicKey key;

    @Autowired
    public ApprovalVerifier(ApprovalProperties props, JdbcClient jdbc) {
        this(props, jdbc, Clock.systemUTC());
    }

    ApprovalVerifier(ApprovalProperties props, JdbcClient jdbc, Clock clock) {
        this.props = props;
        this.jdbc = jdbc;
        this.clock = clock;
    }

    /**
     * Verifies {@code token} for {@code action} on {@code target}, refuses an approver equal to {@code operator}, and
     * records the use. Throws {@link ApprovalException}; returns the authenticated approver.
     */
    public Approval verify(String token, String action, String target, String operator) {
        String role = ROLE_FOR.get(action);
        if (role == null) throw new IllegalArgumentException("unknown approval action " + action);
        if (token == null || token.isBlank()) throw new ApprovalException(401, "approval-required", "approver token missing");
        return check(token, "approval", role, action, target, operator);
    }

    /**
     * Verifies the operator's own token (CH-47 TM47-03, M9): {@code use=operator}, role {@code ops-operator}, bound to
     * {@code action} on {@code target}, single use. Returns the authenticated operator; body names are never used.
     */
    public Approval verifyOperator(String token, String action, String target) {
        if (!OPERATOR_ACTIONS.contains(action)) throw new IllegalArgumentException("unknown operator action " + action);
        if (token == null || token.isBlank()) throw new ApprovalException(401, "operator-required", "operator token missing");
        return check(token, "operator", OPERATOR, action, target, null);
    }

    /**
     * Verifies a read token for the operations GETs (P-015, M25): {@code use=read}, role {@code ops-viewer}, issuer,
     * audience, signature and lifetime (at most max-lifetime, 15 min) as for every token; not bound to an action or a
     * target and reusable until it expires, so nothing is recorded. Throws {@link ApprovalException}.
     */
    public Approval verifyRead(String token) {
        if (token == null || token.isBlank()) throw new ApprovalException(401, "read-token-required", "read token missing");
        Map<String, Object> c = claims(token.trim());
        String sub = lifetimeChecked(c);
        if (!"read".equals(c.get("use"))) throw invalid("token is not a read token");
        List<String> roles = c.get("roles") instanceof List<?> l ? l.stream().map(String::valueOf).toList() : List.of();
        if (!roles.contains(VIEWER)) throw new ApprovalException(403, "approval-role", "token lacks role " + VIEWER);
        return new Approval(sub, str(c, "jti"), roles);
    }

    /** Issuer, audience, sub/jti and lifetime checks shared by every token kind; returns the subject. */
    private String lifetimeChecked(Map<String, Object> c) {
        long now = clock.instant().getEpochSecond();
        long skew = seconds(props.clockSkew(), 60);
        long maxLife = seconds(props.maxLifetime(), 900);
        String sub = str(c, "sub");
        String jti = str(c, "jti");
        Long iat = num(c, "iat");
        Long exp = num(c, "exp");
        if (!props.issuer().equals(c.get("iss"))) throw invalid("issuer");
        if (!audienceMatches(c.get("aud"))) throw invalid("audience");
        if (sub == null || sub.isBlank() || jti == null || jti.isBlank() || jti.length() > 128) throw invalid("sub/jti");
        if (iat == null || exp == null || exp <= iat || exp - iat > maxLife) throw invalid("lifetime");
        if (iat > now + skew) throw invalid("issued in the future");
        if (exp + skew < now) throw invalid("expired");
        return sub;
    }

    private Approval check(String token, String use, String role, String action, String target, String operator) {
        Map<String, Object> c = claims(token.trim());
        long now = clock.instant().getEpochSecond();
        long skew = seconds(props.clockSkew(), 60);
        long maxLife = seconds(props.maxLifetime(), 900);
        String sub = str(c, "sub");
        String jti = str(c, "jti");
        Long iat = num(c, "iat");
        Long exp = num(c, "exp");
        if (!props.issuer().equals(c.get("iss"))) throw invalid("issuer");
        if (!audienceMatches(c.get("aud"))) throw invalid("audience");
        if (sub == null || sub.isBlank() || jti == null || jti.isBlank() || jti.length() > 128) throw invalid("sub/jti");
        if (iat == null || exp == null || exp <= iat || exp - iat > maxLife) throw invalid("lifetime");
        if (iat > now + skew) throw invalid("issued in the future");
        if (exp + skew < now) throw invalid("expired");
        if (!use.equals(c.get("use"))) throw invalid("token is not an " + use + " token");
        if (!action.equals(c.get("act"))) throw invalid("token approves another action");
        if (!target.equals(c.get("tgt"))) throw invalid("token approves another target");
        List<String> roles = c.get("roles") instanceof List<?> l ? l.stream().map(String::valueOf).toList() : List.of();
        if (!roles.contains(role)) throw new ApprovalException(403, "approval-role", "token lacks role " + role);
        if (operator != null && sub.equals(operator)) {
            throw new ApprovalException(422, "four-eyes", "approver must differ from the operator");
        }
        int fresh = jdbc.sql("""
                INSERT INTO mx_approval_use (jti, issuer, subject, roles, action, target, kind)
                VALUES (:j, :i, :s, :r, :a, :t, :k) ON CONFLICT (jti) DO NOTHING""")
                .param("j", jti).param("i", props.issuer()).param("s", sub).param("r", String.join(",", roles))
                .param("a", action).param("t", target)
                .param("k", "operator".equals(use) ? "operator" : "approver").update();
        if (fresh != 1) throw invalid("token already used");
        return new Approval(sub, jti, roles);
    }

    /** Two approvers (write-off, T40-20): both verified, distinct subjects, neither the operator. */
    public List<Approval> verifyTwo(String token1, String token2, String action, String target, String operator) {
        if (token1 != null && token1.equals(token2)) throw invalid("the same token for both approvers");
        Approval a1 = verify(token1, action, target, operator);
        Approval a2 = verify(token2, action, target, operator);
        if (a1.subject().equals(a2.subject())) {
            throw new ApprovalException(422, "four-eyes", "the two approvers must be different people");
        }
        return List.of(a1, a2);
    }

    private Map<String, Object> claims(String token) {
        String[] parts = token.split("\\.", -1);
        if (parts.length != 3) throw invalid("not a compact JWS");
        Map<String, Object> header;
        Map<String, Object> claims;
        byte[] sig;
        try {
            Base64.Decoder d = Base64.getUrlDecoder();
            header = ClaimsParser.parse(new String(d.decode(parts[0]), StandardCharsets.UTF_8));
            claims = ClaimsParser.parse(new String(d.decode(parts[1]), StandardCharsets.UTF_8));
            sig = d.decode(parts[2]);
        } catch (IllegalArgumentException e) {
            throw invalid("malformed token");
        }
        if (!"RS256".equals(header.get("alg")) || header.containsKey("crit")) throw invalid("alg");
        try {
            Signature v = Signature.getInstance("SHA256withRSA");
            v.initVerify(publicKey());
            v.update((parts[0] + "." + parts[1]).getBytes(StandardCharsets.US_ASCII));
            if (!v.verify(sig)) throw invalid("signature");
        } catch (ApprovalException e) {
            throw e;
        } catch (java.security.GeneralSecurityException e) {
            throw invalid("signature");
        }
        return claims;
    }

    private PublicKey publicKey() {
        PublicKey k = key;
        if (k != null) return k;
        String file = props.publicKeyFile();
        if (file == null || file.isBlank()) {
            throw new ApprovalException(503, "approvals-unavailable", "no approval issuer key configured");
        }
        try {
            String pem = Files.readString(Path.of(file));
            String b64 = pem.replaceAll("-----(BEGIN|END) PUBLIC KEY-----", "").replaceAll("\\s", "");
            k = KeyFactory.getInstance("RSA").generatePublic(new X509EncodedKeySpec(Base64.getDecoder().decode(b64)));
            if (((RSAPublicKey) k).getModulus().bitLength() < 2048) throw new IllegalStateException("RSA key below 2048 bits");
        } catch (Exception e) {
            log.error("approval issuer key unusable: {}", e.toString());
            throw new ApprovalException(503, "approvals-unavailable", "approval issuer key unusable");
        }
        key = k;
        return k;
    }

    private boolean audienceMatches(Object aud) {
        if (aud instanceof String a) return a.equals(props.audience());
        return aud instanceof List<?> l && l.contains(props.audience());
    }

    private static ApprovalException invalid(String why) {
        return new ApprovalException(401, "approval-invalid", why);
    }

    private static String str(Map<String, Object> c, String k) {
        return c.get(k) instanceof String s ? s : null;
    }

    private static Long num(Map<String, Object> c, String k) {
        return c.get(k) instanceof Long l ? l : null;
    }

    private static long seconds(Duration d, long dflt) {
        return d == null ? dflt : d.toSeconds();
    }

    static Set<String> actions() {
        return ROLE_FOR.keySet();
    }
}
