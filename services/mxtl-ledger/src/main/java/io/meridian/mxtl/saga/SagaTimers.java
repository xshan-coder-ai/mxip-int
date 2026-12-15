package io.meridian.mxtl.saga;

import io.meridian.mxtl.service.SagaService;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/**
 * Saga timer job (D-CH45-1): each action is its own transaction over rows taken with SKIP LOCKED, so replicas
 * never act on the same saga and a crash costs one tick. Steps are idempotent; a re-drive carries the current
 * step_version (as D-021).
 */
@Component
public class SagaTimers {

    private static final Logger log = LoggerFactory.getLogger(SagaTimers.class);
    private final SagaService sagas;
    private final CprWindowService windows;

    public SagaTimers(SagaService sagas, CprWindowService windows) {
        this.sagas = sagas;
        this.windows = windows;
    }

    @Scheduled(fixedDelayString = "${mxtl.saga.timer-interval}", initialDelay = 10_000)
    public void tick() {
        try {
            CprWindowService.Tick w = windows.tick();             // first: pause/hold or resume/release (D-CH43-2)
            if (w.paused() + w.held() + w.resumed() + w.released() > 0) {
                log.info("cpr window: paused={} held={} resumed={} released={}", w.paused(), w.held(), w.resumed(), w.released());
            }
            int closed = sagas.closeExpiredQuotes();
            int cancelled = sagas.expirePendingPayments();
            int unknown = sagas.closeOpenAttemptsPastDeadline();
            int redriven = sagas.redriveDueSteps();
            int review = sagas.reviewAged();
            if (closed + cancelled + unknown + redriven + review > 0) {
                log.info("saga timers: closed={} cancelled={} cpr_unknown={} redriven={} manual_review={}",
                        closed, cancelled, unknown, redriven, review);
            }
        } catch (RuntimeException e) {
            log.error("saga timer tick failed; next tick retries", e);
        }
    }
}
