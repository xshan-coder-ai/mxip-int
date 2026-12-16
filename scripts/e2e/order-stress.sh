#!/usr/bin/env bash
# Outbox order stress (M27; oracle O24, D-023): the race behind the M26 defect, provoked on purpose. A burst of N
# accepts straight to MXTL fills the dispatch gate's line (compose L = 8); with NGB answering in UNIFORM ms, eight
# outcomes finish at once and each pumps the oldest waiting payment, and the line outlasts the quick re-drive's 30 s, so
# its lost-trigger re-drives and gate pumps hit the same waiting payments too. Every extra trigger takes the
# trigger-insert lock (lockTriggerInserts); a sampler counts the moments an inserter had to wait for it (the race window,
# exercised). Pass: every payment COMPLETED with one attempt, every outbox row published, and per payment in id order;
# NGB in flight <= L. The nightly oracle (O1-O32, incl. O24 over the whole run) runs after this step.
# Usage: ORDER_STRESS=2400 ORDER_LATENCY=uniform:20:150 scripts/e2e/order-stress.sh   (writes soak-out/order-stress.json)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_DIR="$ROOT/deploy/compose"
OUT="${SOAK_OUT:-$ROOT/soak-out}"; mkdir -p "$OUT"
MXTL="http://localhost:8080"
WM="http://localhost:8089"
N="${ORDER_STRESS:-2400}"
LAT="${ORDER_LATENCY:-uniform:20:150}"
NGB_L="${NGB_L:-8}"
PREFIX="OS-$(date +%s)"
LOCK_KEY=5573297251264442934                     # LedgerRepository.lockTriggerInserts
CLASSID=$(( LOCK_KEY >> 32 )); OBJID=$(( LOCK_KEY & 0xFFFFFFFF ))
log() { printf '\n== %s\n' "$*"; }
stop_sampler() {  # the psql \watch session: the host-side exec client and the psql inside the container
  [[ -n "${SAMPLER:-}" ]] || return 0
  pkill -f "psql -U mxtl_owner -d mxtl -At -q -f -" 2>/dev/null || true
  (cd "$COMPOSE_DIR" && docker compose exec -T postgres pkill -f "psql -U mxtl_owner -d mxtl -At -q" >/dev/null 2>&1) || true
  kill "$SAMPLER" 2>/dev/null || true; wait "$SAMPLER" 2>/dev/null || true; SAMPLER=""
}
sql() { (cd "$COMPOSE_DIR" && docker compose exec -T postgres psql -U mxtl_owner -d mxtl -At -c "$1"); }
result() { jq -nc "$@" > "$OUT/order-stress.json"; }
fail() {
  echo "ORDER STRESS FAILED: $*" >&2
  result --arg f "$*" '{failed: $f}'
  echo "states: $(sql "SELECT string_agg(state || ':' || n, ' ') FROM (SELECT state, count(*) n FROM mx_transaction WHERE op_payment_ref LIKE '$PREFIX-%' GROUP BY state) x")" >&2
  stop_sampler
  curl -s -X POST "$WM/__admin/latency" -d '{"dist":"none"}' >/dev/null || true
  exit 1
}
(( N > 0 )) || { echo "order stress skipped (ORDER_STRESS=0)"; result '{skipped: true}'; exit 0; }

IFS=: read -r dist a b <<<"$LAT"
case "$dist" in
  uniform) LJSON=$(jq -nc --argjson a "$a" --argjson b "$b" '{dist:"uniform", min_ms:$a, max_ms:$b, cap_ms:8000}') ;;
  fixed) LJSON=$(jq -nc --argjson a "$a" '{dist:"fixed", ms:$a, cap_ms:8000}') ;;
  *) fail "ORDER_LATENCY '$LAT': uniform:MIN:MAX | fixed:MS" ;;
esac

log "Outbox order stress: $N accepts into the gate (L $NGB_L), NGB latency $LAT"
curl -sf -X POST "$WM/__admin/latency" -d "$LJSON" >/dev/null || fail "could not set NGB latency"
curl -sf -X POST "$WM/__admin/stats/reset" >/dev/null
SAT0=$(curl -s "$MXTL/actuator/prometheus" | awk '$1 == "mx_dispatch_saturated_total" || index($1, "mx_dispatch_saturated_total{") == 1 {s += $2} END {print int(s)}')
# lock-wait sampler: one psql session, \watch every 0.2 s, one number per tick (inserters waiting on the trigger lock)
(cd "$COMPOSE_DIR" && printf "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND classid = %s AND objid = %s AND objsubid = 1 \\\\watch 0.2\n" "$CLASSID" "$OBJID" \
  | docker compose exec -T postgres psql -U mxtl_owner -d mxtl -At -q -f - > "$OUT/order-stress-locks.txt" 2>/dev/null) &
SAMPLER=$!
T0=$(date +%s)
docker run --rm --network host -v "$ROOT/tests/k6:/scripts:ro" grafana/k6:latest run --quiet /scripts/relay-throughput.js \
  -e MXTL="$MXTL" -e PREFIX="$PREFIX" -e N="$N" -e VUS=40 >/dev/null || fail "k6 burst"
