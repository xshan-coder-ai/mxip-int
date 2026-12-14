package io.meridian.mxtl.recon;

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

    public SettlementController(SettlementIngest ingest, ReconService recon) {
        this.ingest = ingest;
        this.recon = recon;
    }

    @GetMapping("/settlement-files/known")
    public ResponseEntity<byte[]> known(@RequestParam String name, @RequestParam long size,
                                        @RequestParam(required = false) String mtime) {
        return json(200, Json.object(Map.of("known", ingest.known(name, size, mtime))));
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

    @GetMapping("/recon/breaks")
    public ResponseEntity<byte[]> breaks() {
        return json(200, recon.breaksJson().getBytes());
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
