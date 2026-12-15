#!/bin/sh
# DC1 primary for the two-site DR lab (M11, CH-33): a replication role and its pg_hba line. Dev-only password.
set -e
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -c "CREATE ROLE replicator WITH REPLICATION LOGIN PASSWORD 'dev-repl-pw'"
echo "host replication replicator all scram-sha-256" >> "$PGDATA/pg_hba.conf"
