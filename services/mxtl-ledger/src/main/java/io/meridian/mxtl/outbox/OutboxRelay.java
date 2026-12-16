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
 * published only after the broker confirms it and did not return it as unroutable (mandatory). Confirms are awaited
 * per batch (M12) or, with {@code mxtl.outbox.batch-confirms=false}, one row at a time.
 * Delivery is at-least-once; consumers dedupe through the ledger's claim fence.
 */
@Component
public class OutboxRelay {
    private static final Logger log = LoggerFactory.getLogger(OutboxRelay.class);
    private static final long MAINT_LOCK = 0x4D58_0002L;

    private final LedgerRepository repo;
    private final RabbitTemplate rabbit;
    private final MxtlProperties props;
    private final io.meridian.mxtl.service.DispatchPathMetrics metrics;     // null in hand-built test relays

    public OutboxRelay(LedgerRepository repo, RabbitTemplate rabbit, MxtlProperties props) {
        this(repo, rabbit, props, null);
    }

    @org.springframework.beans.factory.annotation.Autowired
    public OutboxRelay(LedgerRepository repo, RabbitTemplate rabbit, MxtlProperties props,
                       io.meridian.mxtl.service.DispatchPathMetrics metrics) {
        this.repo = repo;
        this.rabbit = rabbit;
        this.props = props;
        this.metrics = metrics;
    }

    @Scheduled(fixedDelayString = "${mxtl.outbox.poll-interval}")
    @Transactional
    public void relay() {
        List<LedgerRepository.OutboxRow> rows = repo.lockUnpublished(props.outbox().batchSize());
        if (rows.isEmpty()) return;
        if (props.outbox().batchConfirms()) {
            repo.markPublished(publishBatch(rows));
            return;
        }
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

    /**
     * Batch confirms (M12): every row of the batch is sent, then all confirms are awaited against one deadline. Each
     * row is the earliest unpublished row of its aggregate (lockUnpublished), so rows are independent: an acked and
     * routed row is marked published, a nacked, returned or late one stays unpublished and is sent again next poll
     * (at-least-once; consumers dedupe by message id and the claim fence, D-021), and no later row of its aggregate
     * can overtake it.
     */
    List<Long> publishBatch(List<LedgerRepository.OutboxRow> rows) {
        record Sent(long id, CorrelationData cd) {}
        List<Sent> sent = new ArrayList<>(rows.size());
        for (LedgerRepository.OutboxRow row : rows) {
            CorrelationData cd = new CorrelationData(Long.toString(row.id()));
            try {
                rabbit.send(props.outbox().exchange(), row.routingKey(), message(row), cd);
                sent.add(new Sent(row.id(), cd));
            } catch (RuntimeException e) {
                log.warn("outbox row {} not sent: {}", row.id(), e.toString());
            }
        }
        long deadline = System.nanoTime() + props.outbox().confirmTimeout().toNanos();
        List<Long> confirmed = new ArrayList<>(sent.size());
        for (Sent s : sent) {
            try {
                long left = Math.max(1, deadline - System.nanoTime());
                CorrelationData.Confirm confirm = s.cd().getFuture().get(left, TimeUnit.NANOSECONDS);
                if (confirm.ack() && s.cd().getReturned() == null) {
                    confirmed.add(s.id());
                } else {
                    log.warn("outbox row {} not confirmed (ack={}, returned={})", s.id(), confirm.ack(), s.cd().getReturned() != null);
                }
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                break;
            } catch (Exception e) {
                log.warn("outbox row {} confirm timeout/failure: {}", s.id(), e.toString());
            }
        }
        return confirmed;
    }

    private static Message message(LedgerRepository.OutboxRow row) {
        return MessageBuilder.withBody(row.payload().getBytes(StandardCharsets.UTF_8))
                .setContentType("application/json")
                .setMessageId("outbox-" + row.id())
                .setDeliveryMode(MessageDeliveryMode.PERSISTENT)
                .build();
    }

    private static final long QUICK_LOCK = 0x4D58_0021L;
    private final java.time.Instant started = java.time.Instant.now();

    @org.springframework.beans.factory.annotation.Value("${mxtl.redrive.quick-startup:true}")
    private boolean startupShortcut = true;

    /**
     * Quick re-drive (M21): replaces dispatch triggers lost while MXTL was down (MI acks a failed claim), first right
     * after start, then every 10 s; one replica at a time. D-021's 15-min re-drive below stays the backstop.
     */
    @Scheduled(fixedDelayString = "${mxtl.redrive.quick-interval-ms:10000}", initialDelayString = "${mxtl.redrive.quick-initial-ms:5000}")
    @Transactional
    public void quickRedrive() {
        java.time.Duration stale = props.redrive().triggerStale();
        if (stale == null || stale.isZero() || !repo.tryXactLock(QUICK_LOCK)) return;
        // Right after start, any trigger created before this process started may have been consumed (and dropped)
        // while MXTL was down: treat triggers older than the uptime as stale, so recovery does not wait the full window.
        java.time.Duration up = java.time.Duration.between(started, java.time.Instant.now());
        if (startupShortcut && up.compareTo(stale) < 0) stale = up.isNegative() || up.isZero() ? java.time.Duration.ofSeconds(1) : up;
        int n = repo.redriveLostTriggers(stale, props.dispatch().maxNotSentRetries(), 500);
        if (n > 0) log.warn("re-triggered {} RECEIVED payments whose dispatch trigger was lost", n);
        if (metrics != null) metrics.redrivenPayments(n);
        int hooks = repo.redriveLostWebhooks(stale, 500);
        if (hooks > 0) log.warn("re-triggered {} PENDING webhook deliveries whose trigger was lost", hooks);
        if (metrics != null) metrics.redrivenWebhooks(hooks);
        int max = props.dispatch().maxInFlight();
        if (max > 0) {                       // slots freed without an outcome (stale claims, deadline sweep): refill
            java.time.Duration w = props.dispatch().inFlightWindow() == null ? java.time.Duration.ofSeconds(30) : props.dispatch().inFlightWindow();
            int pumped = repo.pumpGate(max - repo.countSubmittingSince(w));
            if (pumped > 0) log.info("dispatch gate: triggered {} waiting payments", pumped);
            if (metrics != null) metrics.gatePumped(pumped);
        }
    }

    /** Re-drive (D-021) and idempotency expiry; one replica at a time via an advisory lock. */
    @Scheduled(fixedDelay = 60_000, initialDelay = 30_000)
    @Transactional
    public void maintenance() {
        if (!repo.tryXactLock(MAINT_LOCK)) return;
        // sweep (row locks) before the re-drive (trigger lock, M26): recordOutcome takes a row lock, then the trigger
        // lock, so the opposite order here could deadlock with an outcome for a claim past the deadline
        int deadlined = repo.sweepStaleSubmitting(props.redrive().submittingDeadline(), props.inquiry().firstDelay());
        int redriven = repo.redriveStaleReceived(props.redrive().receivedOlderThan());
        if (deadlined > 0) log.warn("moved {} SUBMITTING payments past the dispatch deadline to UNKNOWN", deadlined);
        int expired = repo.deleteExpiredIdempotency(props.idempotency().retention(), props.idempotency().cleanupBatch());
        if (redriven > 0) log.warn("re-drove {} RECEIVED payments", redriven);
        if (expired > 0) log.info("expired {} idempotency records", expired);
    }
}
