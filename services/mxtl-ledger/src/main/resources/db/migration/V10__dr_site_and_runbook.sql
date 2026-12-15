-- M11: DR site state and runbook (CH-33 FIG-CH33-02, D-CH33-1/2/3; CH-36 TBL-CH36-09; P-010 approved).
-- The site flag refuses claims while the DR hold is on (D-021 extended); DR_EPOCH raises claim versions, the webhook
-- sequence floor and the outbox identity so nothing DC2 writes can collide with or regress below what DC1 sent.

CREATE TABLE mx_dr_site (
    id                 int         PRIMARY KEY CHECK (id = 1),
    mode               text        NOT NULL DEFAULT 'NORMAL' CHECK (mode IN ('NORMAL', 'DR_HOLD')),
    declaration_id     text,
    recovery_mode      text        CHECK (recovery_mode IN ('FULL', 'FAST')),
    epoch              int         NOT NULL DEFAULT 0,
    webhook_floor      int         NOT NULL DEFAULT 0,
    full_mode_applied  boolean     NOT NULL DEFAULT false,
    held_at            timestamptz,      -- site hold began: rows created before it may be in DC1's lost window
    declared_at        timestamptz,
    resumed_at         timestamptz,
    updated_at         timestamptz NOT NULL DEFAULT now()
);
INSERT INTO mx_dr_site (id) VALUES (1);

CREATE TABLE mx_dr_runbook (
    id             bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    declaration_id text,
    step           text        NOT NULL CHECK (step IN ('HOLD_ON_START', 'DECLARE', 'EPOCH', 'FULL_MODE', 'RECREATE', 'RESUME')),
    operator       text        NOT NULL,
    approver       text,
    detail         jsonb       NOT NULL DEFAULT '{}'::jsonb,
    recorded_at    timestamptz NOT NULL DEFAULT now(),
    CHECK (step = 'HOLD_ON_START' OR (approver IS NOT NULL AND approver <> operator))
);
CREATE TRIGGER mx_dr_runbook_no_update BEFORE UPDATE OR DELETE ON mx_dr_runbook
    FOR EACH ROW EXECUTE FUNCTION mx_journal_immutable();

-- Optional idempotency key on a list entry: a KEY hold (409 dr-hold on that key, D-011/D-016 extended).
ALTER TABLE mx_lost_window ADD COLUMN idempotency_key text;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mxtl_app') THEN
        GRANT SELECT, UPDATE ON mx_dr_site TO mxtl_app;
        GRANT SELECT, INSERT ON mx_dr_runbook TO mxtl_app;
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO mxtl_app;
        EXECUTE format('GRANT UPDATE ON SEQUENCE %s TO mxtl_app', pg_get_serial_sequence('mx_outbox', 'id'));
    END IF;
END $$;
