-- M5: permit-fee saga (CH-45: D-026, D-CH45-1, D-CH45-2) and settlement reconciliation
-- (CH-40: D-CH40-1, D-CH40-2). PostgreSQL 18. Names follow the handbook DDL; MX design.

-- ---------------------------------------------------------------- quote Q (D-026, TBL-CH45-02)
CREATE TABLE mx_quote (
    quote_id        char(26)    PRIMARY KEY,                       -- ULID; the only handle Orbit Pay sends back
    client_id       text        NOT NULL,
    permit_id       text        NOT NULL,
    cpr_quote_ref   text        NOT NULL,
    amount_minor    bigint      NOT NULL CHECK (amount_minor > 0),
    amount_text     text        NOT NULL,                          -- CPR's decimal as received (for RegisterFeePaid)
    currency        char(3)     NOT NULL REFERENCES mx_currency,
    expires_at      timestamptz NOT NULL,
    response_sha256 bytea       NOT NULL CHECK (length(response_sha256) = 32),  -- raw CPR answer never stored (Q-067)
    created_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (client_id, cpr_quote_ref)
);

ALTER TABLE mx_transaction
    ADD COLUMN quote_id      char(26) REFERENCES mx_quote,
    ADD COLUMN refund_of     char(26) REFERENCES mx_transaction,
    ADD COLUMN posted_hint_at timestamptz,          -- a settlement posting exists: never an automatic FAILED (CH-39 §5.2)
    ADD COLUMN flagged       text,                  -- CONFLICTING_EVIDENCE etc.; claims and re-drive stop (CH-38 §5.3)
    ADD COLUMN status_before_exception text,        -- RECON_EXCEPTION keeps the customer status (CH-06 §7C)
    ADD COLUMN completed_at  timestamptz;           -- expected business date for the second pass (CH-40 §5.2)
-- S4: one quote, one payment. A REJECTED row never holds the quote (its raw quote_id stays in evidence).
CREATE UNIQUE INDEX mx_quote_once ON mx_transaction (quote_id) WHERE quote_id IS NOT NULL AND state <> 'REJECTED';
CREATE UNIQUE INDEX mx_refund_once ON mx_transaction (refund_of) WHERE refund_of IS NOT NULL AND state <> 'FAILED';

-- ---------------------------------------------------------------- saga (D-CH45-1, FIG-CH45-02)
CREATE TABLE mx_saga (
    saga_id         char(26)    PRIMARY KEY,                       -- also the CPR business reference
    quote_id        char(26)    NOT NULL UNIQUE REFERENCES mx_quote,
    permit_id       text        NOT NULL,
    client_id       text        NOT NULL,
    mx_txn_id       char(26)    UNIQUE REFERENCES mx_transaction,
    refund_txn_id   char(26)    UNIQUE REFERENCES mx_transaction,
    state           text        NOT NULL CHECK (state IN ('FEE_QUOTED','PAYMENT_PENDING','PAID','LATE_REG_REQUESTED',
                        'CPR_UNKNOWN','MANUAL_REVIEW','COMPENSATING','REGISTERED','ABANDONED','CLOSED','REFUNDED')),
    saga_version    bigint      NOT NULL DEFAULT 1,
    due_at          timestamptz,
    clock_paused_at timestamptz,                                   -- CPR windows (D-CH43-2); not driven in the lab
    paid_at         timestamptz,                                   -- step clock origin for the 60 min review
    registration_ref text,
    state_entered_at timestamptz NOT NULL DEFAULT now()
);
-- S9: one live saga per permit.
CREATE UNIQUE INDEX mx_one_live_saga ON mx_saga (permit_id)
    WHERE state NOT IN ('ABANDONED','CLOSED','REFUNDED','REGISTERED');
CREATE INDEX mx_saga_due ON mx_saga (due_at) WHERE due_at IS NOT NULL;

CREATE TABLE mx_saga_step (
    step_id      char(26)    PRIMARY KEY,
    saga_id      char(26)    NOT NULL REFERENCES mx_saga,
    kind         text        NOT NULL CHECK (kind IN ('REGISTER','LATE_REG')),
    attempt_no   int         NOT NULL,
    status       text        NOT NULL CHECK (status IN ('DUE','HELD','OPEN','DONE','DEFECT')),
    step_version bigint      NOT NULL DEFAULT 1,
    held_reason  text,
    claimed_at   timestamptz,
    deadline_at  timestamptz,
    outcome      text,
    UNIQUE (saga_id, kind, attempt_no)
);
-- S2: one live CPR step per saga.
CREATE UNIQUE INDEX mx_one_live_step ON mx_saga_step (saga_id) WHERE status IN ('DUE','HELD','OPEN');
CREATE INDEX mx_saga_step_deadline ON mx_saga_step (deadline_at) WHERE status IN ('DUE','OPEN');

