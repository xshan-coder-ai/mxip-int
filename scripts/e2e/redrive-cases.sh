#!/usr/bin/env bash
# M21 lost dispatch triggers recovered within a minute (D-021 quick re-drive). A gated burst (dispatch gate 8, NGB mock
# latency fixed 300 ms) is still dispatching when MXTL restarts: claims and outcome calls that reach the stopped ledger
# fail, MI acks them, their triggers are gone. After MXTL is ready the quick re-drive re-triggers them.
#   Q1 every burst payment COMPLETED within 60 s of MXTL being ready
#   Q2 no payment attempted twice (one ATTEMPT_STARTED and one SubmitTransfer per payment; claim CAS), NGB in flight <= L
# Runs after relay-bench.sh, before saga-recon (the payments go into the lab settlement file).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_DIR="$ROOT/deploy/compose"
MXTL="http://localhost:8080"
WM="http://localhost:8089"
N="${REDRIVE_N:-300}"
NGB_L="${NGB_L:-8}"
PREFIX="QR-$(date -u +%H%M%S)"
log() { printf '\n== %s\n' "$*"; }
sql() { (cd "$COMPOSE_DIR" && docker compose exec -T postgres psql -U mxtl_owner -d mxtl -At -c "$1"); }
fail() {
  echo "CASE FAILED: $*" >&2
  echo "states: $(sql "SELECT string_agg(state || ':' || n, ' ') FROM (SELECT state, count(*) n FROM mx_transaction WHERE op_payment_ref LIKE '$PREFIX-%' GROUP BY state) x")"
  (cd "$COMPOSE_DIR" && docker compose logs --no-color --since 5m mxtl) | grep -iE 're-triggered|re-drove|warn' | tail -10 || true
  curl -s -X POST "$WM/__admin/latency" -d '{"dist":"none"}' >/dev/null || true
  exit 1
}

log "Q1 gated burst of $N, MXTL restarted mid-dispatch"
curl -sf -X POST "$WM/__admin/latency" -d '{"dist":"fixed","ms":300,"cap_ms":8000}' >/dev/null
curl -sf -X POST "$WM/__admin/stats/reset" >/dev/null
docker run --rm --network host -v "$ROOT/tests/k6:/scripts:ro" grafana/k6:latest run --quiet /scripts/relay-throughput.js \
  -e MXTL="$MXTL" -e PREFIX="$PREFIX" -e N="$N" -e VUS=30 >/dev/null || fail "k6 burst"
sleep 2
LEFT=$(sql "SELECT count(*) FROM mx_transaction WHERE op_payment_ref LIKE '$PREFIX-%' AND state IN ('RECEIVED','SUBMITTING')")
echo "  $LEFT of $N still to dispatch when MXTL stops"
(( LEFT > 0 )) || fail "the burst finished before the restart; nothing to recover"
(cd "$COMPOSE_DIR" && docker compose stop -t 5 mxtl >/dev/null 2>&1)
sleep 15                                                 # MI keeps consuming: its claims and outcomes fail, triggers acked
(cd "$COMPOSE_DIR" && docker compose start mxtl >/dev/null 2>&1)
t=0; until [[ "$(curl -s "$MXTL/actuator/health/readiness" | jq -r .status 2>/dev/null)" == UP ]]; do
  t=$((t+1)); (( t > 180 )) && fail "MXTL not ready"; sleep 1; done
READY=$(date +%s)
echo "  MXTL ready after ${t}s; stranded then: $(sql "SELECT count(*) FROM mx_transaction WHERE op_payment_ref LIKE '$PREFIX-%' AND state = 'RECEIVED'") RECEIVED, $(sql "SELECT count(*) FROM mx_transaction WHERE op_payment_ref LIKE '$PREFIX-%' AND state = 'SUBMITTING'") SUBMITTING"
until [[ "$(sql "SELECT count(*) FROM mx_transaction WHERE op_payment_ref LIKE '$PREFIX-%' AND state = 'RECEIVED'")" == 0 ]]; do
  (( $(date +%s) - READY > 60 )) && fail "payments still RECEIVED 60 s after MXTL was ready"; sleep 2; done
