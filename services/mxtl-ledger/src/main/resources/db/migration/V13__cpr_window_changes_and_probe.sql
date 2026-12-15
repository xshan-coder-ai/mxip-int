-- M14 CPR window completion (CH-43 §7, CH-45 TBL-CH45-10, Q-065 (3)).
-- A window can be cancelled or shortened four-eyes (never extended or deleted); every change is recorded.
ALTER TABLE mx_cpr_window ADD COLUMN cancelled_at timestamptz;

CREATE TABLE mx_cpr_window_change (
    change_id    bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    window_id    bigint      NOT NULL REFERENCES mx_cpr_window,
    kind         text        NOT NULL CHECK (kind IN ('CANCEL', 'SHORTEN')),
    old_ends_at  timestamptz NOT NULL,
    new_ends_at  timestamptz NOT NULL,
    reason       text        NOT NULL,
    operator     text        NOT NULL,
    approver     text        NOT NULL,
    changed_at   timestamptz NOT NULL DEFAULT now(),
    CHECK (approver <> operator),
    CHECK (new_ends_at <= old_ends_at)
);

-- Test-permit calls (Q-065 (3)): MXTL asks, MI calls CPR's QuoteFee for the CPR-designated test permit and reports.
-- Held steps are released only after an OK result completed after the window's end.
CREATE TABLE mx_cpr_probe (
    probe_id     bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    permit_id    text        NOT NULL,
    requested_at timestamptz NOT NULL DEFAULT now(),
    claimed_at   timestamptz,
    completed_at timestamptz,
    result       text        CHECK (result IN ('OK', 'FAILED')),
    detail       text,
    CHECK ((completed_at IS NULL) = (result IS NULL))
);
CREATE INDEX mx_cpr_probe_open ON mx_cpr_probe (requested_at) WHERE completed_at IS NULL;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mxtl_app') THEN
        GRANT UPDATE (cancelled_at, ends_at) ON mx_cpr_window TO mxtl_app;
        GRANT SELECT, INSERT ON mx_cpr_window_change TO mxtl_app;
        GRANT SELECT, INSERT, UPDATE ON mx_cpr_probe TO mxtl_app;
    END IF;
END $$;
