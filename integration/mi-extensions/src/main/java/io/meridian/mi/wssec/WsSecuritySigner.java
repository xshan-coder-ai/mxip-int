package io.meridian.mi.wssec;

import java.io.ByteArrayInputStream;
import java.io.StringWriter;
import java.nio.charset.StandardCharsets;
import java.security.PrivateKey;
import java.security.cert.X509Certificate;
import java.time.Clock;
import java.time.Instant;
import java.time.format.DateTimeFormatter;
import java.time.temporal.ChronoUnit;
import java.util.Base64;
import java.util.List;
import java.util.UUID;
import javax.xml.XMLConstants;
import javax.xml.crypto.dom.DOMStructure;
import javax.xml.crypto.dsig.CanonicalizationMethod;
import javax.xml.crypto.dsig.DigestMethod;
import javax.xml.crypto.dsig.Reference;
import javax.xml.crypto.dsig.SignatureMethod;
import javax.xml.crypto.dsig.SignedInfo;
import javax.xml.crypto.dsig.Transform;
import javax.xml.crypto.dsig.XMLSignatureFactory;
import javax.xml.crypto.dsig.dom.DOMSignContext;
import javax.xml.crypto.dsig.keyinfo.KeyInfo;
import javax.xml.crypto.dsig.spec.C14NMethodParameterSpec;
import javax.xml.crypto.dsig.spec.TransformParameterSpec;
import javax.xml.parsers.DocumentBuilderFactory;
import javax.xml.transform.OutputKeys;
import javax.xml.transform.TransformerFactory;
import javax.xml.transform.dom.DOMSource;
import javax.xml.transform.stream.StreamResult;
import org.w3c.dom.Document;
import org.w3c.dom.Element;
import org.w3c.dom.Node;

/**
 * WS-Security 1.0 signing of a SOAP 1.1/1.2 envelope (CH-41 §5.1, U-100): an X.509 BinarySecurityToken, a Timestamp
 * (Created, Expires = Created + TTL) and an XML Signature (RSA-SHA256, exclusive C14N, SHA-256 digests) over the
 * Timestamp and the Body, both referenced by wsu:Id. Signed after transformation, so nothing may change the envelope
 * afterwards. JDK only (javax.xml.crypto), no Rampart: testable without MI.
 */
public final class WsSecuritySigner {

    public static final String WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd";
    public static final String WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd";
    static final String X509V3 = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-x509-token-profile-1.0#X509v3";
    static final String B64 = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary";

    private final PrivateKey key;
    private final X509Certificate cert;
    private final long ttlSeconds;
    private final Clock clock;

    public WsSecuritySigner(PrivateKey key, X509Certificate cert, long ttlSeconds, Clock clock) {
        if (key == null || cert == null) throw new IllegalArgumentException("signing key and certificate required");
        if (ttlSeconds < 1 || ttlSeconds > 3600) throw new IllegalArgumentException("timestamp TTL 1..3600 s");
        this.key = key;
        this.cert = cert;
        this.ttlSeconds = ttlSeconds;
        this.clock = clock;
    }

