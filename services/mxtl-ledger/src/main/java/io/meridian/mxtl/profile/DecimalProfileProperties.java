package io.meridian.mxtl.profile;

import java.util.Map;
import org.springframework.boot.context.properties.ConfigurationProperties;

/**
 * Per-partner currency precision (D-CH35-1), from configuration (chart {@code mxtl.decimalProfiles}, a mounted file
 * in compose): client_id -> currency -> decimal places the partner may send. Use bracket keys for client ids with
 * dashes ({@code "[orbit-pay]"}). Applied at startup; a client without a profile gets the currency default.
 */
@ConfigurationProperties(prefix = "mxtl.decimal-profiles")
public record DecimalProfileProperties(Map<String, Map<String, Integer>> clients) {}
