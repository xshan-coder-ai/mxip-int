package io.meridian.mxtl.recon;

import io.meridian.mxtl.config.MxtlProperties;
import io.meridian.mxtl.repo.LedgerRepository;
import java.math.BigDecimal;
import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.LocalDate;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.HexFormat;
import java.util.List;
import java.util.Locale;
import java.util.Optional;
import java.util.Set;
import java.util.regex.Pattern;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * POST /v1/settlement-files (D-CH40-1): MI pulls at least once; MXTL accepts a file exactly once, whole or
 * not at all, in one transaction: marker, hash dedupe, strict UTF-8, header/detail/trailer checks, NGB file ID,
 * sequence (gap = HELD), records staged with outcome NULL. Any failed check quarantines the file, no records.
 * Layout: TBL-CH40-03 (fictional NGB, Q-058).
 */
@Service
public class SettlementIngest {

    private static final Pattern AMOUNT = Pattern.compile("^[0-9]+(\\.[0-9]+)?$");
    private static final Pattern E2E = Pattern.compile("^MXE[0-9A-HJKMNP-TV-Z]{26}$");
    private static final Pattern REF = Pattern.compile("^[A-Z0-9-]{4,40}$");

    private final JdbcClient jdbc;
    private final LedgerRepository ledger;
    private final MxtlProperties props;

    public SettlementIngest(JdbcClient jdbc, LedgerRepository ledger, MxtlProperties props) {
        this.jdbc = jdbc;
        this.ledger = ledger;
        this.props = props;
    }

    public record Result(int status, String outcome, Long fileId, String reason) {}

    record Rec(int recNo, String type, String e2e, String ngbRef, String origRef, long minor, String currency,
               String debit, String creditor, LocalDate booking, LocalDate value) {}

    static final class Invalid extends Exception {
        Invalid(String m) { super(m, null, false, false); }
    }

    public boolean known(String name, long size, String mtime) {
        return jdbc.sql("SELECT EXISTS (SELECT 1 FROM mx_settlement_file WHERE name = :n AND size_bytes = :s AND mtime IS NOT DISTINCT FROM :m)")
                .param("n", name).param("s", size).param("m", mtime).query(Boolean.class).single();
    }

    public boolean knownByNameAndMtime(String name, String mtime) {
        return jdbc.sql("SELECT EXISTS (SELECT 1 FROM mx_settlement_file WHERE name = :n AND mtime IS NOT DISTINCT FROM :m)")
                .param("n", name).param("m", mtime).query(Boolean.class).single();
    }

    @Transactional
    public Result ingest(byte[] raw, String name, String mtime, String marker) {
        byte[] hash = sha256(raw);
        String hex = HexFormat.of().formatHex(hash);
        String markerHex = marker == null ? "" : marker.trim().split("\\s+")[0].toLowerCase(Locale.ROOT);
        if (!hex.equals(markerHex)) return new Result(422, "checksum-mismatch", null, "marker does not match the data"); // partial transfer
        Long dup = jdbc.sql("SELECT file_id FROM mx_settlement_file WHERE sha256 = :h").param("h", hash)
                .query(Long.class).optional().orElse(null);
        if (dup != null) return new Result(200, "duplicate", dup, null);
        Parsed parsed;
        try {
            parsed = parse(raw);
        } catch (Invalid | RuntimeException e) {       // parse and validation only; nothing is written yet
            return quarantine(raw, hash, name, mtime, e.getMessage() == null ? e.toString() : e.getMessage());
        }
        String refusal = refusal(parsed, null);
        if (refusal != null) return quarantine(raw, hash, name, mtime, refusal);
        Long fileId = jdbc.sql("""
                INSERT INTO mx_settlement_file (sha256, name, size_bytes, mtime, raw, status)
                VALUES (:h, :n, :sz, :m, :raw, 'HELD') RETURNING file_id""")
                .param("h", hash).param("n", name).param("sz", (long) raw.length).param("m", mtime).param("raw", raw)
                .query(Long.class).single();
        String status = stage(fileId, parsed);
        return new Result("STAGED".equals(status) ? 201 : 202, status.toLowerCase(Locale.ROOT), fileId, null);
    }

