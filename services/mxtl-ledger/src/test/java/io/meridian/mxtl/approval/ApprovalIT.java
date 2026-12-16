package io.meridian.mxtl.approval;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

import io.meridian.mxtl.recon.SettlementController;
import io.meridian.mxtl.recon.SettlementIngest;
import io.meridian.mxtl.web.OpsAccess;
import jakarta.servlet.FilterChain;
import java.util.concurrent.atomic.AtomicBoolean;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.MessageDigest;
import java.security.PrivateKey;
import java.security.Signature;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.Base64;
import java.util.HexFormat;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.testcontainers.service.connection.ServiceConnection;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.postgresql.PostgreSQLContainer;
import org.testcontainers.rabbitmq.RabbitMQContainer;

/**
 * CH-47 TM47-03/TM47-04 (G-02): the approver presents a separate RS256 token, verified by MXTL, single use, bound to
 * one action and one target, distinct from the operator. Keys are generated per run (test only).
 */
@Testcontainers
@SpringBootTest(properties = {
        "spring.flyway.enabled=true",
        "mxtl.outbox.poll-interval=1h",
        "mxtl.saga.timer-interval=1h",
        "mxtl.recon.interval=1h"})
class ApprovalIT {

    @Container @ServiceConnection
    static PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:18-alpine");

    @Container @ServiceConnection
    static RabbitMQContainer rabbit = new RabbitMQContainer("rabbitmq:4-management-alpine");

    static final KeyPair ISSUER = keyPair();
    static final KeyPair FOREIGN = keyPair();
    static final Path PUB;