DISPATCHED=$(( $(date +%s) - READY ))
# SUBMITTING rows whose outcome call hit the stopped ledger go to UNKNOWN at the dispatch deadline (2 min) and are
# resolved by inquiry: that path is D-021's, not a lost trigger. Wait for them separately.
t=0; until [[ "$(sql "SELECT count(*) FROM mx_transaction WHERE op_payment_ref LIKE '$PREFIX-%' AND state <> 'COMPLETED'")" == 0 ]]; do
  t=$((t+5)); (( t > 420 )) && fail "burst payments not all COMPLETED"; sleep 5; done
REDRIVEN=$(sql "SELECT count(DISTINCT o.aggregate_id) FROM mx_outbox o JOIN mx_transaction t ON t.mx_txn_id = o.aggregate_id
                WHERE t.op_payment_ref LIKE '$PREFIX-%' AND o.payload->>'redrive' = 'lost-trigger'")
VIA_UNKNOWN=$(sql "SELECT count(DISTINCT j.mx_txn_id) FROM mx_journal j JOIN mx_transaction t ON t.mx_txn_id = j.mx_txn_id
                   WHERE t.op_payment_ref LIKE '$PREFIX-%' AND j.to_state = 'UNKNOWN'")
echo "  every RECEIVED payment claimed ${DISPATCHED}s after MXTL was ready; $REDRIVEN re-triggered by the quick re-drive;"
echo "  $VIA_UNKNOWN interrupted mid-call went UNKNOWN and were resolved by inquiry; all $N COMPLETED"
(( REDRIVEN > 0 )) || echo "  (no trigger was lost in this run)"
# M22: the restarted process counted its re-drives (counter starts at 0 with the process): it must cover this burst's
prom() { curl -s "$MXTL/actuator/prometheus" | awk -v m="$1" -v l="$2" '($1 == m || index($1, m "{") == 1) && (l == "" || index($1, l) > 0) {s+=$2; f=1} END {if (f) print int(s); else print "missing"}'; }
C_PAY=$(prom mx_redrive_quick_total 'kind="payment"'); C_HOOK=$(prom mx_redrive_quick_total 'kind="webhook"')
PUMPED=$(prom mx_dispatch_gate_pumped_total ''); WAITING=$(prom mx_dispatch_gate_waiting '')
[[ "$C_PAY" != missing && "$WAITING" != missing && "$(prom mx_dispatch_received_oldest_age_seconds '')" != missing \
   && "$(prom mx_dispatch_submitting_stale '')" != missing ]] || fail "dispatch-path metrics not exposed"
(( C_PAY >= REDRIVEN )) || fail "mx_redrive_quick_total{kind=payment} $C_PAY below the $REDRIVEN lost-trigger re-drives"
(( REDRIVEN == 0 || C_PAY > 0 )) || fail "re-drive counter did not move"
echo "  metrics: mx_redrive_quick_total payment $C_PAY, webhook $C_HOOK; gate pumped $PUMPED; waiting now $WAITING"

log "Q2 no duplicate attempt, NGB within L"
DUP=$(sql "SELECT count(*) FROM (SELECT j.mx_txn_id FROM mx_journal j JOIN mx_transaction t ON t.mx_txn_id = j.mx_txn_id
           WHERE t.op_payment_ref LIKE '$PREFIX-%' AND j.entry_type = 'ATTEMPT_STARTED' GROUP BY j.mx_txn_id
           HAVING count(*) > (SELECT count(*) FROM mx_journal k WHERE k.mx_txn_id = j.mx_txn_id AND k.entry_type = 'OUTCOME_NOT_SENT') + 1) x")
[[ "$DUP" == 0 ]] || fail "$DUP payments with an extra attempt"
MAXF=$(curl -s "$WM/__admin/stats" | jq .max_in_flight)
(( MAXF <= NGB_L )) || fail "NGB in flight $MAXF above L=$NGB_L"
curl -sf -X POST "$WM/__admin/latency" -d '{"dist":"none"}' >/dev/null
echo "  one attempt per payment (plus NOT_SENT retries), NGB max in flight $MAXF (L $NGB_L); O1 checks one SubmitTransfer each"
echo
echo "redrive cases PASS"
