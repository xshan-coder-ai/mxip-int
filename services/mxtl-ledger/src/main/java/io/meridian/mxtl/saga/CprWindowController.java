package io.meridian.mxtl.saga;

import io.meridian.mxtl.approval.ApprovalVerifier;
import io.meridian.mxtl.web.Problems;
import java.nio.charset.StandardCharsets;
import java.time.OffsetDateTime;
import java.time.format.DateTimeParseException;
import org.springframework.http.HttpHeaders;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RestController;

/**
 * CPR window calendar (D-CH43-2): added four-eyes (target "calendar"), cancelled or shortened four-eyes (target the
 * window id). Test-permit calls (Q-065 (3), M14): MI's probe task leases a request and reports the result.
 */
@RestController
public class CprWindowController {

    private final CprWindowService windows;
    private final ApprovalVerifier approvals;

    public CprWindowController(CprWindowService windows, ApprovalVerifier approvals) {
        this.windows = windows;
        this.approvals = approvals;
    }

    public record Window(String startsAt, String endsAt, String reason, String operator, String approver) {}

    @GetMapping("/v1/cpr/windows")
    public ResponseEntity<byte[]> list() {
        return json(200, windows.list());
    }

    @PostMapping("/v1/cpr/windows")
    public ResponseEntity<byte[]> add(@RequestHeader(value = ApprovalVerifier.OPERATOR_HEADER, required = false) String op,
                                      @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token,
                                      @RequestBody Window b) {
        String operator = approvals.verifyOperator(op, "cpr.window", "calendar").subject();
        String approver = approvals.verify(token, "cpr.window", "calendar", operator).subject();
        OffsetDateTime s, e;
        try {
            s = OffsetDateTime.parse(b.startsAt());
            e = OffsetDateTime.parse(b.endsAt());
        } catch (DateTimeParseException | NullPointerException ex) {
            return Problems.of(422, "validation", "starts_at and ends_at: RFC 3339 with offset", null);
        }
        CprWindowService.Result r = windows.add(s, e, b.reason(), operator, approver);
        return r.status() == 201 ? json(201, r.json()) : Problems.of(r.status(), r.problem(), r.detail(), null);
    }

    public record Change(String endsAt, String reason, String operator, String approver) {}

    @PostMapping("/v1/cpr/windows/{id}/cancel")
    public ResponseEntity<byte[]> cancel(@PathVariable long id,
                                         @RequestHeader(value = ApprovalVerifier.OPERATOR_HEADER, required = false) String op,
                                         @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token,
                                         @RequestBody Change b) {
        return change(id, "CANCEL", op, token, b);
    }

    @PostMapping("/v1/cpr/windows/{id}/shorten")
    public ResponseEntity<byte[]> shorten(@PathVariable long id,
                                          @RequestHeader(value = ApprovalVerifier.OPERATOR_HEADER, required = false) String op,
                                          @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token,
                                          @RequestBody Change b) {
        return change(id, "SHORTEN", op, token, b);
    }

    private ResponseEntity<byte[]> change(long id, String kind, String op, String token, Change b) {
        String target = Long.toString(id);
        String operator = approvals.verifyOperator(op, "cpr.window", target).subject();
        String approver = approvals.verify(token, "cpr.window", target, operator).subject();
        OffsetDateTime e = null;
        if ("SHORTEN".equals(kind)) {
            try {
                e = OffsetDateTime.parse(b.endsAt());
            } catch (DateTimeParseException | NullPointerException ex) {
                return Problems.of(422, "validation", "ends_at: RFC 3339 with offset", null);
            }
        }
        CprWindowService.Result r = windows.change(id, kind, e, b.reason(), operator, approver);
        return r.status() == 200 ? json(200, r.json()) : Problems.of(r.status(), r.problem(), r.detail(), null);
    }

    public record ProbeResult(Boolean ok, String detail) {}

    @PostMapping("/v1/cpr/probes/lease")
    public ResponseEntity<byte[]> lease() {
        return windows.leaseProbe()
                .map(p -> json(200, "{\"probe_id\":" + p.probeId() + ",\"permit_id\":\"" + p.permitId() + "\"}"))
                .orElseGet(() -> json(200, "{\"probe_id\":null}"));
    }

    @PostMapping("/v1/cpr/probes/{id}/result")
    public ResponseEntity<byte[]> result(@PathVariable long id, @RequestBody ProbeResult b) {
        if (b == null || b.ok() == null) return Problems.of(422, "validation", "ok required", null);
        int s = windows.probeResult(id, b.ok(), b.detail());
        return s == 204 ? ResponseEntity.noContent().build() : Problems.of(s, s == 404 ? "not-found" : "already-completed", null, null);
    }

    private static ResponseEntity<byte[]> json(int status, String body) {
        return ResponseEntity.status(status).header(HttpHeaders.CONTENT_TYPE, "application/json")
                .body(body.getBytes(StandardCharsets.UTF_8));
    }
}