    /**
     * Four-eyes revalidation of a quarantined file (CH-40 §4.3, T40-24): its stored bytes are validated again, never
     * re-uploaded; on success the same row is staged once (no duplicate), otherwise it stays quarantined with the
     * new reason. Every attempt is recorded. The approver is authenticated by the caller (ApprovalVerifier).
     */
    @Transactional
    public Result revalidate(long fileId, String operator, String approver, String approvalJti) {
        if (operator == null || operator.isBlank() || approver == null || approver.equals(operator)) {
            return new Result(422, "four-eyes", fileId, "operator and approver must differ");
        }
        Optional<byte[]> raw = jdbc.sql("SELECT raw FROM mx_settlement_file WHERE file_id = :f AND status = 'QUARANTINED' FOR UPDATE")
                .param("f", fileId).query(byte[].class).optional();
        if (raw.isEmpty()) return new Result(409, "not-quarantined", fileId, "only a QUARANTINED file is revalidated");
        String reason;
        String outcome;
        Parsed parsed = null;
        try {
            parsed = parse(raw.get());
            reason = refusal(parsed, fileId);
        } catch (Invalid | RuntimeException e) {
            reason = e.getMessage() == null ? e.toString() : e.getMessage();
        }
        if (reason != null) {
            jdbc.sql("UPDATE mx_settlement_file SET reason = :r WHERE file_id = :f").param("r", reason).param("f", fileId).update();
            outcome = "STILL_QUARANTINED";
        } else {
            outcome = stage(fileId, parsed);
        }
        jdbc.sql("""
                INSERT INTO mx_file_revalidation (file_id, operator, approver, approval_jti, outcome, reason)
                VALUES (:f, :o, :a, :j, :out, :r)""")
                .param("f", fileId).param("o", operator).param("a", approver).param("j", approvalJti)
                .param("out", outcome).param("r", reason).update();
        return switch (outcome) {
            case "STAGED" -> new Result(201, "staged", fileId, null);
            case "HELD" -> new Result(202, "held", fileId, null);
            default -> new Result(422, "still-quarantined", fileId, reason);
        };
    }

    /** Checks that need the register: NGB file ID reuse, and a correction's original (CH-40 §4.3). */
    private String refusal(Parsed p, Long self) {
        boolean idSeen = jdbc.sql("""
                SELECT EXISTS (SELECT 1 FROM mx_settlement_file WHERE ngb_file_id = :i AND status <> 'QUARANTINED'
                                 AND file_id IS DISTINCT FROM CAST(:self AS bigint))""")
                .param("i", p.ngbFileId()).param("self", self).query(Boolean.class).single();
        if (idSeen) return "same NGB file ID, other bytes";
        if (p.replaces() == null) {            // T40-24: one regular file per (business year, sequence), staged once
            String used = jdbc.sql("""
                    SELECT ngb_file_id FROM mx_settlement_file
                     WHERE replaces IS NULL AND status <> 'QUARANTINED' AND file_seq = :s
                       AND EXTRACT(YEAR FROM business_date) = :y AND file_id IS DISTINCT FROM CAST(:self AS bigint)""")
                    .param("s", p.seq()).param("y", p.businessDate().getYear()).param("self", self)
                    .query(String.class).optional().orElse(null);
            if (used != null) return "sequence " + p.seq() + " of " + p.businessDate().getYear() + " already used by " + used;
        }
        if (p.replaces() != null) {
            String original = jdbc.sql("""
                    SELECT status FROM mx_settlement_file WHERE ngb_file_id = :r AND status <> 'QUARANTINED'""")
                    .param("r", p.replaces()).query(String.class).optional().orElse(null);
            if (original == null) return "correction of an unknown file " + p.replaces();
            if ("HELD".equals(original)) return "correction of a file still held " + p.replaces();
            boolean corrected = jdbc.sql("""
                    SELECT EXISTS (SELECT 1 FROM mx_settlement_file WHERE replaces = :r AND status <> 'QUARANTINED'
                                     AND file_id IS DISTINCT FROM CAST(:self AS bigint))""")
                    .param("r", p.replaces()).param("self", self).query(Boolean.class).single();
            if (corrected) return "a correction of " + p.replaces() + " was already accepted";
        }
        return null;
    }

