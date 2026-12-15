package io.meridian.mxtl.approval;

import java.time.Duration;
import org.springframework.boot.context.properties.ConfigurationProperties;

/**
 * Approver identity (CH-47 TM47-03/TM47-04, G-02). An approver presents a separate signed token (RS256 JWT) from the
 * operations identity provider; MXTL verifies it against {@code publicKeyFile} (PEM SubjectPublicKeyInfo, mounted
 * from Vault via ESO, never in Git or values). An empty key fails closed: every approval is refused (503).
 *
 * @param issuer        expected {@code iss}
 * @param audience      expected {@code aud}
 * @param publicKeyFile path of the issuer's public key; empty = approvals unavailable
 * @param maxLifetime   longest accepted {@code exp - iat} (15 min)
 * @param clockSkew     tolerance for {@code iat}/{@code exp} (60 s)
 */
@ConfigurationProperties(prefix = "mxtl.approvals")
public record ApprovalProperties(String issuer, String audience, String publicKeyFile, Duration maxLifetime,
                                 Duration clockSkew) {}
