package io.meridian.mxtl.profile;

import java.util.Locale;
import java.util.Map;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.boot.context.event.ApplicationReadyEvent;
import org.springframework.context.event.EventListener;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Transactional;

/**
 * Writes the configured profiles into {@code mx_partner_currency_profile} (source {@code config}) when MXTL starts.
 * A profile for an unknown currency or with more places than the currency's minor units fails the start: a wrong
 * precision must never silently accept or refuse partner amounts (fail fast; the database trigger also refuses).
 * Profiles removed from configuration stay in the table until changed (an explicit, audited change).
 */
@Component
public class DecimalProfileSync {

    private static final Logger log = LoggerFactory.getLogger(DecimalProfileSync.class);

    private final JdbcClient jdbc;
    private final DecimalProfileProperties props;

    public DecimalProfileSync(JdbcClient jdbc, DecimalProfileProperties props) {
        this.jdbc = jdbc;
        this.props = props;
    }

    @EventListener(ApplicationReadyEvent.class)
    @Transactional
    public void apply() {
        if (props.clients() == null || props.clients().isEmpty()) return;
        int n = 0;
        for (Map.Entry<String, Map<String, Integer>> client : props.clients().entrySet()) {
            for (Map.Entry<String, Integer> cur : client.getValue().entrySet()) {
                String currency = cur.getKey().toUpperCase(Locale.ROOT);
                Integer minor = jdbc.sql("SELECT iso_minor_units FROM mx_currency WHERE code = :c").param("c", currency)
                        .query(Integer.class).optional().orElse(null);
                if (minor == null || cur.getValue() == null || cur.getValue() < 0 || cur.getValue() > minor) {
                    throw new IllegalStateException("decimal profile " + client.getKey() + "/" + currency + "="
                            + cur.getValue() + " is invalid (currency minor units: " + minor + ")");
                }
                jdbc.sql("""
                        INSERT INTO mx_partner_currency_profile (client_id, currency, max_accept_decimals, source)
                        VALUES (:cl, :c, :d, 'config')
                        ON CONFLICT (client_id, currency) DO UPDATE
                           SET max_accept_decimals = EXCLUDED.max_accept_decimals, source = 'config', updated_at = now()
                         WHERE mx_partner_currency_profile.max_accept_decimals <> EXCLUDED.max_accept_decimals
                            OR mx_partner_currency_profile.source <> 'config'""")
                        .param("cl", client.getKey()).param("c", currency).param("d", cur.getValue()).update();
                n++;
            }
        }
        log.info("decimal profiles applied: {} client/currency entries", n);
    }
}
