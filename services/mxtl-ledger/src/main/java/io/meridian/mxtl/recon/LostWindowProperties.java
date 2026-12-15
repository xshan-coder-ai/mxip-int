package io.meridian.mxtl.recon;

import java.time.DayOfWeek;
import java.time.Duration;
import java.time.LocalDate;
import java.time.LocalTime;
import java.util.List;
import org.springframework.boot.context.properties.ConfigurationProperties;

/**
 * Lost settlement windows (CH-40 §4.2): NGB writes one file per business day by {@code deliverBy} on the next business
 * day ({@code zone}); a business day still without a reconciled file after that, or a sequence number still missing
 * {@code seqGrace} after a later file arrived, opens a LOST_WINDOW break. Calendar values are NGB placeholders (Q-058).
 *
 * @param enabled      the scheduled detector runs (tests call {@link LostWindowService#detect} directly)
 * @param businessDays NGB business days (fictional: Sunday to Thursday)
 * @param deliverBy    NGB's delivery deadline on the next business day (06:00)
 * @param zone         NGB's offset (+03:00)
 * @param from         first business day the register covers; empty = the earliest regular file's business date
 * @param seqGrace     how long a sequence gap may stay open after a later file arrived (2 h)
 * @param horizonDays  how far back days are checked (62)
 * @param holidays     NGB holidays (ISO dates, M10): never a business day, never a LOST_WINDOW break
 */
@ConfigurationProperties(prefix = "mxtl.lost-window")
public record LostWindowProperties(boolean enabled, List<DayOfWeek> businessDays, String deliverBy, String zone,
                                   String from, Duration seqGrace, int horizonDays, List<String> holidays) {

    LocalTime deliverByTime() {
        return deliverBy == null || deliverBy.isBlank() ? LocalTime.of(6, 0) : LocalTime.parse(deliverBy);
    }

    boolean isHoliday(LocalDate d) {
        return holidays != null && holidays.stream().map(String::trim).filter(h -> !h.isEmpty()).anyMatch(h -> LocalDate.parse(h).equals(d));
    }

    LocalDate fromDate() {
        return from == null || from.isBlank() ? null : LocalDate.parse(from);
    }
}
