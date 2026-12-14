package io.meridian.mi.handlers;

import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import java.time.Clock;
import java.util.Map;
import org.apache.axis2.AxisFault;
import org.apache.axis2.Constants;
import org.apache.synapse.MessageContext;
import org.apache.synapse.commons.json.JsonUtil;
import org.apache.synapse.core.axis2.Axis2MessageContext;
import org.apache.synapse.core.axis2.Axis2Sender;
import org.apache.synapse.rest.AbstractHandler;
import org.apache.commons.logging.Log;
import org.apache.commons.logging.LogFactory;

/**
 * API handler: verifies the gateway's backend JWT and sets {@code mx.client_id}. Requests without
 * a valid token get 401 and never reach a sequence, so client_id cannot be forged by a caller that
 * reaches MI directly (defence in depth behind mTLS and NetworkPolicy).
 *
 * Handler properties: trustedCertPath (PEM of the gateway's JWT signing cert, mounted from the
 * secret store), expectedIssuer, clientIdClaim, leewaySeconds.
 */
public class BackendJwtHandler extends AbstractHandler {
    private static final Log log = LogFactory.getLog(BackendJwtHandler.class);
    private static final String HEADER = "X-JWT-Assertion";

    private String trustedCertPath = "/home/wso2carbon/secrets/gateway-jwt.pem";
    private String trustedCertAlias;        // informational; the PEM path is what is loaded
    private String expectedIssuer;
    private String clientIdClaim = "http://wso2.org/claims/applicationUUId";
    private long leewaySeconds = 30;
    private volatile JwtVerifier verifier;

    @Override
    public boolean handleRequest(MessageContext ctx) {
        org.apache.axis2.context.MessageContext axis2 = ((Axis2MessageContext) ctx).getAxis2MessageContext();
        @SuppressWarnings("unchecked")
        Map<String, String> headers = (Map<String, String>) axis2.getProperty(
                org.apache.axis2.context.MessageContext.TRANSPORT_HEADERS);
        String token = headers == null ? null : headers.get(HEADER);
        JwtVerifier.Result r = verifier().verify(token);
        if (!r.valid()) {
            log.warn("backend JWT rejected: " + r.reason());
            reject(ctx, axis2);
            return false;
        }
        ctx.setProperty("mx.client_id", r.clientId());
        return true;
    }

    @Override
    public boolean handleResponse(MessageContext ctx) {
        return true;
    }

    private JwtVerifier verifier() {
        JwtVerifier v = verifier;
        if (v == null) {
            synchronized (this) {
                if (verifier == null) {
                    try (InputStream in = Files.newInputStream(Path.of(trustedCertPath))) {
                        X509Certificate cert = (X509Certificate) CertificateFactory.getInstance("X.509")
                                .generateCertificate(in);
                        verifier = new JwtVerifier(cert.getPublicKey(), expectedIssuer, clientIdClaim,
                                leewaySeconds, Clock.systemUTC());
                    } catch (Exception e) {
                        throw new IllegalStateException("cannot load gateway JWT certificate " + trustedCertPath, e);
                    }
                }
                v = verifier;
            }
        }
        return v;
    }

    private static void reject(MessageContext ctx, org.apache.axis2.context.MessageContext axis2) {
        try {
            JsonUtil.getNewJsonPayload(axis2,
                    "{\"type\":\"https://api.mx.example/problems/unauthenticated\",\"title\":\"Unauthorized\",\"status\":401}",
                    true, true);
        } catch (AxisFault e) {
            log.error("cannot build 401 payload", e);
        }
        axis2.setProperty(Constants.Configuration.MESSAGE_TYPE, "application/problem+json");
        axis2.setProperty(Constants.Configuration.CONTENT_TYPE, "application/problem+json");
        axis2.setProperty("HTTP_SC", 401);
        axis2.removeProperty("NO_ENTITY_BODY");
        ctx.setTo(null);
        ctx.setResponse(true);
        Axis2Sender.sendBack(ctx);
    }

    public void setTrustedCertPath(String p) { this.trustedCertPath = p; }
    public void setTrustedCertAlias(String a) { this.trustedCertAlias = a; }
    public void setExpectedIssuer(String i) { this.expectedIssuer = i; }
    public void setClientIdClaim(String c) { this.clientIdClaim = c; }
    public void setLeewaySeconds(String s) { this.leewaySeconds = Long.parseLong(s); }
    public String getTrustedCertAlias() { return trustedCertAlias; }
}
