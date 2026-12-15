package io.meridian.mxtl.recon;

import io.meridian.mxtl.approval.ApprovalVerifier;
import io.meridian.mxtl.domain.Json;
import io.meridian.mxtl.web.Problems;
import java.util.LinkedHashMap;
import java.util.Map;
import org.springframework.http.HttpHeaders;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

/**
 * Settlement files (D-CH40-1). MI's SettlementFileTask asks whether a listed file is known, then posts the raw
 * bytes with the marker; MXTL decides. 201 staged, 200 duplicate, 202 held or quarantined (alert), 422 checksum
 * mismatch (MI retries on the next poll). The same API is the four-eyes manual upload path.
 */
@RestController
@RequestMapping("/v1")
public class SettlementController {

    private final SettlementIngest ingest;
    private final ReconService recon;
    private final SettlementPullMetrics pullMetrics;
    private final ApprovalVerifier approvals;

    public SettlementController(SettlementIngest ingest, ReconService recon, SettlementPullMetrics pullMetrics,
                                ApprovalVerifier approvals) {
        this.approvals = approvals;
        this.pullMetrics = pullMetrics;
        this.ingest = ingest;
        this.recon = recon;
    }

    @GetMapping("/settlement-files/known")
    public ResponseEntity<byte[]> known(@RequestParam String name, @RequestParam long size,
                                        @RequestParam(required = false) String mtime) {
        return json(200, Json.object(Map.of("known", ingest.known(name, size, mtime))));
    }

    /**
     * MI posts the File connector's listFiles answer (any shape: every object with a "name" counts). Returns the
     * next data file not yet seen (name, size, mtime; quarantined included) whose .sha256 marker is listed too,
     * or 204. MXTL owns the file register, so MI never decides what is new.
     */
    /**
     * The settlement poll slot: MI's task fires on a short fixed trigger and asks here first, passing its
     * environment's minimum interval (system property {@code ngb.sftp.poll.seconds}). 200: this run lists NGB's
     * folder; 204: not due yet, or another MI node took the slot. One UPDATE decides, so nodes never race.
     */
    @PostMapping("/settlement-files/poll-slot")
    public ResponseEntity<byte[]> pollSlot(@RequestParam("min_seconds") int minSeconds) {
        if (minSeconds < 1 || minSeconds > 86_400) return Problems.of(400, "validation", "min_seconds 1..86400", null);
        if (!recon.takePollSlot(minSeconds)) return ResponseEntity.noContent().build();
        return ResponseEntity.ok().header(HttpHeaders.CONTENT_TYPE, "application/json")
                .body(Json.object(Map.of("due", true)));
    }

    public record Revalidation(String operator) {}

    /**
     * Four-eyes revalidation of a QUARANTINED file (CH-40 §4.3, T40-24): its stored bytes are validated again (never
     * re-uploaded). 201 staged, 202 held (sequence gap), 422 still-quarantined with the new reason, 409 not
     * quarantined. The approver is the X-MX-Approval token's subject (action file.revalidate, target the file id).
     */
    @PostMapping(path = "/settlement-files/{id}/revalidate", consumes = "application/json")
    public ResponseEntity<byte[]> revalidate(@org.springframework.web.bind.annotation.PathVariable long id,
                                             @RequestHeader(value = ApprovalVerifier.HEADER, required = false) String token,
                                             @RequestHeader(value = ApprovalVerifier.OPERATOR_HEADER, required = false) String op,
                                             @RequestBody(required = false) Revalidation b) {
        String operator = approvals.verifyOperator(op, "file.revalidate", String.valueOf(id)).subject();
        ApprovalVerifier.Approval a = approvals.verify(token, "file.revalidate", String.valueOf(id), operator);
        SettlementIngest.Result r = ingest.revalidate(id, operator, a.subject(), a.jti());
        if (r.status() >= 400) return Problems.of(r.status(), r.outcome(), r.reason(), null);
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("file_id", id);
        body.put("outcome", r.outcome());
        return json(r.status(), Json.object(body));
    }

