-- M10: the DR lost-window register and DR holds (CH-40 §6.3, TBL-CH40-07; D-CH33-3; TBL-CH36-09 `KEY`/`REF`/`ROW`).
-- After a full-mode failover, Orbit Pay's list (and DC1's copied lost window) name payments possibly at NGB but missing
-- in DC2. Each entry holds its references until reconciliation proves it Present (settlement record) or Absent
-- (finality window passed plus NGB's window report or letter), four-eyes with verified operator and approver.

CREATE TABLE mx_dr_declaration (
    declaration_id text        PRIMARY KEY,
    source         text        NOT NULL CHECK (source IN ('ORBIT_PAY_LIST', 'DC1_LOST_WINDOW', 'AUDIT_STORE')),
    operator       text        NOT NULL,
    approver       text        NOT NULL,
    declared_at    timestamptz NOT NULL DEFAULT now(),
    CHECK (approver <> operator)
);

CREATE TABLE mx_lost_window (
    entry_id           bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    declaration_id     text        NOT NULL REFERENCES mx_dr_declaration,
    listed_mx_txn_id   char(26),
    client_id          text        NOT NULL,
    op_payment_ref     text        NOT NULL,
    amount_minor       bigint      NOT NULL CHECK (amount_minor > 0),
    currency           text        NOT NULL,
    creditor_account   text        NOT NULL,
    accepted_at        timestamptz NOT NULL,
    status             text        NOT NULL DEFAULT 'OPEN'
                       CHECK (status IN ('OPEN', 'MATCHED', 'CANDIDATE', 'ESCALATED', 'PRESENT', 'ABSENT', 'IN_LEDGER')),
    record_file_id     bigint,
    record_no          int,
    break_id           bigint      REFERENCES mx_recon_break,
    e2e_id             text,
    resolved_mx_txn_id char(26),
    evidence           jsonb,
    operator           text,
    approver           text,
    escalated_at       timestamptz,
    closed_at          timestamptz,
    UNIQUE (declaration_id, client_id, op_payment_ref),
    CHECK (status NOT IN ('PRESENT', 'ABSENT')
           OR (operator IS NOT NULL AND approver IS NOT NULL AND operator <> approver AND closed_at IS NOT NULL)),
    CHECK (status <> 'PRESENT' OR (record_file_id IS NOT NULL AND record_no IS NOT NULL AND e2e_id IS NOT NULL)),
    CHECK (status <> 'ABSENT' OR evidence ? 'ngb_letter')
);
CREATE INDEX mx_lost_window_open ON mx_lost_window (status) WHERE status NOT IN ('PRESENT', 'ABSENT', 'IN_LEDGER');

CREATE TABLE mx_dr_hold (
    hold_id     bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entry_id    bigint      NOT NULL REFERENCES mx_lost_window,
    kind        text        NOT NULL CHECK (kind IN ('KEY', 'REF', 'ROW')),
    hold_value  text        NOT NULL,
    status      text        NOT NULL DEFAULT 'HELD' CHECK (status IN ('HELD', 'RELEASED')),
    outcome     text        CHECK (outcome IN ('PRESENT', 'ABSENT')),
    evidence    jsonb,
    operator    text,
    approver    text,
    released_at timestamptz,
    -- A hold ends only with its entry: Present or Absent, with evidence and two names (TBL-CH36-09).
    CHECK (status <> 'RELEASED' OR (outcome IS NOT NULL AND evidence IS NOT NULL AND operator IS NOT NULL
                                    AND approver IS NOT NULL AND operator <> approver AND released_at IS NOT NULL))
);
CREATE UNIQUE INDEX mx_dr_hold_live ON mx_dr_hold (kind, hold_value) WHERE status = 'HELD';

CREATE TABLE mx_lost_window_event (
    id          bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entry_id    bigint      NOT NULL REFERENCES mx_lost_window,
    from_status text,
    to_status   text        NOT NULL,
    actor       text        NOT NULL,
    note        jsonb,
    recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX mx_lost_window_event_entry ON mx_lost_window_event (entry_id, id);
CREATE TRIGGER mx_lost_window_event_no_update BEFORE UPDATE OR DELETE ON mx_lost_window_event
    FOR EACH ROW EXECUTE FUNCTION mx_journal_immutable();

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mxtl_app') THEN
        GRANT SELECT, INSERT ON mx_dr_declaration, mx_lost_window_event TO mxtl_app;
        GRANT SELECT, INSERT, UPDATE ON mx_lost_window, mx_dr_hold TO mxtl_app;
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO mxtl_app;
    END IF;
END $$;
