#!/usr/bin/env bash
# M12 relay throughput comparison (k6): the same burst of accepts with batch confirms (default) and with per-row
# confirms (MXTL_OUTBOX_BATCHCONFIRMS=false), measured from mx_outbox (created_at -> published_at of payment.received).
# Both modes must publish every row; the numbers are reported, not judged (shared CI runners vary). Runs before the
# saga/recon cases so the bench payments are in the lab settlement file.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_DIR="$ROOT/deploy/compose"
MXTL="http://localhost:8080"
N="${RELAY_BENCH_N:-400}"
VUS="${RELAY_BENCH_VUS:-40}"
cd "$COMPOSE_DIR"
DC=(docker compose -f docker-compose.yml -f .e2e/docker-compose.e2e.yml)
log() { printf '\n== %s\n' "$*"; }
sql() { "${DC[@]}" exec -T postgres psql -U mxtl_owner -d mxtl -At -c "$1"; }
fail() { echo "CASE FAILED: $*" >&2; "${DC[@]}" logs --no-color --since 5m mxtl | grep -iE 'warn|error|outbox' | tail -20 || true; exit 1; }
S=$(date -u +%H%M%S)

restart() {  # batch-confirms true|false
  printf 'services:\n  mxtl:\n    environment:\n      MXTL_OUTBOX_BATCHCONFIRMS: "%s"\n' "$1" > .e2e/relay-mode.yml
  "${DC[@]}" -f .e2e/relay-mode.yml up -d --no-deps mxtl >/dev/null 2>&1
  local t=0; until [[ "$(curl -s "$MXTL/actuator/health/readiness" | jq -r .status 2>/dev/null)" == UP ]]; do
    t=$((t+3)); (( t > 180 )) && fail "MXTL not ready (batch-confirms=$1)"; sleep 3; done
  sleep 35                                              # MI's JVM DNS cache forgets the old container address
  echo "  MXTL restarted with batch-confirms=$1"
}

measure() {  # label -> one result line
  local prefix="RB-$1-$S" t=0
  docker run --rm --network host -v "$ROOT/tests/k6:/scripts:ro" grafana/k6:latest run --quiet /scripts/relay-throughput.js \
    -e MXTL="$MXTL" -e PREFIX="$prefix" -e N="$N" -e VUS="$VUS" >/dev/null || fail "k6 burst ($1)"
  until [[ "$(sql "SELECT count(*) FROM mx_outbox o JOIN mx_transaction t ON t.mx_txn_id = o.aggregate_id
                    WHERE t.op_payment_ref LIKE '$prefix-%' AND o.routing_key = 'payment.received' AND o.payload->>'redrive' IS NULL AND o.published_at IS NOT NULL")" == "$N" ]]; do
    t=$((t+2)); (( t > 180 )) && fail "$1: not every outbox row published"; sleep 2; done
  sql "SELECT '$1', count(*), round(avg(ms)), round(CAST(percentile_cont(0.95) WITHIN GROUP (ORDER BY ms) AS numeric)), round(max(ms)),
              round(count(*) / greatest(extract(epoch FROM max(published_at) - min(created_at)), 0.001))
         FROM (SELECT extract(epoch FROM o.published_at - o.created_at) * 1000 AS ms, o.created_at, o.published_at
                 FROM mx_outbox o JOIN mx_transaction t ON t.mx_txn_id = o.aggregate_id
                WHERE t.op_payment_ref LIKE '$prefix-%' AND o.routing_key = 'payment.received' AND o.payload->>'redrive' IS NULL) x"
}

dispatched() {  # prefix: every bench payment out of RECEIVED/SUBMITTING/UNKNOWN (posted before the settlement file)
  local t=0; until [[ "$(sql "SELECT count(*) FROM mx_transaction WHERE op_payment_ref LIKE '$1-%' AND state IN ('RECEIVED','SUBMITTING','UNKNOWN')")" == 0 ]]; do
    t=$((t+3)); (( t > 240 )) && fail "bench payments $1 not dispatched"; sleep 3; done
}

log "Relay throughput: $N accepts, $VUS VUs, per mode"
BATCH=$(measure batch)
# Since M20 the dispatch gate paces the burst (max-in-flight); let it finish before MXTL restarts, or retry triggers
# that reach the restarting ledger are dropped and wait for the D-021 re-drive (15 min; KNOWN_ISSUES M20).
dispatched "RB-batch-$S"
restart false
SINGLE=$(measure single)
dispatched "RB-single-$S"
restart true
for p in "RB-batch-$S" "RB-single-$S"; do
  dispatched "$p"
done
{
  printf '%-7s %6s %10s %10s %10s %12s\n' mode rows avg_ms p95_ms max_ms rows_per_s
  for r in "$BATCH" "$SINGLE"; do IFS='|' read -r m n a p x tp <<<"$r"; printf '%-7s %6s %10s %10s %10s %12s\n' "$m" "$n" "$a" "$p" "$x" "$tp"; done
} | tee .e2e/relay-bench.txt
echo
echo "relay bench PASS (every row published in both modes)"
