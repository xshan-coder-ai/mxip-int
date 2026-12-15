-- M12: per-partner currency precision (D-CH35-1) and per-aggregate outbox order for batch confirms (D-023, CH-08 §8C).

-- A partner's profile: how many decimal places it may send per currency (never more than the currency's minor
-- units). The accept path uses it instead of mx_currency.max_accept_decimals, which stays the default for a client
-- without a profile. Problem types are unchanged (too-many-decimals, D-011/D-016).
CREATE TABLE mx_partner_currency_profile (
    client_id           text        NOT NULL,
    currency            char(3)     NOT NULL REFERENCES mx_currency,
    max_accept_decimals smallint    NOT NULL CHECK (max_accept_decimals >= 0),
    source              text        NOT NULL CHECK (source IN ('migration', 'config')),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (client_id, currency)
);

CREATE FUNCTION mx_profile_within_minor_units() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.max_accept_decimals > (SELECT iso_minor_units FROM mx_currency WHERE code = NEW.currency) THEN
        RAISE EXCEPTION 'profile %/% allows % decimals, more than the currency''s minor units',
            NEW.client_id, NEW.currency, NEW.max_accept_decimals USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER mx_profile_within_minor_units BEFORE INSERT OR UPDATE ON mx_partner_currency_profile
    FOR EACH ROW EXECUTE FUNCTION mx_profile_within_minor_units();

-- Migration for existing clients: every client the ledger has seen keeps exactly the precision it had (the global
-- default per currency), as an explicit profile row. Callable again (idempotent) for clients seen later.
CREATE FUNCTION mx_seed_partner_profiles() RETURNS integer LANGUAGE sql AS $$
    WITH ins AS (
        INSERT INTO mx_partner_currency_profile (client_id, currency, max_accept_decimals, source)
        SELECT c.client_id, cur.code, cur.max_accept_decimals, 'migration'
          FROM (SELECT client_id FROM mx_transaction UNION SELECT client_id FROM mx_idempotency) c
         CROSS JOIN mx_currency cur
        ON CONFLICT (client_id, currency) DO NOTHING
        RETURNING 1)
    SELECT count(*)::integer FROM ins
$$;
SELECT mx_seed_partner_profiles();

-- Pre-existing defect found by M12: a payment in an unsupported currency is a stored ledger 422 (REJECTED row, D-016),
-- but the row's foreign key to mx_currency made that insert fail (500). REJECTED rows keep the currency as sent (like
-- the raw quote_id); every other row must still use a known currency.
ALTER TABLE mx_transaction DROP CONSTRAINT mx_transaction_currency_fkey;
CREATE FUNCTION mx_transaction_known_currency() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.state <> 'REJECTED' AND NOT EXISTS (SELECT 1 FROM mx_currency WHERE code = NEW.currency) THEN
        RAISE EXCEPTION 'currency % is not supported', NEW.currency USING ERRCODE = 'foreign_key_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER mx_transaction_known_currency BEFORE INSERT OR UPDATE OF state, currency ON mx_transaction
    FOR EACH ROW EXECUTE FUNCTION mx_transaction_known_currency();

-- Batch confirms publish only the earliest unpublished row of each aggregate (D-023 order per aggregate).
CREATE INDEX mx_outbox_aggregate_unpublished ON mx_outbox (aggregate_id, id) WHERE published_at IS NULL;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mxtl_app') THEN
        GRANT SELECT, INSERT, UPDATE ON mx_partner_currency_profile TO mxtl_app;
    END IF;
END $$;
