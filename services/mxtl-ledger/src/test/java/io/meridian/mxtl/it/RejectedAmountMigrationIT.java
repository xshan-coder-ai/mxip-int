package io.meridian.mxtl.it;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTimeoutPreemptively;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.meridian.mxtl.domain.AcceptOutcome;
import io.meridian.mxtl.domain.PaymentRequest;
import io.meridian.mxtl.service.AcceptService;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.time.Duration;
import java.util.UUID;
import javax.sql.DataSource;
import org.flywaydb.core.Flyway;
import org.flywaydb.core.api.FlywayException;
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
 * through the ledger's own accept path meanwhile. A wait for a lock fails after 2 s instead of hanging. V15 itself gives
 * up after 1 s when it cannot have the table, and the migrations Job can then be run again.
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
            c.setAutoCommit(false);                                           // as Flyway: one transaction per migration
            run(c, "V15__rejected_amount.sql");
            c.commit();
            c.setAutoCommit(true);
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

    private static String text(Connection c, String sql) throws SQLException {
        try (Statement s = c.createStatement(); ResultSet r = s.executeQuery(sql)) {
            r.next();
            return r.getString(1);
        }
    }

    private static String sqlState(Throwable t) {
        for (Throwable x = t; x != null; x = x.getCause()) {
            if (x instanceof SQLException e) {
                return e.getSQLState();
            }
        }
        return null;
    }

    /** Real Flyway on a database of its own, over plain connections: only V15's own limit can end the wait. */
    @Test
    void v15GivesUpBehindAnOpenTransactionChangesNothingAndSucceedsOnTheNextRun() throws Exception {
        jdbc.sql("CREATE DATABASE v15_rerun").update();
        String url = "jdbc:postgresql://" + postgres.getHost() + ":" + postgres.getMappedPort(5432) + "/v15_rerun";
        String user = postgres.getUsername();
        String password = postgres.getPassword();
        String applied = "SELECT string_agg(version || ':' || success, ',' ORDER BY installed_rank) "
                + "FROM flyway_schema_history WHERE version::int >= 14";
        String constraint = "SELECT pg_get_constraintdef(oid) || ' ' || convalidated FROM pg_constraint "
                + "WHERE conname = 'mx_transaction_amount_check' AND conrelid = 'mx_transaction'::regclass";
        Flyway.configure().dataSource(url, user, password).target("14").load().migrate();
        Flyway job = Flyway.configure().dataSource(url, user, password).load();

        try (Connection look = DriverManager.getConnection(url, user, password);
             Connection open = DriverManager.getConnection(url, user, password)) {
            String before = text(look, constraint);
            open.setAutoCommit(false);
            text(open, "SELECT count(*) FROM mx_transaction");                // a long report: reading is enough to block V15

            FlywayException gaveUp = assertTimeoutPreemptively(Duration.ofSeconds(20),
                    () -> assertThrows(FlywayException.class, job::migrate));
            assertEquals("55P03", sqlState(gaveUp), () -> "expected a lock timeout: " + gaveUp);
            assertEquals("14:true", text(look, applied));                     // no failed row, so no flyway repair
            assertEquals(before, text(look, constraint));

            open.rollback();
            assertEquals(2, job.migrate().migrationsExecuted);
            assertEquals("14:true,15:true,16:true", text(look, applied));
            assertTrue(text(look, constraint).endsWith(" true"));
        }
    }

    @Test
    void aPaymentThatWaitsBehindV15IsStillAccepted() throws Exception {
        try (Connection report = dataSource.getConnection(); Connection migration = dataSource.getConnection()) {
            report.setAutoCommit(false);
            text(report, "SELECT count(*) FROM mx_transaction");
            migration.setAutoCommit(false);
            var v15 = java.util.concurrent.CompletableFuture.supplyAsync(
                    () -> assertThrows(SQLException.class, () -> run(migration, "V15__rejected_amount.sql")));
            assertTimeoutPreemptively(Duration.ofSeconds(5), () -> {
                while (jdbc.sql("SELECT count(*) FROM pg_locks WHERE NOT granted AND mode = 'AccessExclusiveLock' "
                        + "AND relation = 'mx_transaction'::regclass").query(Integer.class).single() == 0 && !v15.isDone()) {
                    Thread.sleep(20);
                }
            });
            assertFalse(v15.isDone(), "V15 must be waiting when the payment arrives");
            assertEquals(202, pay("2500").status());                          // the report is still open
            assertEquals("55P03", v15.join().getSQLState());
            migration.rollback();
            migration.setAutoCommit(true);
            report.rollback();
            report.setAutoCommit(true);
        }
    }
}
