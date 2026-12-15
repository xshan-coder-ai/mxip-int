-- M13: CPR operating windows with paused saga clocks (CH-43 D-CH43-2, CH-45 TBL-CH45-10) and webhook operations
-- (CH-36 TBL-CH36-09 re-delivery marking, CH-27 §5.1 "not before").

-- A period in which CPR does not take calls (maintenance, announced outage). From drain margin before start to end:
-- no CPR step event, steps HELD (claims refused), saga clocks paused (sagas with an OPEN step are not paused).
-- The calendar changes under four-eyes control.
CREATE TABLE mx_cpr_window (
    window_id  bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    starts_at  timestamptz NOT NULL,
    ends_at    timestamptz NOT NULL,
    reason     text        NOT NULL,
    operator   text        NOT NULL,
    approver   text        NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (ends_at > starts_at),
    CHECK (approver <> operator)
);

-- Time the step clock stood still (sum of closed CPR windows while the saga waited): the 60 min review counts only
-- paid_at + clock_paused_total onwards.
ALTER TABLE mx_saga ADD COLUMN clock_paused_total interval NOT NULL DEFAULT interval '0';

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mxtl_app') THEN
        GRANT SELECT, INSERT ON mx_cpr_window TO mxtl_app;
    END IF;
END $$;