-- Append-only saga journal: transitions, CPR calls (purpose), resolutions (D-CH44-1).
CREATE TABLE mx_saga_journal (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    saga_id     char(26)    NOT NULL REFERENCES mx_saga,
    entry_type  text        NOT NULL,
    from_state  text,
    to_state    text,
    step_id     char(26),
    purpose     text,                                              -- PERMIT_FEE_QUOTE, PERMIT_FEE_REGISTRATION
    actor       text,
    evidence    jsonb       NOT NULL DEFAULT '{}'::jsonb,
    recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX mx_saga_journal_saga ON mx_saga_journal (saga_id, id);
CREATE TRIGGER mx_saga_journal_no_update BEFORE UPDATE OR DELETE ON mx_saga_journal
    FOR EACH ROW EXECUTE FUNCTION mx_journal_immutable();

-- ---------------------------------------------------------------- settlement (D-CH40-1, TBL-CH40-03)
CREATE TABLE mx_settlement_file (
    file_id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sha256        bytea       NOT NULL UNIQUE,
    ngb_file_id   text,
    business_date date,
    file_seq      int,
    ngb_created_at timestamptz,                                    -- header created_at: postings after it cannot be in the file
    replaces      text,
    name          text        NOT NULL,
    size_bytes    bigint      NOT NULL,
    mtime         text,
    raw           bytea       NOT NULL,                            -- claim check: the exact bytes (CH-09 §7)
    reason        text,
    status        text        NOT NULL CHECK (status IN ('QUARANTINED','HELD','STAGED','DONE')),
    received_at   timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX mx_settlement_ngb_id ON mx_settlement_file (ngb_file_id) WHERE status <> 'QUARANTINED';
CREATE INDEX mx_settlement_seen ON mx_settlement_file (name, size_bytes, mtime);

CREATE TABLE mx_settlement_record (
    file_id          bigint      NOT NULL REFERENCES mx_settlement_file,
    rec_no           int         NOT NULL,
    rec_type         text        NOT NULL CHECK (rec_type IN ('POST','REV')),
    e2e_id           varchar(29) NOT NULL,
    ngb_ref          text        NOT NULL,
    orig_ngb_ref     text,
    amount_minor     bigint      NOT NULL CHECK (amount_minor > 0),
    currency         char(3)     NOT NULL,
    debit_account    text        NOT NULL,
    creditor_account text        NOT NULL,
    booking_date     date        NOT NULL,
    value_date       date        NOT NULL,
    outcome          text,
    PRIMARY KEY (file_id, rec_no)
);
CREATE INDEX mx_settlement_record_e2e ON mx_settlement_record (e2e_id);

-- Break register behind the RECON queue (TBL-CH40-06, FIG-CH40-02).
CREATE TABLE mx_recon_break (
    break_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    break_key    text        NOT NULL UNIQUE,                      -- re-detection is a no-op
    break_type   text        NOT NULL,
    mx_txn_id    char(26),
    e2e_id       text,
    file_id      bigint,
    rec_no       int,
    amount_minor bigint,
    owner        text        NOT NULL,
    due_at       timestamptz NOT NULL,
    opened_at    timestamptz NOT NULL DEFAULT now(),
    status       text        NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','TIMING','INVESTIGATING','BANK_QUERY',
                     'PROPOSED','ESCALATED','WRITE_OFF_PROPOSED','CLOSED')),
    resolution   text,
    evidence     jsonb,
    operator     text,
    approver     text,
    approver2    text,
    CHECK (approver <> operator AND approver2 NOT IN (approver, operator)),
    CHECK (status <> 'CLOSED' OR num_nulls(operator, approver) = 0 AND (resolution <> 'WRITTEN_OFF' OR approver2 IS NOT NULL))
);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mxtl_app') THEN
        GRANT SELECT, INSERT ON mx_quote TO mxtl_app;
        GRANT SELECT, INSERT, UPDATE ON mx_saga, mx_saga_step, mx_settlement_file, mx_recon_break TO mxtl_app;
        GRANT SELECT, INSERT, UPDATE ON mx_settlement_record TO mxtl_app;
        GRANT SELECT, INSERT ON mx_saga_journal TO mxtl_app;
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO mxtl_app;   -- identity columns above (as V2)
    END IF;
END $$;