    /**
     * Writes the parsed header and records onto the file row. A correction is staged after its original (reconciled
     * only once the original is DONE) and stands outside the sequence; a regular file is STAGED when contiguous, else HELD (gap, CH-10 §9A).
     */
    private String stage(long fileId, Parsed parsed) {
        String status;
        if (parsed.replaces() != null) {
            status = "STAGED";
        } else {
            // The sequence restarts at 1 each business year (T40-24): contiguity is checked within the year.
            int year = parsed.businessDate().getYear();
            Integer last = jdbc.sql("""
                    SELECT max(file_seq) FROM mx_settlement_file
                     WHERE status IN ('STAGED','DONE') AND replaces IS NULL AND EXTRACT(YEAR FROM business_date) = :y""")
                    .param("y", year).query(Integer.class).optional().orElse(null);
            boolean anyRegular = jdbc.sql("""
                    SELECT EXISTS (SELECT 1 FROM mx_settlement_file WHERE status IN ('STAGED','DONE') AND replaces IS NULL)""")
                    .query(Boolean.class).single();
            boolean contiguous = last == null ? (parsed.seq() == 1 || !anyRegular) : parsed.seq() == last + 1;
            status = contiguous ? "STAGED" : "HELD";
        }
        jdbc.sql("""
                UPDATE mx_settlement_file
                   SET ngb_file_id = :id, business_date = :bd, file_seq = :seq, ngb_created_at = :cr, replaces = :rp,
                       status = :st, reason = NULL
                 WHERE file_id = :f""")
                .param("id", parsed.ngbFileId()).param("bd", parsed.businessDate()).param("seq", parsed.seq())
                .param("cr", parsed.created()).param("rp", parsed.replaces()).param("st", status).param("f", fileId)
                .update();
        for (Rec r : parsed.recs()) {
            jdbc.sql("""
                    INSERT INTO mx_settlement_record (file_id, rec_no, rec_type, e2e_id, ngb_ref, orig_ngb_ref,
                           amount_minor, currency, debit_account, creditor_account, booking_date, value_date)
                    VALUES (:f, :n, :t, :e, :r, :o, :a, :c, :d, :cr, :b, :v)""")
                    .param("f", fileId).param("n", r.recNo()).param("t", r.type()).param("e", r.e2e())
                    .param("r", r.ngbRef()).param("o", r.origRef()).param("a", r.minor()).param("c", r.currency())
                    .param("d", r.debit()).param("cr", r.creditor()).param("b", r.booking()).param("v", r.value())
                    .update();
        }
        if ("STAGED".equals(status) && parsed.replaces() == null) promoteHeld(parsed.businessDate().getYear(), parsed.seq());
        return status;
    }

    /** Strict TBL-CH40-03 parse: UTF-8, header (field 9 = replaces), 12-field details, trailer counts and sums. */
    Parsed parse(byte[] raw) throws Invalid {
        String text;
        try {
            text = StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
                    .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(raw)).toString();
        } catch (CharacterCodingException e) {
            throw new Invalid("invalid UTF-8");
        }
        List<String> lines = new ArrayList<>();
        for (String l : text.split("\n", -1)) {
            String t = l.endsWith("\r") ? l.substring(0, l.length() - 1) : l;
            if (!t.isEmpty()) lines.add(t);
        }
        if (lines.size() < 2) throw new Invalid("no header or trailer");
        String[] h = fields(lines.getFirst());
        String[] t = fields(lines.getLast());
        if (!"H".equals(h[0]) || h.length < 8) throw new Invalid("header missing");
        if (!"T".equals(t[0]) || t.length < 6) throw new Invalid("trailer missing");
        if (!props.recon().sender().equals(h[1]) || !"MX".equals(h[2])) throw new Invalid("sender");
        if (!props.recon().versions().contains(h[7])) throw new Invalid("unknown file version " + h[7]);
        String ngbFileId = h[3];
        LocalDate businessDate = LocalDate.parse(h[4]);
        int seq = Integer.parseInt(h[5]);
        OffsetDateTime created = OffsetDateTime.parse(h[6]);
        String replaces = h.length > 8 && !h[8].isBlank() ? h[8] : null;
        if (replaces != null && (replaces.equals(ngbFileId) || replaces.length() > 64)) throw new Invalid("replaces");

