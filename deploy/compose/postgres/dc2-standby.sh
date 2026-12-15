#!/bin/sh
# DC2 streaming replica for the DR lab (M11, CH-33 D-CH33-1): base backup from DC1 with a replication slot, then a
# hot standby until the runbook promotes it (pg_promote). Dev-only credentials; production uses Patroni/pgl_dr.
set -e
export PGDATA=/var/lib/postgresql/dc2
AS_PG="$(command -v su-exec || command -v gosu)"
if [ ! -s "$PGDATA/PG_VERSION" ]; then
  mkdir -p "$PGDATA" && chown postgres:postgres "$PGDATA" && chmod 700 "$PGDATA"
  until PGPASSWORD=dev-repl-pw "$AS_PG" postgres pg_basebackup -h postgres -U replicator -D "$PGDATA" \
        -R -X stream -C -S dc2 -c fast; do
    echo "waiting for DC1 base backup"; rm -rf "${PGDATA:?}"/*; sleep 2
  done
fi
exec "$AS_PG" postgres postgres -D "$PGDATA" -c hot_standby=on
