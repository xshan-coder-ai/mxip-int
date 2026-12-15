-- M8: NGB correction files and quarantine revalidation (CH-40 §4.3, T40-05, T40-24), and authenticated approvers
-- (CH-47 TM47-03/TM47-04, G-02).

-- A labelled correction names the file it replaces (header field 9; column mx_settlement_file.replaces since V4).
-- Corrections stand outside the sequence.

-- Four-eyes revalidation of a quarantined file: every attempt is kept, staged or not (append-only).
CREATE TABLE mx_file_revalidation (
    id           bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    file_id      bigint      NOT NULL REFERENCES mx_settlement_file,
    operator     text        NOT NULL,
    approver     text        NOT NULL,
    approval_jti text        NOT NULL,
    outcome      text        NOT NULL CHECK (outcome IN ('STAGED', 'HELD', 'STILL_QUARANTINED')),
    reason       text,
    recorded_at  timestamptz NOT NULL DEFAULT now(),
    CHECK (approver <> operator)
);
CREATE TRIGGER mx_file_revalidation_no_update BEFORE UPDATE OR DELETE ON mx_file_revalidation
    FOR EACH ROW EXECUTE FUNCTION mx_journal_immutable();

-- Approval tokens are single use: the jti is recorded before the action it approves, bound to that action and
-- target; a replay, or the same token offered as both approvers, fails on the primary key.
CREATE TABLE mx_approval_use (
    jti        text        PRIMARY KEY,
    issuer     text        NOT NULL,
    subject    text        NOT NULL,
    roles      text        NOT NULL,
    action     text        NOT NULL,
    target     text        NOT NULL,
    used_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX mx_approval_use_target ON mx_approval_use (action, target);
CREATE TRIGGER mx_approval_use_no_update BEFORE UPDATE OR DELETE ON mx_approval_use
    FOR EACH ROW EXECUTE FUNCTION mx_journal_immutable();

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mxtl_app') THEN
        GRANT SELECT, INSERT ON mx_file_revalidation, mx_approval_use TO mxtl_app;
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO mxtl_app;
    END IF;
END $$;
