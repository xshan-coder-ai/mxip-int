package io.meridian.mi.wssec;

import java.io.ByteArrayInputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Clock;
import java.util.Iterator;
import org.apache.axiom.om.OMElement;
import org.apache.axiom.om.util.StAXUtils;
import org.apache.axiom.soap.SOAPEnvelope;
import org.apache.axiom.soap.impl.builder.StAXSOAPModelBuilder;
import org.apache.synapse.MessageContext;
import org.apache.synapse.SynapseException;
import org.apache.synapse.mediators.AbstractMediator;

/**
 * Signs the current SOAP envelope with WS-Security (CH-41 §5.1, U-100) per a policy local entry:
 * <pre>
 * &lt;mxsec:Policy xmlns:mxsec="urn:meridian:mx:wssec:v1"&gt;
 *   &lt;mxsec:KeyFileEnv&gt;CPR_WSSEC_KEY_FILE&lt;/mxsec:KeyFileEnv&gt;   PKCS#8 PEM, mounted from the secret store
 *   &lt;mxsec:CertFileEnv&gt;CPR_WSSEC_CERT_FILE&lt;/mxsec:CertFileEnv&gt; the X.509 certificate CPR registered
 *   &lt;mxsec:TimestampTtlSeconds&gt;300&lt;/mxsec:TimestampTtlSeconds&gt;
 * &lt;/mxsec:Policy&gt;
 * </pre>
 * Parts are fixed: Timestamp and Body (RSA-SHA256, exclusive C14N, SHA-256). No key: fault (fail closed, nothing is
 * sent unsigned). Key files are re-read when they change (rotation by the secret store). Use right before the call:
 * nothing may modify the envelope after signing.
 */
public class WsSecuritySignMediator extends AbstractMediator {

    static final String NS = "urn:meridian:mx:wssec:v1";

    private String policyKey;
    private volatile Cached cached;

    private record Cached(String keyPath, String certPath, long keyMtime, long certMtime, long ttl, WsSecuritySigner signer) {}

    public void setPolicyKey(String policyKey) {
        this.policyKey = policyKey;
    }

    public String getPolicyKey() {
        return policyKey;
    }

    @Override
    public boolean mediate(MessageContext synCtx) {
        try {
            WsSecuritySigner signer = signer(synCtx);
            String signed = signer.sign(synCtx.getEnvelope().toString());
            // axiom 1.2.11 API (the MI 4.6.0 runtime): no OMXMLBuilderFactory
            SOAPEnvelope env = new StAXSOAPModelBuilder(StAXUtils.createXMLStreamReader(
                    new ByteArrayInputStream(signed.getBytes(StandardCharsets.UTF_8)), "UTF-8")).getSOAPEnvelope();
            env.build();
            synCtx.setEnvelope(env);
            synCtx.setProperty("wssec_signed", "true");
            return true;
        } catch (SynapseException e) {
            throw e;
        } catch (Exception e) {
            handleException("WS-Security signing failed: " + e.getClass().getSimpleName() + ": " + e.getMessage(), synCtx);
            return false;
        }
    }

    private WsSecuritySigner signer(MessageContext synCtx) throws Exception {
        Object entry = policyKey == null ? null : synCtx.getEntry(policyKey);
        if (!(entry instanceof OMElement policy)) throw new IllegalStateException("policy entry '" + policyKey + "' not found");
        String keyPath = env(text(policy, "KeyFileEnv"));
        String certPath = env(text(policy, "CertFileEnv"));
        String ttlText = text(policy, "TimestampTtlSeconds");
        long ttl = ttlText == null ? 300 : Long.parseLong(ttlText.trim());
        long km = Files.getLastModifiedTime(Path.of(keyPath)).toMillis();
        long cm = Files.getLastModifiedTime(Path.of(certPath)).toMillis();
        Cached c = cached;
        if (c == null || !c.keyPath().equals(keyPath) || !c.certPath().equals(certPath) || c.keyMtime() != km
                || c.certMtime() != cm || c.ttl() != ttl) {
            c = new Cached(keyPath, certPath, km, cm, ttl, new WsSecuritySigner(WsSecurityKeys.privateKey(Path.of(keyPath)),
                    WsSecurityKeys.certificate(Path.of(certPath)), ttl, Clock.systemUTC()));
            cached = c;
            log.info("CPR WS-Security signer loaded (XML Signature provider " + WsSecuritySigner.providerName()
                    + ", certificate " + c.signer().subject() + ")");
        }
        return c.signer();
    }

    private static String env(String name) {
        if (name == null || name.isBlank()) throw new IllegalStateException("policy names no key/cert file variable");
        String v = System.getenv(name.trim());
        if (v == null || v.isBlank()) throw new IllegalStateException(name.trim() + " not set: no signing key");
        return v.trim();
    }

    private static String text(OMElement policy, String local) {
        for (Iterator<?> it = policy.getChildElements(); it.hasNext();) {
            OMElement e = (OMElement) it.next();
            if (local.equals(e.getLocalName()) && NS.equals(e.getQName().getNamespaceURI())) return e.getText();
        }
        return null;
    }
}
