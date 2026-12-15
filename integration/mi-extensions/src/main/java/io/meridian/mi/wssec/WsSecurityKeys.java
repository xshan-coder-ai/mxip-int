package io.meridian.mi.wssec;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.KeyFactory;
import java.security.PrivateKey;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import java.security.spec.PKCS8EncodedKeySpec;
import java.util.Base64;

/** PEM loading for the signing key (PKCS#8 "PRIVATE KEY", RSA) and its X.509 certificate. Never logs key material. */
public final class WsSecurityKeys {

    private WsSecurityKeys() {}

    public static PrivateKey privateKey(Path pem) throws Exception {
        String s = Files.readString(pem, StandardCharsets.US_ASCII);
        if (!s.contains("-----BEGIN PRIVATE KEY-----")) {
            throw new IllegalArgumentException("signing key must be PKCS#8 PEM (BEGIN PRIVATE KEY)");
        }
        String b64 = s.replaceAll("-----(BEGIN|END) PRIVATE KEY-----", "").replaceAll("\\s", "");
        return KeyFactory.getInstance("RSA").generatePrivate(new PKCS8EncodedKeySpec(Base64.getDecoder().decode(b64)));
    }

    public static X509Certificate certificate(Path pem) throws Exception {
        try (var in = Files.newInputStream(pem)) {
            return (X509Certificate) CertificateFactory.getInstance("X.509").generateCertificate(in);
        }
    }
}
