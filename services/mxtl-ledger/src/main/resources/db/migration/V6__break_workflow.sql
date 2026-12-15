-- M7: break workflow (CH-40 §6, TBL-CH40-06, FIG-CH40-02). The break register keeps one row per break; every
-- status change also lands in the append-only mx_break_event (exported with the journal, CH-40 §6.2).

ALTER TABLE mx_recon_break
    ADD COLUMN proposed_target text CHECK (proposed_target IN ('COMPLETED', 'SETTLED', 'FAILED', 'REVERSAL_PENDING', 'REVERSED')),
    ADD COLUMN proposed_at     timestamptz,
    ADD COLUMN escalated_at    timestamptz,
    ADD COLUMN closed_at       timestamptz,
    -- the proposal's typed evidence (D-CH40-3: NGB's letter or one of the payment's settlement records)
    ADD COLUMN proposed_letter text,
    ADD COLUMN proposed_record_file bigint,
    ADD COLUMN proposed_record_no int,
    ADD COLUMN proposed_note text;

-- Closure needs two names (approver not the operator), a write-off a second, distinct approver. One exception:
-- a TIMING break closed by a later matching record (AUTO_MATCHED) cites that record instead (FIG-CH40-02).
DO $$
DECLARE c text;
BEGIN
    SELECT conname INTO c FROM pg_constraint
     WHERE conrelid = 'mx_recon_break'::regclass AND contype = 'c' AND pg_get_constraintdef(oid) LIKE '%num_nulls%';
    IF c IS NOT NULL THEN
        EXECUTE format('ALTER TABLE mx_recon_break DROP CONSTRAINT %I', c);
    END IF;
END $$;
ALTER TABLE mx_recon_break ADD CONSTRAINT mx_break_closure CHECK (
    status <> 'CLOSED'
    OR (resolution = 'AUTO_MATCHED' AND evidence ? 'matched_record')
    OR (num_nulls(operator, approver) = 0 AND (resolution <> 'WRITTEN_OFF' OR approver2 IS NOT NULL)));

CREATE TABLE mx_break_event (
    id          bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    break_id    bigint      NOT NULL REFERENCES mx_recon_break,
    from_status text,
    to_status   text        NOT NULL,
    actor       text        NOT NULL,
    note        jsonb,
    recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX mx_break_event_break ON mx_break_event (break_id, id);
CREATE TRIGGER mx_break_event_no_update BEFORE UPDATE OR DELETE ON mx_break_event
    FOR EACH ROW EXECUTE FUNCTION mx_journal_immutable();

-- Breaks opened before M7 get their opening event, so every break's event chain starts at detection.
INSERT INTO mx_break_event (break_id, from_status, to_status, actor, note, recorded_at)
SELECT break_id, NULL, status, 'reconciliation', jsonb_build_object('backfill', true), opened_at FROM mx_recon_break;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mxtl_app') THEN
        GRANT SELECT, INSERT ON mx_break_event TO mxtl_app;
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO mxtl_app;
    END IF;
END $$;