    static {
        try {
            PUB = Files.createTempFile("approvals", ".pem");
            Files.writeString(PUB, "-----BEGIN PUBLIC KEY-----\n"
                    + Base64.getMimeEncoder(64, "\n".getBytes()).encodeToString(ISSUER.getPublic().getEncoded())
                    + "\n-----END PUBLIC KEY-----\n");
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    @DynamicPropertySource
    static void approvals(DynamicPropertyRegistry r) {
        r.add("mxtl.approvals.public-key-file", PUB::toString);
    }

    @Autowired ApprovalVerifier verifier;
    @Autowired ApprovalProperties props;
    @Autowired SettlementController settlement;
    @Autowired SettlementIngest ingest;
    @Autowired JdbcClient jdbc;
    @Autowired OpsAccess opsAccess;

    private static KeyPair keyPair() {
        try {
            KeyPairGenerator g = KeyPairGenerator.getInstance("RSA");
            g.initialize(2048);
            return g.generateKeyPair();
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    static String token(PrivateKey key, String sub, String role, String act, String tgt, long iatOffset, long life,
                        String jti) throws Exception {
        return token(key, sub, role, act, tgt, iatOffset, life, jti, "approval");
    }

    static String token(PrivateKey key, String sub, String role, String act, String tgt, long iatOffset, long life,
                        String jti, String use) throws Exception {
        long now = Instant.now().getEpochSecond() + iatOffset;
        Base64.Encoder b = Base64.getUrlEncoder().withoutPadding();
        String h = b.encodeToString("{\"alg\":\"RS256\",\"typ\":\"JWT\"}".getBytes(StandardCharsets.UTF_8));
        String p = b.encodeToString(("{\"iss\":\"mx-ops-idp\",\"aud\":\"mxtl-approvals\",\"sub\":\"" + sub
                + "\",\"roles\":[\"" + role + "\"],\"act\":\"" + act + "\",\"tgt\":\"" + tgt + "\",\"jti\":\"" + jti
                + "\",\"use\":\"" + use + "\",\"iat\":" + now + ",\"exp\":" + (now + life) + "}").getBytes(StandardCharsets.UTF_8));
        Signature s = Signature.getInstance("SHA256withRSA");
        s.initSign(key);
        s.update((h + "." + p).getBytes(StandardCharsets.US_ASCII));
        return h + "." + p + "." + b.encodeToString(s.sign());
    }

    static String ok(String sub, String role, String act, String tgt) throws Exception {
        return token(ISSUER.getPrivate(), sub, role, act, tgt, 0, 300, UUID.randomUUID().toString());
    }

    static String op(String sub, String act, String tgt) throws Exception {
        return token(ISSUER.getPrivate(), sub, "ops-operator", act, tgt, 0, 300, UUID.randomUUID().toString(), "operator");
    }

    private int status(Runnable r) {
        return assertThrows(ApprovalException.class, r::run).status();
    }

    @Test
    void webhookRedeliveryAndCprCalendarAreFourEyes() throws Exception {      // M13
        assertEquals("ops.a", verifier.verifyOperator(op("ops.a", "webhook.redeliver", "T13"), "webhook.redeliver", "T13").subject());
        assertEquals("ops.b", verifier.verify(ok("ops.b", "ops-approver", "webhook.redeliver", "T13"),
                "webhook.redeliver", "T13", "ops.a").subject());
        String self = ok("ops.a", "ops-approver", "cpr.window", "calendar");
        assertEquals(422, status(() -> verifier.verify(self, "cpr.window", "calendar", "ops.a")));
        assertEquals("ops.b", verifier.verify(ok("ops.b", "ops-approver", "cpr.window", "calendar"),
                "cpr.window", "calendar", "ops.a").subject());
        String bound = ok("ops.b", "ops-approver", "webhook.redeliver", "T13");
        assertEquals(401, status(() -> verifier.verify(bound, "webhook.redeliver", "T14", "ops.a")));
    }

    @Test
    void verifiedSingleUseBoundToActionAndTarget() throws Exception {
        String t = ok("ops.b", "ops-approver", "break.approve", "41");
        assertEquals("ops.b", verifier.verify(t, "break.approve", "41", "ops.a").subject());
        assertEquals(1, jdbc.sql("SELECT count(*) FROM mx_approval_use WHERE subject = 'ops.b' AND action = 'break.approve' AND target = '41'")
                .query(Integer.class).single());
        assertEquals(401, status(() -> verifier.verify(t, "break.approve", "41", "ops.a")));             // replay
        assertEquals(401, status(() -> verifier.verify(null, "break.approve", "41", "ops.a")));
        String other = ok("ops.b", "ops-approver", "break.approve", "42");
        assertEquals(401, status(() -> verifier.verify(other, "break.approve", "41", "ops.a")));         // target
        assertEquals(401, status(() -> verifier.verify(other, "break.reject", "42", "ops.a")));          // action
        String foreign = token(FOREIGN.getPrivate(), "ops.b", "ops-approver", "break.approve", "43", 0, 300, "f1");
        assertEquals(401, status(() -> verifier.verify(foreign, "break.approve", "43", "ops.a")));
        String expired = token(ISSUER.getPrivate(), "ops.b", "ops-approver", "break.approve", "43", -1000, 300, "e1");
        assertEquals(401, status(() -> verifier.verify(expired, "break.approve", "43", "ops.a")));
        String longLived = token(ISSUER.getPrivate(), "ops.b", "ops-approver", "break.approve", "43", 0, 86_400, "l1");
        assertEquals(401, status(() -> verifier.verify(longLived, "break.approve", "43", "ops.a")));
        String tampered = ok("ops.b", "ops-approver", "break.approve", "43");
        String[] parts = tampered.split("\\.");
        String forged = parts[0] + "." + Base64.getUrlEncoder().withoutPadding().encodeToString(
                new String(Base64.getUrlDecoder().decode(parts[1]), StandardCharsets.UTF_8).replace("ops.b", "ops.z")
                        .getBytes(StandardCharsets.UTF_8)) + "." + parts[2];
        assertEquals(401, status(() -> verifier.verify(forged, "break.approve", "43", "ops.a")));
        String fin = ok("fin.a", "finance-approver", "break.approve", "43");
        assertEquals(403, status(() -> verifier.verify(fin, "break.approve", "43", "ops.a")));          // role
        String self = ok("ops.a", "ops-approver", "reversal.request", "T1");
        assertEquals(422, status(() -> verifier.verify(self, "reversal.request", "T1", "ops.a")));      // four-eyes
        assertEquals(0, jdbc.sql("SELECT count(*) FROM mx_approval_use WHERE target IN ('42','43','T1')")
                .query(Integer.class).single());                                                      // refused: unused
    }

    @Test
    void twoApproversDistinct() throws Exception {
        String a = ok("fin.a", "finance-approver", "break.write-off", "51");
        String a2 = ok("fin.a", "finance-approver", "break.write-off", "51");
        assertEquals(422, status(() -> verifier.verifyTwo(a, a2, "break.write-off", "51", "ops.a")));
        String b = ok("fin.b", "finance-approver", "break.write-off", "52");
        String c = ok("fin.c", "finance-approver", "break.write-off", "52");
        assertEquals(401, status(() -> verifier.verifyTwo(b, b, "break.write-off", "52", "ops.a")));
        assertEquals(2, verifier.verifyTwo(b, c, "break.write-off", "52", "ops.a").size());
    }

    @Test
    void noIssuerKeyFailsClosed() throws Exception {
        ApprovalVerifier closed = new ApprovalVerifier(new ApprovalProperties(props.issuer(), props.audience(), "",
                Duration.ofMinutes(15), Duration.ofSeconds(60)), jdbc, Clock.fixed(Instant.now(), ZoneOffset.UTC));
        String t = ok("ops.b", "ops-approver", "saga.resolve", "S1");
        assertEquals(503, status(() -> closed.verify(t, "saga.resolve", "S1", "ops.a")));
    }

    @Test
    void revalidationRecordsTheTokenSubjectAsApprover() throws Exception {
        byte[] raw = "H|NGB|MX|NGB-STL-AP-1|2026-01-02|1|2026-01-02T18:00:00+03:00|1.0|\n".getBytes(StandardCharsets.UTF_8);
        String sha = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(raw));
        SettlementIngest.Result q = ingest.ingest(raw, "ap-1.csv", "m1", sha);                       // no trailer
        assertEquals("quarantined", q.outcome());
        String f = String.valueOf(q.fileId());
        ResponseEntity<byte[]> r = settlement.revalidate(q.fileId(), ok("ops.b", "ops-approver", "file.revalidate", f),
                op("ops.a", "file.revalidate", f), new SettlementController.Revalidation("ops.z"));   // body ignored
        assertEquals(422, r.getStatusCode().value());
        assertEquals("ops.a/ops.b", jdbc.sql("SELECT operator || '/' || approver FROM mx_file_revalidation WHERE file_id = :f")
                .param("f", q.fileId()).query(String.class).single());
        assertEquals(1, jdbc.sql("""
                SELECT count(*) FROM mx_file_revalidation v JOIN mx_approval_use u ON u.jti = v.approval_jti
                 WHERE v.file_id = :f AND u.action = 'file.revalidate' AND u.subject = v.approver""")
                .param("f", q.fileId()).query(Integer.class).single());
        String opA = op("ops.a", "file.revalidate", f);
        String apB = ok("ops.b", "ops-approver", "file.revalidate", f);
        String apC = ok("ops.c", "ops-approver", "file.revalidate", f);
        String opC = op("ops.c", "file.revalidate", f);
        SettlementController.Revalidation body = new SettlementController.Revalidation("ops.a");
        assertEquals(401, status(() -> settlement.revalidate(q.fileId(), null, opA, body)));          // no approver token
        assertEquals(401, status(() -> settlement.revalidate(q.fileId(), apB, null, body)));          // no operator token
        assertEquals(422, status(() -> settlement.revalidate(q.fileId(), apC, opC, body)));           // one person
    }

    @Test
    void operatorTokenVerifiedAndKeptApartFromApproverTokens() throws Exception {
        String t = op("ops.a", "break.acknowledge", "61");
        assertEquals("ops.a", verifier.verifyOperator(t, "break.acknowledge", "61").subject());
        assertEquals("operator", jdbc.sql("SELECT kind FROM mx_approval_use WHERE target = '61'").query(String.class).single());
        assertEquals(401, status(() -> verifier.verifyOperator(t, "break.acknowledge", "61")));             // replay
        assertEquals(401, status(() -> verifier.verifyOperator(null, "break.acknowledge", "62")));
        String approval = token(ISSUER.getPrivate(), "ops.a", "ops-operator", "break.acknowledge", "62", 0, 300, "u1");
        assertEquals(401, status(() -> verifier.verifyOperator(approval, "break.acknowledge", "62")));      // use=approval
        String asApprover = op("ops.b", "break.approve", "62");
        assertEquals(401, status(() -> verifier.verify(asApprover, "break.approve", "62", null)));          // use=operator
        String noRole = token(ISSUER.getPrivate(), "ops.a", "ops-approver", "break.propose", "62", 0, 300, "u2", "operator");
        assertEquals(403, status(() -> verifier.verifyOperator(noRole, "break.propose", "62")));
        String other = op("ops.a", "break.propose", "63");
        assertEquals(401, status(() -> verifier.verifyOperator(other, "break.propose", "62")));
    }

    static String read(String sub, String role, long iatOffset, long life, String use) throws Exception {
        return token(ISSUER.getPrivate(), sub, role, "", "", iatOffset, life, UUID.randomUUID().toString(), use);
    }

    /** P-015 (M25): read tokens for the operations GETs: ops-viewer, at most 15 min, reusable, nothing recorded. */
    @Test
    void readTokenIsReusableShortLivedAndViewerOnly() throws Exception {
        String t = read("ops.v", "ops-viewer", 0, 600, "read");
        int before = jdbc.sql("SELECT count(*) FROM mx_approval_use").query(Integer.class).single();
        assertEquals("ops.v", verifier.verifyRead(t).subject());
        assertEquals("ops.v", verifier.verifyRead(t).subject());                  // reusable until it expires
        assertEquals(before, jdbc.sql("SELECT count(*) FROM mx_approval_use").query(Integer.class).single());
        assertEquals(401, status(() -> verifier.verifyRead(null)));
        String expired = read("ops.v", "ops-viewer", -1000, 300, "read");
        String tooLong = read("ops.v", "ops-viewer", 0, 3600, "read");
        String operatorUse = read("ops.v", "ops-viewer", 0, 300, "operator");
        String noRole = read("ops.v", "ops-operator", 0, 300, "read");
        assertEquals(401, status(() -> verifier.verifyRead(expired)));
        assertEquals(401, status(() -> verifier.verifyRead(tooLong)));          // over 15 min
        assertEquals(401, status(() -> verifier.verifyRead(operatorUse)));      // not a read token
        assertEquals(403, status(() -> verifier.verifyRead(noRole)));           // no viewer role
        String foreign = token(FOREIGN.getPrivate(), "ops.v", "ops-viewer", "", "", 0, 300, "rf1", "read");
        assertEquals(401, status(() -> verifier.verifyRead(foreign)));
        // and a read token never stands in for an operator or approver token
        String r = read("ops.v", "ops-viewer", 0, 300, "read");
        assertEquals(401, status(() -> verifier.verifyOperator(r, "break.acknowledge", "1")));
    }

    private int filter(String method, String path, int port, String token, AtomicBoolean passed) throws Exception {
        MockHttpServletRequest req = new MockHttpServletRequest(method, path);
        req.setServletPath(path);
        req.setLocalPort(port);
        if (token != null) req.addHeader("X-MX-Operator", token);
        MockHttpServletResponse res = new MockHttpServletResponse();
        passed.set(false);
        FilterChain chain = (a, b) -> passed.set(true);
        opsAccess.doFilter(req, res, chain);
        return res.getStatus();
    }

    /** P-015 (M25): ops GETs need a read token on every port; the ops listener serves ops GETs and actions only. */
    @Test
    void opsAccessByPortAndPath() throws Exception {
        AtomicBoolean passed = new AtomicBoolean();
        String t = read("ops.v", "ops-viewer", 0, 600, "read");
        assertEquals(401, filter("GET", "/v1/recon/breaks", 8080, null, passed));
        assertEquals(false, passed.get());
        filter("GET", "/v1/recon/breaks", 8080, t, passed);
        assertEquals(true, passed.get());
        filter("GET", "/v1/dr/site", 8081, t, passed);
        assertEquals(true, passed.get());
        assertEquals(403, filter("GET", "/v1/sagas/X", 8080, read("ops.v", "ops-operator", 0, 300, "read"), passed));
        // MI's reads and writes on 8080: untouched, no token
        filter("GET", "/v1/transactions/01ARZ3NDEKTSV4RRFFQ69G5FAV", 8080, null, passed);
        assertEquals(true, passed.get());
        filter("GET", "/v1/quotes/live", 8080, null, passed);
        assertEquals(true, passed.get());
        filter("POST", "/v1/transactions/01ARZ3NDEKTSV4RRFFQ69G5FAV/outcome", 8080, null, passed);
        assertEquals(true, passed.get());
        // the ops listener: MI's paths and actuator 404; four-eyes actions reach their controllers
        for (String[] mp : new String[][] {{"POST", "/v1/accept"}, {"GET", "/v1/transactions/01ARZ3NDEKTSV4RRFFQ69G5FAV"},
                {"POST", "/v1/transactions/01ARZ3NDEKTSV4RRFFQ69G5FAV/claim"}, {"POST", "/v1/saga-steps/1/outcome"},
                {"POST", "/v1/webhooks/X/delivered"}, {"POST", "/v1/settlement-files"}, {"GET", "/actuator/prometheus"},
                {"GET", "/v1/quotes/live"}}) {
            assertEquals(404, filter(mp[0], mp[1], 8081, t, passed), mp[1]);
            assertEquals(false, passed.get(), mp[1]);
        }
        for (String path : new String[] {"/v1/recon/breaks/7/acknowledge", "/v1/transactions/X/reversal-request",
                "/v1/dr/site/declare", "/v1/cpr/windows", "/v1/webhooks/X/redeliver", "/v1/settlement-files/3/revalidate"}) {
            filter("POST", path, 8081, null, passed);
            assertEquals(true, passed.get(), path);
        }
    }
}