        List<Rec> recs = new ArrayList<>();
        Set<String> keys = new HashSet<>();
        long postCount = 0, postSum = 0, revCount = 0, revSum = 0;
        for (int i = 1; i < lines.size() - 1; i++) {
            String[] d = fields(lines.get(i));
            if (d.length != 12 || !"D".equals(d[0])) throw new Invalid("detail " + i + ": 12 fields expected");
            String type = d[2];
            if (!type.equals("POST") && !type.equals("REV")) throw new Invalid("detail " + i + ": type");
            if (!E2E.matcher(d[3]).matches()) throw new Invalid("detail " + i + ": e2e_id");
            if (!REF.matcher(d[4]).matches()) throw new Invalid("detail " + i + ": ngb_ref");
            if (type.equals("REV") && !REF.matcher(d[5]).matches()) throw new Invalid("detail " + i + ": REV without orig_ngb_ref");
            long minor = minor(d[6], d[7], i);
            Rec r = new Rec(Integer.parseInt(d[1]), type, d[3], d[4], d[5].isEmpty() ? null : d[5], minor, d[7],
                    d[8], d[9], LocalDate.parse(d[10]), LocalDate.parse(d[11]));
            if (!keys.add(r.e2e() + "|" + r.ngbRef() + "|" + r.type())) throw new Invalid("detail " + i + ": duplicate key");
            if (type.equals("POST")) { postCount++; postSum += minor; } else { revCount++; revSum += minor; }
            recs.add(r);
        }
        String trailerCurrency = recs.isEmpty() ? "IQD" : recs.getFirst().currency();
        if (Integer.parseInt(t[1]) != recs.size()) throw new Invalid("trailer count");
        if (Long.parseLong(t[2]) != postCount || minor(t[3], trailerCurrency, -1) != postSum
                || Long.parseLong(t[4]) != revCount || minor(t[5], trailerCurrency, -1) != revSum) {
            throw new Invalid("trailer totals");
        }
        return new Parsed(ngbFileId, businessDate, seq, created, replaces, recs);
    }

    record Parsed(String ngbFileId, LocalDate businessDate, int seq, OffsetDateTime created, String replaces, List<Rec> recs) {}

    /** Promotes HELD files of the same business year that became contiguous after `seq` was staged. */
    private void promoteHeld(int year, int seq) {
        int next = seq + 1;
        while (jdbc.sql("""
                UPDATE mx_settlement_file SET status = 'STAGED'
                 WHERE status = 'HELD' AND file_seq = :s AND EXTRACT(YEAR FROM business_date) = :y""")
                .param("s", next).param("y", year).update() > 0) {
            next++;
        }
    }

    private Result quarantine(byte[] raw, byte[] hash, String name, String mtime, String reason) {
        Long id = jdbc.sql("""
                INSERT INTO mx_settlement_file (sha256, name, size_bytes, mtime, raw, status, reason)
                VALUES (:h, :n, :sz, :m, :raw, 'QUARANTINED', :r) RETURNING file_id""")
                .param("h", hash).param("n", name).param("sz", (long) raw.length).param("m", mtime).param("raw", raw)
                .param("r", reason).query(Long.class).single();
        return new Result(202, "quarantined", id, reason);
    }

    private long minor(String amount, String currency, int line) throws Invalid {
        if (!AMOUNT.matcher(amount).matches()) throw new Invalid("detail " + line + ": amount");
        int exp = ledger.currencyExponent(currency);
        if (exp < 0) throw new Invalid("detail " + line + ": currency");
        BigDecimal a = new BigDecimal(amount);
        if (a.scale() > exp) throw new Invalid("detail " + line + ": too many decimals");
        long v = a.movePointRight(exp).longValueExact();
        if (v <= 0 && line >= 0) throw new Invalid("detail " + line + ": amount not positive");
        return v;
    }

    private static String[] fields(String line) {
        String[] f = line.split("\\|", -1);
        // The header may end with a trailing separator (TBL-CH40-09 sample); drop one empty last field there.
        if (f.length > 1 && f[0].equals("H") && f[f.length - 1].isEmpty()) {
            String[] g = new String[f.length - 1];
            System.arraycopy(f, 0, g, 0, g.length);
            return g;
        }
        return f;
    }

    private static byte[] sha256(byte[] b) {
        try {
            return MessageDigest.getInstance("SHA-256").digest(b);
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }
}
