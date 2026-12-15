package io.meridian.mxtl.it;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.meridian.mxtl.config.MxtlProperties;
import io.meridian.mxtl.outbox.OutboxRelay;
import io.meridian.mxtl.repo.LedgerRepository;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.amqp.core.AmqpAdmin;
import org.springframework.amqp.core.BindingBuilder;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.core.Queue;
import org.springframework.amqp.core.TopicExchange;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.testcontainers.service.connection.ServiceConnection;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.postgresql.PostgreSQLContainer;
import org.testcontainers.rabbitmq.RabbitMQContainer;

/**
 * D-023 / CH-08 §8C outbox relay with batch confirms against a real RabbitMQ: one batch publishes the earliest
 * unpublished row of each aggregate, later rows follow in id order on later polls, an unroutable (returned) row stays
 * unpublished and blocks only its own aggregate (at-least-once, retried), and the per-row mode gives the same result.
 */
@Testcontainers
@SpringBootTest(properties = {
        "spring.flyway.enabled=true",
        "mxtl.outbox.poll-interval=1h",
        "mxtl.saga.timer-interval=1h",
        "mxtl.recon.interval=1h",
        "mxtl.lost-window.enabled=false",
        "mxtl.dr.enabled=false",
        "mxtl.outbox.batch-confirms=true"})
class OutboxBatchIT {

    @Container @ServiceConnection
    static PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:18-alpine");

    @Container @ServiceConnection
    static RabbitMQContainer rabbit = new RabbitMQContainer("rabbitmq:4-management-alpine");

    @Autowired OutboxRelay relay;
    @Autowired LedgerRepository repo;
    @Autowired RabbitTemplate template;
    @Autowired AmqpAdmin admin;
    @Autowired MxtlProperties props;
    @Autowired PlatformTransactionManager tm;
    @Autowired JdbcClient jdbc;

    @BeforeEach
    void broker() {
        TopicExchange x = new TopicExchange(props.outbox().exchange(), true, false);
        admin.declareExchange(x);
        Queue q = new Queue("it.outbox", true);
        admin.declareQueue(q);
        admin.declareBinding(BindingBuilder.bind(q).to(x).with("payment.#"));
    }

    private static String agg(String suffix) {
        return ("01KT00000000000000000000" + suffix).substring(0, 26);
    }

    private boolean published(long id) {
        return jdbc.sql("SELECT published_at IS NOT NULL FROM mx_outbox WHERE id = :id").param("id", id).query(Boolean.class).single();
    }

    private List<String> drainQueue() {
        List<String> ids = new ArrayList<>();
        Message m;
        while ((m = template.receive("it.outbox", 200)) != null) ids.add(m.getMessageProperties().getMessageId());
        return ids;
    }

    @Test
    void batchPublishesOneRowPerAggregateInOrderAndRetriesReturnedRows() {
        drainQueue();
        long a1 = repo.outbox(agg("A1"), "payment.received", "{\"n\":1}");
        long a2 = repo.outbox(agg("A1"), "payment.final", "{\"n\":2}");
        long a3 = repo.outbox(agg("A1"), "payment.final", "{\"n\":3}");
        long b1 = repo.outbox(agg("B1"), "payment.received", "{\"n\":1}");
        long d1 = repo.outbox(agg("D1"), "nowhere.unrouted", "{\"n\":1}");     // returned (mandatory): not confirmed
        long d2 = repo.outbox(agg("D1"), "payment.final", "{\"n\":2}");

        relay.relay();
        assertTrue(published(a1) && published(b1));
        assertTrue(!published(a2) && !published(a3));                           // waits for its aggregate's turn
        assertTrue(!published(d1) && !published(d2));                           // returned row blocks only D1
        relay.relay();
        assertTrue(published(a2) && !published(a3));
        relay.relay();
        assertTrue(published(a3));
        assertTrue(!published(d1) && !published(d2));
        List<String> got = drainQueue();
        assertEquals(List.of("outbox-" + a1, "outbox-" + b1, "outbox-" + a2, "outbox-" + a3),
                got.stream().filter(id -> !id.equals("outbox-" + d2)).toList());
        assertTrue(!got.contains("outbox-" + d2));

        // The route appears (operator fixes the binding): D1 drains in order.
        admin.declareBinding(BindingBuilder.bind(new Queue("it.outbox", true))
                .to(new TopicExchange(props.outbox().exchange(), true, false)).with("nowhere.#"));
        relay.relay();
        assertTrue(published(d1) && !published(d2));
        relay.relay();
        assertTrue(published(d2));
        assertEquals(List.of("outbox-" + d1, "outbox-" + d2), drainQueue());
        assertEquals(0, jdbc.sql("""
                SELECT count(*) FROM mx_outbox a JOIN mx_outbox b ON a.aggregate_id = b.aggregate_id AND a.id < b.id
                 WHERE a.published_at > b.published_at""").query(Integer.class).single());     // order per aggregate
    }

    @Test
    void perRowModeGivesTheSameResult() {
        MxtlProperties.Outbox o = props.outbox();
        MxtlProperties single = new MxtlProperties(props.accept(), props.idempotency(),
                new MxtlProperties.Outbox(o.exchange(), o.pollInterval(), o.batchSize(), o.confirmTimeout(), false),
                props.inquiry(), props.redrive(), props.dispatch(), props.webhooks(), props.saga(), props.recon());
        OutboxRelay perRow = new OutboxRelay(repo, template, single);
        TransactionTemplate tx = new TransactionTemplate(tm);
        drainQueue();
        long e1 = repo.outbox(agg("E1"), "payment.received", "{}");
        long e2 = repo.outbox(agg("E1"), "payment.final", "{}");
        long f1 = repo.outbox(agg("F1"), "payment.received", "{}");
        tx.executeWithoutResult(s -> perRow.relay());
        assertTrue(published(e1) && published(f1) && !published(e2));
        tx.executeWithoutResult(s -> perRow.relay());
        assertTrue(published(e2));
        List<String> got = drainQueue();
        assertNotNull(got);
        assertEquals(List.of("outbox-" + e1, "outbox-" + f1, "outbox-" + e2), got);
    }
}