    /** Returns the signed envelope (UTF-8 XML, no declaration). An existing wsse:Security header is refused. */
    public String sign(String envelopeXml) throws Exception {
        Document doc = parse(envelopeXml);
        Element env = doc.getDocumentElement();
        String soapNs = env.getNamespaceURI();
        if (!"Envelope".equals(env.getLocalName())) throw new IllegalArgumentException("not a SOAP envelope");
        Element body = child(env, soapNs, "Body");
        if (body == null) throw new IllegalArgumentException("SOAP Body missing");
        Element header = child(env, soapNs, "Header");
        if (header == null) {
            header = doc.createElementNS(soapNs, prefix(env) + "Header");
            env.insertBefore(header, body);
        } else if (child(header, WSSE, "Security") != null) {
            throw new IllegalArgumentException("envelope already carries wsse:Security");
        }
        String sfx = UUID.randomUUID().toString();
        String bodyId = "Body-" + sfx, tsId = "TS-" + sfx, tokenId = "X509-" + sfx;
        body.setAttributeNS(XMLConstants.XMLNS_ATTRIBUTE_NS_URI, "xmlns:wsu", WSU);
        body.setAttributeNS(WSU, "wsu:Id", bodyId);
        body.setIdAttributeNS(WSU, "Id", true);

        Element sec = doc.createElementNS(WSSE, "wsse:Security");
        sec.setAttributeNS(XMLConstants.XMLNS_ATTRIBUTE_NS_URI, "xmlns:wsse", WSSE);
        sec.setAttributeNS(XMLConstants.XMLNS_ATTRIBUTE_NS_URI, "xmlns:wsu", WSU);
        sec.setAttributeNS(soapNs, prefix(env) + "mustUnderstand", "1");
        header.appendChild(sec);

        Element token = doc.createElementNS(WSSE, "wsse:BinarySecurityToken");
        token.setAttribute("EncodingType", B64);
        token.setAttribute("ValueType", X509V3);
        token.setAttributeNS(WSU, "wsu:Id", tokenId);
        token.setIdAttributeNS(WSU, "Id", true);
        token.setTextContent(Base64.getEncoder().encodeToString(cert.getEncoded()));
        sec.appendChild(token);

        Instant created = clock.instant().truncatedTo(ChronoUnit.SECONDS);
        Element ts = doc.createElementNS(WSU, "wsu:Timestamp");
        ts.setAttributeNS(WSU, "wsu:Id", tsId);
        ts.setIdAttributeNS(WSU, "Id", true);
        Element c = doc.createElementNS(WSU, "wsu:Created");
        c.setTextContent(DateTimeFormatter.ISO_INSTANT.format(created));
        Element e = doc.createElementNS(WSU, "wsu:Expires");
        e.setTextContent(DateTimeFormatter.ISO_INSTANT.format(created.plusSeconds(ttlSeconds)));
        ts.appendChild(c);
        ts.appendChild(e);
        sec.appendChild(ts);

        XMLSignatureFactory fac = factory();
        DigestMethod sha256 = fac.newDigestMethod(DigestMethod.SHA256, null);
        List<Transform> exc = List.of(fac.newTransform(CanonicalizationMethod.EXCLUSIVE, (TransformParameterSpec) null));
        List<Reference> refs = List.of(
                fac.newReference("#" + tsId, sha256, exc, null, null),
                fac.newReference("#" + bodyId, sha256, exc, null, null));
        SignedInfo si = fac.newSignedInfo(
                fac.newCanonicalizationMethod(CanonicalizationMethod.EXCLUSIVE, (C14NMethodParameterSpec) null),
                fac.newSignatureMethod("http://www.w3.org/2001/04/xmldsig-more#rsa-sha256", null), refs);

        Element str = doc.createElementNS(WSSE, "wsse:SecurityTokenReference");
        Element ref = doc.createElementNS(WSSE, "wsse:Reference");
        ref.setAttribute("URI", "#" + tokenId);
        ref.setAttribute("ValueType", X509V3);
        str.appendChild(ref);
        KeyInfo ki = fac.getKeyInfoFactory().newKeyInfo(List.of(new DOMStructure(str)));

        DOMSignContext ctx = new DOMSignContext(key, sec);
        ctx.setDefaultNamespacePrefix("ds");
        fac.newXMLSignature(si, ki).sign(ctx);
        return serialize(doc);
    }

    /**
     * Inside MI (Equinox) javax.xml.crypto is exported by an OSGi bundle (Apache Santuario), not the JDK; the JDK's
     * default "DOM" provider then fails with a ClassCastException (lab finding F45). Use the provider that ships with
     * the API classes actually loaded; on a plain JDK that class is absent and the default provider is right.
     */
    public String subject() {
        return cert.getSubjectX500Principal().getName();
    }

    public static String providerName() {
        return factory().getProvider().getName();
    }

    static XMLSignatureFactory factory() {
        ClassLoader cl = XMLSignatureFactory.class.getClassLoader();
        if (cl != null) {
            try {
                Class<?> ri = Class.forName("org.apache.jcp.xml.dsig.internal.dom.XMLDSigRI", true, cl);
                return XMLSignatureFactory.getInstance("DOM", (java.security.Provider) ri.getDeclaredConstructor().newInstance());
            } catch (ReflectiveOperationException | LinkageError | RuntimeException e) {
                // not Santuario's API bundle: fall through to the platform provider
            }
        }
        return XMLSignatureFactory.getInstance("DOM");
    }

    static Document parse(String xml) throws Exception {
        DocumentBuilderFactory dbf = DocumentBuilderFactory.newInstance();
        dbf.setNamespaceAware(true);
        dbf.setFeature("http://apache.org/xml/features/disallow-doctype-decl", true);
        dbf.setFeature(XMLConstants.FEATURE_SECURE_PROCESSING, true);
        dbf.setXIncludeAware(false);
        dbf.setExpandEntityReferences(false);
        return dbf.newDocumentBuilder().parse(new ByteArrayInputStream(xml.getBytes(StandardCharsets.UTF_8)));
    }

    static String serialize(Document doc) throws Exception {
        var t = TransformerFactory.newInstance().newTransformer();
        t.setOutputProperty(OutputKeys.OMIT_XML_DECLARATION, "yes");
        t.setOutputProperty(OutputKeys.INDENT, "no");
        StringWriter w = new StringWriter();
        t.transform(new DOMSource(doc), new StreamResult(w));
        return w.toString();
    }

    static Element child(Element parent, String ns, String local) {
        for (Node n = parent.getFirstChild(); n != null; n = n.getNextSibling()) {
            if (n instanceof Element el && local.equals(el.getLocalName()) && ns.equals(el.getNamespaceURI())) return el;
        }
        return null;
    }

    private static String prefix(Element env) {
        return env.getPrefix() == null ? "" : env.getPrefix() + ":";
    }
}
