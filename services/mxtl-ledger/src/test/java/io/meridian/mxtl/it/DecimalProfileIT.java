package io.meridian.mxtl.it;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.meridian.mxtl.domain.AcceptOutcome;
import io.meridian.mxtl.domain.PaymentRequest;
import io.meridian.mxtl.service.AcceptService;
import io.meridian.mxtl.service.SagaService;
import java.nio.charset.StandardCharsets;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.testcontainers.service.connection.ServiceConnection;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.postgresql.PostgreSQLContainer;
import org.testcontainers.rabbitmq.RabbitMQContainer;

/**
 * D-CH35-1 per-partner decimal profiles on a real PostgreSQL: the accept path and the fee quote use the partner's
 * profile, else the currency default; problem types unchanged; profiles from configuration; the V11 migration seeds
 * existing clients with the precision they had; a profile can never exceed the currency's minor units.
 */
@Testcontainers
@SpringBootTest(properties = {
        "spring.flyway.enabled=true",
        "mxtl.outbox.poll-interval=1h",
        "mxtl.saga.timer-interval=1h",
        "mxtl.recon.interval=1h",
        "mxtl.lost-window.enabled=false",
        "mxtl.dr.enabled=false",
        "mxtl.decimal-profiles.clients[partner-b].IQD=3",
        "mxtl.decimal-profiles.clients[partner-b].USD=2",
        "mxtl.decimal-profiles.clients[partner-c].USD=0"})
class DecimalProfileIT {

    @Container @ServiceConnection
    static PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:18-alpine");

    @Container @ServiceConnection
    static RabbitMQContainer rabbit = new RabbitMQContainer("rabbitmq:4-management-alpine");

    @Autowired AcceptService accept;
    @Autowired SagaService sagas;
    @Autowired JdbcClient jdbc;

    private AcceptOutcome pay(String client, String amount, String currency) {
        return accept.accept(client, UUID.randomUUID(),
                new PaymentRequest("DP-" + UUID.randomUUID(), amount, currency, "NGB0012345678", "TRANSFER"), null);
    }

    private static String type(AcceptOutcome o) {
        return new String(o.body(), StandardCharsets.UTF_8);
    }

    @Test
    void acceptUsesThePartnersProfileElseTheDefault() {
        assertEquals(202, pay("partner-b", "10.500", "IQD").status());           // fils allowed
        AcceptOutcome tooMany = pay("partner-b", "10.5005", "IQD");
        assertEquals(422, tooMany.status());
        assertTrue(type(tooMany).contains("/too-many-decimals"), type(tooMany));
        AcceptOutcome dflt = pay("partner-z", "10.5", "IQD");                     // no profile: IQD 0
        assertEquals(422, dflt.status());
        assertTrue(type(dflt).contains("/too-many-decimals"));
        assertEquals(202, pay("partner-z", "10", "IQD").status());
        assertEquals(202, pay("partner-c", "5", "USD").status());
        assertEquals(422, pay("partner-c", "5.50", "USD").status());               // whole dollars only
        assertEquals(202, pay("partner-b", "5.50", "USD").status());
        AcceptOutcome eur = pay("partner-b", "5", "EUR");
        assertEquals(422, eur.status());
        assertTrue(type(eur).contains("/unsupported-currency"));
        for (String zero : new String[] {"0", "0.000"}) {
            AcceptOutcome none = pay("partner-b", zero, "IQD");                    // V15: refused and stored, not a 500
            assertEquals(422, none.status());
            assertTrue(type(none).contains("/invalid-amount"), type(none));
        }
        assertEquals(2, jdbc.sql("SELECT count(*) FROM mx_transaction WHERE amount = 0 AND state = 'REJECTED'")
                .query(Integer.class).single());
        assertThrows(org.springframework.dao.DataIntegrityViolationException.class, () -> jdbc.sql(
                "UPDATE mx_transaction SET state = 'RECEIVED' WHERE amount = 0").update());
        assertEquals("partner-b:IQD=3/config partner-b:USD=2/config partner-c:USD=0/config", jdbc.sql("""
                SELECT string_agg(client_id || ':' || currency || '=' || max_accept_decimals || '/' || source, ' '
                                  ORDER BY client_id, currency)
                  FROM mx_partner_currency_profile WHERE source = 'config'""").query(String.class).single());
    }

    @Test
    void feeQuoteIsStatedAtThePartnersPrecision() {
        OffsetDateTime exp = OffsetDateTime.now(ZoneOffset.UTC).plusMinutes(30);
        SagaService.QuoteResult b = sagas.recordQuote("partner-b", "P-DP-1", "CPRQ-DP-1", "12000.500", "IQD", exp, "<r/>");
        assertEquals(201, b.status(), b.detail());
        assertEquals("12000.5", b.quote().amountText());
        assertEquals(422, sagas.recordQuote("partner-z", "P-DP-2", "CPRQ-DP-2", "12000.500", "IQD", exp, "<r/>").status());
    }

    @Test
    void migrationSeedsExistingClientsAndProfilesStayWithinMinorUnits() {
        jdbc.sql("""
                INSERT INTO mx_transaction (mx_txn_id, e2e_id, client_id, op_payment_ref, amount, amount_text, currency,
                                            creditor_ngb_account, purpose, state)
                VALUES ('01KS0000000000000000000001', 'MXE01KS0000000000000000000001', 'legacy-client', 'L-1', 7, '7',
                        'IQD', 'NGB0012345678', 'TRANSFER', 'COMPLETED')""").update();
        assertTrue(jdbc.sql("SELECT mx_seed_partner_profiles()").query(Integer.class).single() >= 2);
        assertEquals("IQD=0/migration USD=2/migration", jdbc.sql("""
                SELECT string_agg(currency || '=' || max_accept_decimals || '/' || source, ' ' ORDER BY currency)
                  FROM mx_partner_currency_profile WHERE client_id = 'legacy-client'""").query(String.class).single());
        jdbc.sql("SELECT mx_seed_partner_profiles()").query(Integer.class).single();          // idempotent
        assertEquals(3, jdbc.sql("SELECT max_accept_decimals FROM mx_partner_currency_profile WHERE client_id = 'partner-b' AND currency = 'IQD'")
                .query(Integer.class).single());                                                  // config untouched
        assertThrows(RuntimeException.class, () -> jdbc.sql("""
                INSERT INTO mx_partner_currency_profile (client_id, currency, max_accept_decimals, source)
                VALUES ('too-fine', 'USD', 3, 'config')""").update());                        // USD has 2 minor units
    }
}
