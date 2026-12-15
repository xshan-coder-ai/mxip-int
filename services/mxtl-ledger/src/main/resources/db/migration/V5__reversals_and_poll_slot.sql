-- M6: bank reversals (CH-40 D-CH40-3, CH-36 TBL-CH36-04) and the settlement poll slot.
--
-- REVERSAL_REQUESTED moves COMPLETED or SETTLED to REVERSAL_PENDING; REVERSAL_REFUSED returns the row to the state
-- it had before the request, so that state is kept here.
ALTER TABLE mx_transaction
    ADD COLUMN state_before_reversal text CHECK (state_before_reversal IN ('COMPLETED', 'SETTLED'));

-- Per-environment cadence of MI's settlement pull. MI's task fires on a short fixed trigger (Synapse task intervals
-- take no expressions); each run first asks MXTL for the slot with its environment's minimum interval, so the
-- effective cadence is per environment and only one MI node lists NGB's folder per slot.
CREATE TABLE mx_poll_slot (
    name    text PRIMARY KEY,
    last_at timestamptz NOT NULL DEFAULT 'epoch'
);
INSERT INTO mx_poll_slot (name) VALUES ('ngb-settlement');

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mxtl_app') THEN
        GRANT SELECT, UPDATE ON mx_poll_slot TO mxtl_app;
    END IF;
END $$;
