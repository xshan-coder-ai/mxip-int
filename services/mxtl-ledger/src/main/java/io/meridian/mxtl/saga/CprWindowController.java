package io.meridian.mxtl.saga;

import io.meridian.mxtl.approval.ApprovalVerifier;
import io.meridian.mxtl.web.Problems;
import java.nio.charset.StandardCharsets;
import java.time.OffsetDateTime;
import java.time.format.DateTimeParseException;
import org.springframework.http.HttpHeaders;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RestController;

/** CPR window calendar (D-CH43-2): read by the Permit Fees flow; changed four-eyes (target "calendar"). */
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

    private static ResponseEntity<byte[]> json(int status, String body) {
        return ResponseEntity.status(status).header(HttpHeaders.CONTENT_TYPE, "application/json")
                .body(body.getBytes(StandardCharsets.UTF_8));
    }
}
