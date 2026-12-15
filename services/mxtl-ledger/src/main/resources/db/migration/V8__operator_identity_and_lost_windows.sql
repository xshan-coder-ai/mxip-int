-- M9: operator identity (CH-47 TM47-03/TM47-04), lost settlement windows and year-end sequence reset (CH-40 §4.2,
-- T40-24).

-- Operator tokens are recorded beside approver tokens; the same jti can never serve twice.
ALTER TABLE mx_approval_use
    ADD COLUMN kind text NOT NULL DEFAULT 'approver' CHECK (kind IN ('operator', 'approver'));

-- A LOST_WINDOW break (a business day or a sequence number NGB never delivered) closes itself when the file arrives;
-- the arriving file is its evidence, as a matching record is for a TIMING break.
ALTER TABLE mx_recon_break DROP CONSTRAINT mx_break_closure;
ALTER TABLE mx_recon_break ADD CONSTRAINT mx_break_closure CHECK (
    status <> 'CLOSED'
    OR (resolution = 'AUTO_MATCHED' AND (evidence ? 'matched_record' OR (break_type = 'LOST_WINDOW' AND evidence ? 'matched_file')))
    OR (num_nulls(operator, approver) = 0 AND (resolution <> 'WRITTEN_OFF' OR approver2 IS NOT NULL)));

-- NGB's sequence restarts at 1 every business year (camt.053 practice, TBL-CH40-03): one accepted regular file per
-- (year, sequence); corrections stand outside the sequence.
CREATE UNIQUE INDEX mx_settlement_year_seq ON mx_settlement_file ((EXTRACT(YEAR FROM business_date)), file_seq)
    WHERE replaces IS NULL AND status <> 'QUARANTINED' AND file_seq IS NOT NULL;
