package io.meridian.mxtl.dr;

import java.time.Duration;
import java.time.LocalTime;
import org.springframework.boot.context.properties.ConfigurationProperties;

/**
 * DR lost-window register (CH-40 §6.3, TBL-CH40-07). Placeholders: the finality window is CH-35's; T+1 10:00 is the
 * CASE_STUDY reconciliation deadline.
 *
 * @param enabled        the scheduled matcher runs (tests call {@link DrRegisterService#match} directly)
 * @param finalityWindow an entry may be Absent only after accepted_at + this, with NGB's window report or letter
 * @param plausibleDays  a candidate record's booking date lies within [accepted date - 1, accepted date + this]
 * @param escalateAt     unmatched entries escalate at this time (+03:00) on the next NGB business day
 */
@ConfigurationProperties(prefix = "mxtl.dr")
public record DrProperties(boolean enabled, Duration finalityWindow, int plausibleDays, String escalateAt) {

    LocalTime escalateTime() {
        return escalateAt == null || escalateAt.isBlank() ? LocalTime.of(10, 0) : LocalTime.parse(escalateAt);
    }

    Duration finality() {
        return finalityWindow == null ? Duration.ofDays(2) : finalityWindow;
    }
}
