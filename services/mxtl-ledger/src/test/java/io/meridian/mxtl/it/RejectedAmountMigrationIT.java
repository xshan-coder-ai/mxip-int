package io.meridian.mxtl.it;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.meridian.mxtl.domain.AcceptOutcome;
import io.meridian.mxtl.domain.PaymentRequest;
import io.meridian.mxtl.service.AcceptService;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.sql.Statement;
import java.util.UUID;
import javax.sql.DataSource;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.testcontainers.service.connection.ServiceConnection;
import org.springframework.core.io.ClassPathResource;
import org.springframework.dao.DataAccessException;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.postgresql.PostgreSQLContainer;
import org.testcontainers.rabbitmq.RabbitMQContainer;

/**
 * V15 replaces the amount check without reading old rows; V16 reads them without stopping payments. Each test runs the
 * migration file itself in a transaction that is left open, so its locks are held for as long as the test needs, and pays
 * through the ledger's own accept path meanwhile. A wait for a lock fails after 2 s instead of hanging.
 */
@Testcontainers
@SpringBootTest(properties = {
        "spring.flyway.enabled=true",
        "spring.datasource.hikari.connection-init-sql=SET lock_timeout = '2s'",
        "mxtl.outbox.poll-interval=1h",
        "mxtl.saga.timer-interval=1h",
        "mxtl.recon.interval=1h",
        "mxtl.lost-window.enabled=false",
        "mxtl.dr.enabled=false"})
class RejectedAmountMigrationIT {

    @Container @ServiceConnection
    static PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:18-alpine");

    @Container @ServiceConnection
    static RabbitMQContainer rabbit = new RabbitMQContainer("rabbitmq:4-management-alpine");

    @Autowired AcceptService accept;
    @Autowired JdbcClient jdbc;
    @Autowired DataSource dataSource;

    private AcceptOutcome pay(String amount) {
        return accept.accept("partner-v16", UUID.randomUUID(),
                new PaymentRequest("V16-" + UUID.randomUUID(), amount, "IQD", "NGB0012345678", "TRANSFER"), null);
    }

    private static String migration(String file) throws Exception {
        return new ClassPathResource("db/migration/" + file).getContentAsString(StandardCharsets.UTF_8);
    }

    private static void run(Connection c, String file) throws Exception {
        try (Statement s = c.createStatement()) {
            s.execute(migration(file));
        }
    }

    private boolean oldRowsChecked() {
        return jdbc.sql("SELECT convalidated FROM pg_constraint WHERE conname = 'mx_transaction_amount_check' "
                + "AND conrelid = 'mx_transaction'::regclass").query(Boolean.class).single();
    }

    /** Back to the moment between V15 and V16, with a payment already in the table. */
    @BeforeEach
    void afterV15() throws Exception {
        assertEquals(202, pay("1000").status());
        try (Connection c = dataSource.getConnection()) {
            run(c, "V15__rejected_amount.sql");
        }
        assertFalse(oldRowsChecked(), "V15 must leave the old rows to V16");
    }

    @Test
    void newPaymentsAreAcceptedWhileV16ChecksTheOldRows() throws Exception {
        try (Connection migration = dataSource.getConnection()) {
            migration.setAutoCommit(false);
            run(migration, "V16__validate_rejected_amount.sql");              // its lock is held until the commit below

            assertEquals(202, pay("2500").status());
            assertEquals(422, pay("0").status());
            assertTrue(jdbc.sql("UPDATE mx_transaction SET updated_at = updated_at WHERE client_id = 'partner-v16'")
                    .update() >= 3);
            assertFalse(oldRowsChecked(), "the migration must still be open here");

            migration.commit();
            migration.setAutoCommit(true);
        }
        assertTrue(oldRowsChecked());
    }

    @Test
    void theSameCheckNoticesAMigrationThatDoesBlockPayments() throws Exception {
        try (Connection migration = dataSource.getConnection()) {
            migration.setAutoCommit(false);
            run(migration, "V15__rejected_amount.sql");                       // replaces the constraint: blocks, briefly
            assertThrows(DataAccessException.class, () -> pay("2500"));
            migration.rollback();
            migration.setAutoCommit(true);
        }
        assertEquals(202, pay("2500").status());
    }
}
