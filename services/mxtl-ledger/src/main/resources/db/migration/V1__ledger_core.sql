-- MXTL ledger core schema (PostgreSQL 18). Owner role: mxtl_owner (migrations only).
-- Application role mxtl_app gets DML through the grants at the end; MI never connects (D-CH28-1).

CREATE TABLE mx_currency (
    code              char(3)  PRIMARY KEY,
    iso_minor_units   smallint NOT NULL,
    max_accept_decimals smallint NOT NULL CHECK (max_accept_decimals >= 0)  -- D-CH35-1 partner profile default
);
INSERT INTO mx_currency VALUES ('IQD', 3, 0), ('USD', 2, 2);

CREATE TABLE mx_transaction (
    mx_txn_id       char(26)     PRIMARY KEY,                 -- ULID
    e2e_id          varchar(29)  NOT NULL UNIQUE,             -- 'MXE' || mx_txn_id, fixed at acceptance (D-025)
    client_id       text         NOT NULL,
    op_payment_ref  text         NOT NULL,
    amount          numeric(24,6) NOT NULL CHECK (amount > 0),
    amount_text     text         NOT NULL,                    -- as received; formats to NGB from here (D-CH24-1)
    currency        char(3)      NOT NULL REFERENCES mx_currency,
    creditor_ngb_account text    NOT NULL,
    purpose         text         NOT NULL,
    state           text         NOT NULL CHECK (state IN ('RECEIVED','REJECTED','SUBMITTING','UNKNOWN','COMPLETED',
                                       'FAILED','REVERSAL_PENDING','REVERSED','SETTLED','RECON_EXCEPTION')),
    claim_version   integer      NOT NULL DEFAULT 0,          -- compare-and-set fence (D-021)
    ngb_ref         text,
    unknown_since   timestamptz,
    next_inquiry_at timestamptz,
    inquiry_lease_until timestamptz,
    inquiry_attempts integer     NOT NULL DEFAULT 0,
    created_at      timestamptz  NOT NULL DEFAULT now(),
    updated_at      timestamptz  NOT NULL DEFAULT now()
);
-- Business-reference uniqueness backs key expiry (D-016): one active payment per partner reference.
CREATE UNIQUE INDEX mx_transaction_active_ref
    ON mx_transaction (client_id, op_payment_ref) WHERE state <> 'REJECTED';
CREATE INDEX mx_transaction_inquiry ON mx_transaction (next_inquiry_at) WHERE state = 'UNKNOWN';

CREATE TABLE mx_idempotency (
    client_id      text      NOT NULL,
    idem_key       uuid      NOT NULL,
    fp_version     smallint  NOT NULL,
    fingerprint    bytea     NOT NULL CHECK (length(fingerprint) = 32),
    mx_txn_id      char(26)  NOT NULL REFERENCES mx_transaction DEFERRABLE INITIALLY DEFERRED,
    stored_status  smallint  NOT NULL CHECK (stored_status IN (202, 422)),
    stored_media_type text   NOT NULL,
    stored_body    bytea     NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (client_id, idem_key)
);
CREATE INDEX mx_idempotency_age ON mx_idempotency (created_at);

-- Append-only journal: every state change with its evidence (I4, BO4).
CREATE TABLE mx_journal (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    mx_txn_id     char(26)    NOT NULL REFERENCES mx_transaction,
    entry_type    text        NOT NULL,     -- ACCEPTED, ATTEMPT_STARTED, OUTCOME, INQUIRY_RESULT, ...
    from_state    text,
    to_state      text,
    claim_version integer,
    evidence      jsonb       NOT NULL DEFAULT '{}'::jsonb,
    correlation_id text,
    recorded_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX mx_journal_txn ON mx_journal (mx_txn_id, id);

-- Transactional outbox: only the relay publishes payment.* events (CH-08 §8C, D-023).
CREATE TABLE mx_outbox (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    aggregate_id char(26)    NOT NULL,
    routing_key  text        NOT NULL,
    payload      jsonb       NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    published_at timestamptz
);
CREATE INDEX mx_outbox_unpublished ON mx_outbox (id) WHERE published_at IS NULL;

-- Journal rows are never updated or deleted.
CREATE FUNCTION mx_journal_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'mx_journal is append-only';
END $$;
CREATE TRIGGER mx_journal_no_update BEFORE UPDATE OR DELETE ON mx_journal
    FOR EACH ROW EXECUTE FUNCTION mx_journal_immutable();

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mxtl_app') THEN
        GRANT SELECT ON mx_currency TO mxtl_app;
        GRANT SELECT, INSERT, UPDATE ON mx_transaction, mx_outbox TO mxtl_app;
        GRANT SELECT, INSERT, DELETE ON mx_idempotency TO mxtl_app;   -- DELETE for expiry cleanup only
        GRANT SELECT, INSERT ON mx_journal TO mxtl_app;
    END IF;
END $$;
