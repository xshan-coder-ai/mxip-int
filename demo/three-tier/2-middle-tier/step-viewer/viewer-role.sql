-- The step viewer can read the ledger and nothing else. Runs before the tables exist, hence the default privileges.
CREATE ROLE demo_viewer LOGIN PASSWORD 'demo-viewer-pw';
ALTER ROLE demo_viewer SET default_transaction_read_only = on;
GRANT CONNECT ON DATABASE mxtl TO demo_viewer;
GRANT USAGE ON SCHEMA public TO demo_viewer;
ALTER DEFAULT PRIVILEGES FOR ROLE mxtl_owner IN SCHEMA public GRANT SELECT ON TABLES TO demo_viewer;
