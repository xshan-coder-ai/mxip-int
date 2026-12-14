package io.meridian.mxtl.outbox;

import io.meridian.mxtl.config.MxtlProperties;
import io.meridian.mxtl.repo.LedgerRepository;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.TimeUnit;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.core.MessageBuilder;
import org.springframework.amqp.core.MessageDeliveryMode;
import org.springframework.amqp.rabbit.connection.CorrelationData;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Transactional;

/**
 * Outbox relay: the only publisher of payment.* events (CH-08 §8C, D-023). A row is marked
 * published only after the broker confirms it and did not return it as unroutable (mandatory).
 * Delivery is at-least-once; consumers dedupe through the ledger's claim fence.
 */
@Component
public class OutboxRelay {
    private static final Logger log = LoggerFactory.getLogger(OutboxRelay.class);
    private static final long MAINT_LOCK = 0x4D58_0002L;

    private final LedgerRepository repo;
    private final RabbitTemplate rabbit;
    private final MxtlProperties props;

    public OutboxRelay(LedgerRepository repo, RabbitTemplate rabbit, MxtlProperties props) {
        this.repo = repo;
        this.rabbit = rabbit;
        this.props = props;
    }

    @Scheduled(fixedDelayString = "${mxtl.outbox.poll-interval}")
    @Transactional
    public void relay() {
        List<LedgerRepository.OutboxRow> rows = repo.lockUnpublished(props.outbox().batchSize());
        if (rows.isEmpty()) return;
        List<Long> confirmed = new ArrayList<>(rows.size());
        for (LedgerRepository.OutboxRow row : rows) {
            Message msg = MessageBuilder.withBody(row.payload().getBytes(StandardCharsets.UTF_8))
                    .setContentType("application/json")
                    .setMessageId("outbox-" + row.id())
                    .setDeliveryMode(MessageDeliveryMode.PERSISTENT)
                    .build();
            CorrelationData cd = new CorrelationData(Long.toString(row.id()));
            rabbit.send(props.outbox().exchange(), row.routingKey(), msg, cd);
            try {
                CorrelationData.Confirm confirm = cd.getFuture().get(props.outbox().confirmTimeout().toMillis(),
                        TimeUnit.MILLISECONDS);
                if (confirm.ack() && cd.getReturned() == null) {
                    confirmed.add(row.id());
                } else {
                    log.warn("outbox row {} not confirmed (ack={}, returned={})", row.id(), confirm.ack(),
                            cd.getReturned() != null);
                    break;  // keep order: stop at the first failure, retry next poll
                }
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                break;
            } catch (Exception e) {
                log.warn("outbox row {} confirm timeout/failure: {}", row.id(), e.toString());
                break;
            }
        }
        repo.markPublished(confirmed);
    }

    /** Re-drive (D-021) and idempotency expiry; one replica at a time via an advisory lock. */
    @Scheduled(fixedDelay = 60_000, initialDelay = 30_000)
    @Transactional
    public void maintenance() {
        if (!repo.tryXactLock(MAINT_LOCK)) return;
        int redriven = repo.redriveStaleReceived(props.redrive().receivedOlderThan());
        int deadlined = repo.sweepStaleSubmitting(props.redrive().submittingDeadline(), props.inquiry().firstDelay());
        if (deadlined > 0) log.warn("moved {} SUBMITTING payments past the dispatch deadline to UNKNOWN", deadlined);
        int expired = repo.deleteExpiredIdempotency(props.idempotency().retention(), props.idempotency().cleanupBatch());
        if (redriven > 0) log.warn("re-drove {} RECEIVED payments", redriven);
        if (expired > 0) log.info("expired {} idempotency records", expired);
    }
}
