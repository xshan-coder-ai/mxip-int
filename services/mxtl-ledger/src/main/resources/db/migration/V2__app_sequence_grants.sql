-- The app role inserts into identity-column tables (mx_journal, mx_outbox); grant sequence use
-- explicitly so the least-privilege role never depends on implicit identity-sequence rules.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mxtl_app') THEN
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO mxtl_app;
    END IF;
END $$;