ACCEPTED=$(sql "SELECT count(*) FROM mx_transaction WHERE op_payment_ref LIKE '$PREFIX-%'")
(( ACCEPTED == N )) || fail "$ACCEPTED of $N accepted"
PEAK=0; t=0
until [[ "$(sql "SELECT count(*) FROM mx_transaction WHERE op_payment_ref LIKE '$PREFIX-%' AND state <> 'COMPLETED'")" == 0 ]]; do
  w=$(sql "SELECT count(*) FROM mx_transaction WHERE op_payment_ref LIKE '$PREFIX-%' AND gate_waiting_since IS NOT NULL AND state = 'RECEIVED'")
  (( w > PEAK )) && PEAK=$w
  t=$((t+3)); (( t > 900 )) && fail "stress payments not all COMPLETED"; sleep 3
done
DRAIN=$(( $(date +%s) - T0 ))
t=0; until [[ "$(sql "SELECT count(*) FROM mx_outbox o JOIN mx_transaction x ON x.mx_txn_id = o.aggregate_id WHERE x.op_payment_ref LIKE '$PREFIX-%' AND o.published_at IS NULL")" == 0 ]]; do
  t=$((t+2)); (( t > 120 )) && fail "outbox rows of the stress payments still unpublished"; sleep 2; done
sleep 1; stop_sampler

IDS="SELECT mx_txn_id FROM mx_transaction WHERE op_payment_ref LIKE '$PREFIX-%'"
OOO=$(sql "SELECT count(*) FROM mx_outbox a JOIN mx_outbox b ON b.aggregate_id = a.aggregate_id AND b.id > a.id
           WHERE a.aggregate_id IN ($IDS) AND b.published_at < a.published_at")
GATE=$(sql "SELECT count(*) FROM mx_outbox WHERE aggregate_id IN ($IDS) AND payload->>'redrive' = 'gate'")
LOST=$(sql "SELECT count(*) FROM mx_outbox WHERE aggregate_id IN ($IDS) AND payload->>'redrive' = 'lost-trigger'")
D021=$(sql "SELECT count(*) FROM mx_outbox WHERE aggregate_id IN ($IDS) AND payload->>'redrive' = 'true'")
MULTI=$(sql "SELECT count(*) FROM (SELECT aggregate_id FROM mx_outbox WHERE aggregate_id IN ($IDS) AND payload ? 'redrive'
             GROUP BY aggregate_id HAVING count(*) > 1) x")
DUP=$(sql "SELECT count(*) FROM (SELECT j.mx_txn_id FROM mx_journal j WHERE j.mx_txn_id IN ($IDS) AND j.entry_type = 'ATTEMPT_STARTED'
           GROUP BY j.mx_txn_id HAVING count(*) > 1 + (SELECT count(*) FROM mx_journal k WHERE k.mx_txn_id = j.mx_txn_id AND k.entry_type = 'OUTCOME_NOT_SENT')) x")
WAIT_TICKS=$(grep -cE '^[1-9][0-9]*$' "$OUT/order-stress-locks.txt" || true)
WAIT_MAX=$(sort -n "$OUT/order-stress-locks.txt" 2>/dev/null | tail -1); WAIT_MAX=${WAIT_MAX:-0}
TICKS=$(grep -cE '^[0-9]+$' "$OUT/order-stress-locks.txt" || true)
MAXF=$(curl -s "$WM/__admin/stats" | jq .max_in_flight)
SAT=$(( $(curl -s "$MXTL/actuator/prometheus" | awk '$1 == "mx_dispatch_saturated_total" || index($1, "mx_dispatch_saturated_total{") == 1 {s += $2} END {print int(s)}') - SAT0 ))
curl -s -X POST "$WM/__admin/latency" -d '{"dist":"none"}' >/dev/null

echo "  $N accepted, all COMPLETED ${DRAIN}s after the burst began; gate line peaked at $PEAK (gate refusals $SAT)"
echo "  extra triggers: $GATE gate pumps, $LOST quick re-drives, $D021 D-021 re-drives; $MULTI payments got more than one"
echo "  trigger-insert lock: an inserter waited in $WAIT_TICKS of $TICKS samples (max $WAIT_MAX at once)"
echo "  out-of-order outbox pairs: $OOO; extra attempts: $DUP; NGB max in flight $MAXF (L $NGB_L)"
result --argjson n "$N" --argjson drain "$DRAIN" --argjson peak "$PEAK" --argjson sat "$SAT" --argjson gate "$GATE" \
  --argjson lost "$LOST" --argjson d021 "$D021" --argjson multi "$MULTI" --argjson waits "$WAIT_TICKS" --argjson ticks "$TICKS" \
  --argjson waitmax "$WAIT_MAX" --argjson ooo "$OOO" --argjson dup "$DUP" --argjson maxf "$MAXF" --argjson l "$NGB_L" --arg lat "$LAT" \
  '{payments: $n, ngb_latency: $lat, drain_s: $drain, gate_line_peak: $peak, gate_refusals: $sat, gate_pumps: $gate,
    quick_redrives: $lost, d021_redrives: $d021, payments_multi_trigger: $multi, lock_wait_samples: $waits,
    samples: $ticks, lock_waiters_max: $waitmax, out_of_order_pairs: $ooo, extra_attempts: $dup,
    ngb_max_in_flight: $maxf, ngb_limit: $l}'
(( OOO == 0 )) || fail "$OOO outbox rows published before an earlier row of the same payment (O24)"
(( DUP == 0 )) || fail "$DUP payments with an extra attempt"
(( MAXF <= NGB_L )) || fail "NGB in flight $MAXF above L=$NGB_L"
(( TICKS > 0 )) || fail "lock-wait sampler recorded nothing"
echo
echo "order stress PASS"