    public record PullFault(String errorCode, String phase) {}

    /** MI's SettlementFetchFaultSeq reports each fault here (alert-ready metric; 700110 = connector pool exhausted). */
    @PostMapping(path = "/settlement-files/pull-faults", consumes = "application/json")
    public ResponseEntity<byte[]> pullFault(@RequestBody PullFault f) {
        pullMetrics.fault(f.errorCode(), f.phase());
        return ResponseEntity.noContent().build();
    }

    @PostMapping(path = "/settlement-files/next", consumes = "application/json")
    public ResponseEntity<byte[]> next(@RequestBody Map<String, Object> listing) {
        pullMetrics.listed();                                  // MI listed NGB's folder: the fault streak ends
        java.util.List<Map<?, ?>> entries = new java.util.ArrayList<>();
        collect(listing, entries);
        java.util.Set<String> names = new java.util.HashSet<>();
        for (Map<?, ?> e : entries) names.add(String.valueOf(e.get("name")));
        java.util.TreeMap<String, Map<?, ?>> candidates = new java.util.TreeMap<>();
        for (Map<?, ?> e : entries) {
            String name = String.valueOf(e.get("name"));
            if (!name.matches("^NGB_MX_SETTLE_[A-Za-z0-9_]+\\.csv$") || !names.contains(name + ".sha256")) continue;
            String mtime = e.get("lastModifiedTime") == null ? null : String.valueOf(e.get("lastModifiedTime"));
            if (!ingest.knownByNameAndMtime(name, mtime)) candidates.put(name, e);   // content dedupe is by hash
        }
        if (candidates.isEmpty()) return ResponseEntity.noContent().build();
        Map<?, ?> e = candidates.firstEntry().getValue();
        String name = String.valueOf(e.get("name"));
        String path = e.get("path") == null ? name : String.valueOf(e.get("path"));
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("name", name);
        m.put("path", path);
        m.put("marker_path", path + ".sha256");
        m.put("size", e.get("size") instanceof Number n ? n.longValue() : null);
        m.put("mtime", e.get("lastModifiedTime") == null ? null : String.valueOf(e.get("lastModifiedTime")));
        m.put("pending", candidates.size());
        return json(200, Json.object(m));
    }

    private static void collect(Object node, java.util.List<Map<?, ?>> out) {
        if (node instanceof Map<?, ?> map) {
            if (map.get("name") instanceof String) out.add(map);
            for (Object v : map.values()) collect(v, out);
        } else if (node instanceof java.util.List<?> list) {
            for (Object v : list) collect(v, out);
        }
    }

    @PostMapping(path = "/settlement-files", consumes = {"application/octet-stream", "text/plain"})
    public ResponseEntity<byte[]> upload(@RequestBody byte[] raw, @RequestHeader("X-File-Name") String name,
                                         @RequestHeader(name = "X-File-Mtime", required = false) String mtime,
                                         @RequestHeader("X-File-Marker") String marker) {
        if (raw.length > 50 * 1024 * 1024) return Problems.of(413, "file-too-large", "settlement file over 50 MiB", null);
        SettlementIngest.Result r = ingest.ingest(raw, name, mtime, marker);
        if (r.status() == 422) return Problems.of(422, r.outcome(), r.reason(), null);
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("file_id", r.fileId());
        m.put("outcome", r.outcome());
        m.put("reason", r.reason());
        return json(r.status(), Json.object(m));
    }

    @GetMapping("/settlement-files")
    public ResponseEntity<byte[]> files() {
        return json(200, recon.filesJson().getBytes());
    }

    /** Operator trigger (the scheduled job runs every mxtl.recon.interval). */
    @PostMapping("/recon/run")
    public ResponseEntity<byte[]> run() {
        recon.run();
        return ResponseEntity.noContent().build();
    }

    private static ResponseEntity<byte[]> json(int status, byte[] body) {
        return ResponseEntity.status(status).header(HttpHeaders.CONTENT_TYPE, "application/json").body(body);
    }
}
