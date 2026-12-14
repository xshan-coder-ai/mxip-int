-- Webhook delivery state per transaction (CH-27 D-CH27-2, CH-36 TBL-CH36-09 Render/Record).
-- One row per transaction; a new partner-visible state bumps sequence and gets a new event_id.
CREATE TABLE mx_webhook_delivery (
    mx_txn_id          char(26)    PRIMARY KEY REFERENCES mx_transaction,
    event_id           text        NOT NULL,               -- 'evt-' || outbox id of the state's event (CH-08 §9)
    sequence           integer     NOT NULL CHECK (sequence > 0),
    status             text        NOT NULL CHECK (status IN ('PENDING','DELIVERED','UNDELIVERABLE')),
    delivered_sequence integer,
    delivering_until   timestamptz,                         -- per-transaction delivery lease (ordering, F27-11)
    not_before         timestamptz,                         -- partner "not before" (Retry-After beyond the TTL)
    attempts           integer     NOT NULL DEFAULT 0,
    last_phase         text,
    last_status        text,
    last_reason        text,
    delivered_at       timestamptz,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX mx_webhook_undelivered ON mx_webhook_delivery (updated_at) WHERE status = 'PENDING';

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mxtl_app') THEN
        GRANT SELECT, INSERT, UPDATE ON mx_webhook_delivery TO mxtl_app;
    END IF;
END $$;
