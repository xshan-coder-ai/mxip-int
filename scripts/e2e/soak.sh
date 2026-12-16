#!/usr/bin/env bash
# Nightly soak (M17; CH-57 nightly 1,000-run parity, D-CH52-1). Runs after run.sh on the live compose stack:
#   1 payments  k6 through the gateway: PAYMENTS payments (accept 202 PENDING, byte-identical replay, key reuse 422,
#               missing key 400, each converges to COMPLETED); accept p95 and throughput from k6 and the ledger
#   1b open    open model (CH-52 §3.2): POST at OPEN_RATE/s and GET at OPEN_GET_RATE/s for OPEN_DURATION (k6
#               constant-arrival-rate, tests/k6/payments-open.js); no dropped iteration, accept p95/p99 and error-rate
#               thresholds, achieved rate within 2 % of the target, every accepted payment COMPLETED (OPEN_RATE=0 skips)
#   1c ramp    RAMP_TARGET POST/s stepped 25/50/75/100/120 % (k6 ramping-arrival-rate, tests/k6/payments-ramp.js),
#               each step's warm-up discarded; per step offered/accepted/completed rate and accept p95; the knee
#               (RAMP_TARGET=0 skips). NGB mock latency NGB_LATENCY (none | fixed:MS | uniform:MIN:MAX |
#               lognormal:MEDIAN:SIGMA, capped below MI's read timeout) during 1c and 1d
#   1d spike   BASE (target/4) -> SPIKE_RATE (default 2 x target) for 30 s -> BASE; per phase p95, recovery time
#               Both: every accepted payment COMPLETED, error rate below 1 %, NGB's in-flight maximum <= NGB_L
#   2 fee sagas FEE_SAGAS fee quotes paid through the gateway, each REGISTERED with one RegisterFeePaid
#   3 faults    FAULT_ROUNDS rounds of scripts/e2e/fault-cases.sh (A refused, B reply lost, C reply late, D business
#               fault), each asserting one SubmitTransfer per e2e_id
#   4 summary   soak-out/summary.json and summary.md: throughput, accept p95, UNKNOWN resolution times, states
# The oracle (O1-O30) runs after this script in the workflow; its result is added to the summary there.
#   PAYMENTS=1000 FEE_SAGAS=20 FAULT_ROUNDS=5 VUS=10 scripts/e2e/soak.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_DIR="$ROOT/deploy/compose"
OUT="${SOAK_OUT:-$ROOT/soak-out}"
PAYMENTS="${PAYMENTS:-1000}"
FEE_SAGAS="${FEE_SAGAS:-$(( PAYMENTS / 50 > 0 ? PAYMENTS / 50 : 1 ))}"
FAULT_ROUNDS="${FAULT_ROUNDS:-$(( PAYMENTS / 200 > 0 ? PAYMENTS / 200 : 1 ))}"
VUS="${VUS:-10}"
OPEN_RATE="${OPEN_RATE:-10}"
OPEN_DURATION="${OPEN_DURATION:-3m}"
OPEN_GET_RATE="${OPEN_GET_RATE:-$(( OPEN_RATE / 2 > 0 ? OPEN_RATE / 2 : 1 ))}"
RAMP_TARGET="${RAMP_TARGET:-16}"
SPIKE_RATE="${SPIKE_RATE:-$(( RAMP_TARGET * 2 ))}"
NGB_LATENCY="${NGB_LATENCY:-lognormal:150:0.6}"
NGB_L="${NGB_L:-8}"   # M20: the compose dispatch gate (MXTL_DISPATCH_MAXINFLIGHT) enforces it
WM="http://localhost:8089"
GW="https://localhost:8243"
MXTL="http://localhost:8080"
CPR="http://localhost:8091"
RUN=$(date -u +%Y%m%d%H%M%S)
PREFIX="SOAK-$RUN"
mkdir -p "$OUT"; chmod 777 "$OUT"   # the k6 container (another uid) writes its summary here
log() { printf '\n== %s\n' "$*"; }
sql() { (cd "$COMPOSE_DIR" && docker compose exec -T postgres psql -U mxtl_owner -d mxtl -At -c "$1"); }
fail() { echo "SOAK FAILED: $*" >&2; echo "{\"failed\": $(jq -Rn --arg m "$*" '$m')}" > "$OUT/failure.json"; exit 1; }
token() {  # fresh partner token (the run's tokens live one hour)
  local t; t=$(curl -sk -u "$(cat "$COMPOSE_DIR/.e2e/partner-client")" -d 'grant_type=client_credentials' \
    https://localhost:9443/oauth2/token | jq -r .access_token)
  [[ -n "$t" && "$t" != null ]] || fail "could not mint a partner token"
  printf '%s' "$t" > "$COMPOSE_DIR/.e2e/partner-token"
  TOKEN="$t"
}
START_TS=$(sql "SELECT to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"')")
echo "soak $PREFIX: payments=$PAYMENTS open=${OPEN_RATE}/s x $OPEN_DURATION fee_sagas=$FEE_SAGAS fault_rounds=$FAULT_ROUNDS vus=$VUS start=$START_TS"

# ---------------------------------------------------------------------------------------------------- 1 payments
log "1 payments: $PAYMENTS through the gateway (k6, $VUS VUs)"
token
T0=$(date +%s)
docker run --rm --network host -v "$ROOT/tests/k6:/scripts:ro" -v "$OUT:/out" grafana/k6:latest run /scripts/payments-smoke.js \
  -e BASE_URL="$GW/payments/v1" -e TOKEN="$TOKEN" -e INSECURE=1 -e VUS="$VUS" -e ITERATIONS="$PAYMENTS" \
  -e POLL_SECONDS=180 -e REF_PREFIX="$PREFIX" -e P99_MS=5000 -e ACCEPT_P95_MS=3000 \
  --summary-export /out/k6-summary.json --quiet || fail "k6 payments run failed (see k6 output)"
T1=$(date +%s)
read -r N_ACC N_DONE FIRST_MS LAST_MS <<<"$(sql "
  SELECT count(DISTINCT t.mx_txn_id), count(DISTINCT t.mx_txn_id) FILTER (WHERE t.state IN ('COMPLETED','SETTLED')),
         (extract(epoch FROM min(t.created_at)) * 1000)::bigint,
         (extract(epoch FROM max(j.recorded_at)) * 1000)::bigint
    FROM mx_transaction t LEFT JOIN mx_journal j ON j.mx_txn_id = t.mx_txn_id AND j.to_state = 'COMPLETED'
   WHERE t.op_payment_ref LIKE '$PREFIX-%'" | tr '|' ' ')"
[[ "$N_ACC" == "$PAYMENTS" ]] || fail "$N_ACC of $PAYMENTS payments accepted"
[[ "$N_DONE" == "$PAYMENTS" ]] || fail "$N_DONE of $PAYMENTS payments COMPLETED"
echo "  $PAYMENTS accepted and COMPLETED in $((T1 - T0)) s"

# ---------------------------------------------------------------------------------------------------- 1b open model
OPEN_JSON='{"skipped": true}'
if (( OPEN_RATE > 0 )); then
  log "1b open model: POST ${OPEN_RATE}/s and GET ${OPEN_GET_RATE}/s for $OPEN_DURATION (constant-arrival-rate)"
  token
  OPREFIX="OPEN-$RUN"
  case "$OPEN_DURATION" in *m) DUR_S=$(( ${OPEN_DURATION%m} * 60 )) ;; *s) DUR_S=${OPEN_DURATION%s} ;; *) DUR_S=$OPEN_DURATION ;; esac
  O0=$(date +%s)
  docker run --rm --network host -v "$ROOT/tests/k6:/scripts:ro" -v "$OUT:/out" grafana/k6:latest run /scripts/payments-open.js \
    -e BASE_URL="$GW/payments/v1" -e TOKEN="$TOKEN" -e INSECURE=1 -e RATE="$OPEN_RATE" -e GET_RATE="$OPEN_GET_RATE" \
    -e DURATION="$OPEN_DURATION" -e REF_PREFIX="$OPREFIX" --summary-export /out/k6-open-summary.json --quiet \
    || fail "open-model run failed its thresholds (dropped iterations, latency or errors; see k6 output)"
  O1=$(date +%s)
  POSTS=$(jq '.metrics.open_posts.count // 0' "$OUT/k6-open-summary.json")
  ACHIEVED=$(jq -n --argjson p "$POSTS" --argjson d "$DUR_S" '($p / $d) * 100 | round / 100')
  jq -n --argjson a "$ACHIEVED" --argjson r "$OPEN_RATE" '$a >= $r * 0.98' | grep -q true \
    || fail "achieved POST rate $ACHIEVED/s below 98 % of the $OPEN_RATE/s target (void run, CH-52 §3.2)"
  EXPECT=$(( POSTS + 5 ))                       # plus the GET scenario's seed payments
  t=0
  until [[ "$(sql "SELECT count(*) FROM mx_transaction WHERE op_payment_ref LIKE '$OPREFIX-%' AND state = 'COMPLETED'")" == "$EXPECT" ]]; do
    t=$((t+5)); (( t > 600 )) && fail "open-model payments not all COMPLETED: $(sql "SELECT string_agg(state || ':' || n, ' ') FROM (SELECT state, count(*) n FROM mx_transaction WHERE op_payment_ref LIKE '$OPREFIX-%' GROUP BY state) x")"
    sleep 5
  done
  [[ "$(sql "SELECT count(*) FROM mx_transaction WHERE op_payment_ref LIKE '$OPREFIX-%'")" == "$EXPECT" ]] || fail "open-model payment count"
  DRAIN=$(sql "SELECT round(extract(epoch FROM max(j.recorded_at)) - $O1) FROM mx_journal j JOIN mx_transaction t ON t.mx_txn_id = j.mx_txn_id
               WHERE t.op_payment_ref LIKE '$OPREFIX-%' AND j.to_state = 'COMPLETED'")
  OPEN_JSON=$(jq -n --slurpfile k "$OUT/k6-open-summary.json" --argjson rate "$OPEN_RATE" --argjson get "$OPEN_GET_RATE" \
    --argjson dur "$DUR_S" --argjson posts "$POSTS" --argjson achieved "$ACHIEVED" --argjson drain "${DRAIN:-0}" '
    ($k[0].metrics) as $m |
    { target_rate: $rate, get_rate: $get, duration_s: $dur, posts: $posts, achieved_rate: $achieved,
      dropped_iterations: ($m.dropped_iterations.count // 0),
      accept_p95_ms: ($m["http_req_duration{scenario:post_payments}"]["p(95)"] // null | if . then (. * 10 | round / 10) else . end),
      accept_p99_ms: ($m["http_req_duration{scenario:post_payments}"]["p(99)"] // null | if . then (. * 10 | round / 10) else . end),
      accept_error_rate: ($m["http_req_failed{scenario:post_payments}"].value // 0),
      get_p95_ms: ($m["http_req_duration{scenario:get_status}"]["p(95)"] // null | if . then (. * 10 | round / 10) else . end),
      completed: true, drain_after_load_s: $drain }')
  echo "  $POSTS POSTs at ${ACHIEVED}/s (target ${OPEN_RATE}/s), all COMPLETED; drained ${DRAIN}s after the load ended"
fi

# ---------------------------------------------------------------------------------------------------- 1c/1d ramp, spike
latency_json() {  # NGB_LATENCY spec -> mock JSON
  IFS=: read -r d a b <<<"$1"
  case "$d" in
    none) echo '{"dist":"none"}' ;;
    fixed) jq -nc --argjson a "$a" '{dist:"fixed", ms:$a, cap_ms:8000}' ;;
    uniform) jq -nc --argjson a "$a" --argjson b "$b" '{dist:"uniform", min_ms:$a, max_ms:$b, cap_ms:8000}' ;;
    lognormal) jq -nc --argjson a "$a" --argjson b "$b" '{dist:"lognormal", median_ms:$a, sigma:$b, cap_ms:8000}' ;;
    *) fail "NGB_LATENCY '$1': none | fixed:MS | uniform:MIN:MAX | lognormal:MEDIAN:SIGMA" ;;
  esac
}
# reads the whole scrape: an early awk exit makes curl fail with SIGPIPE under pipefail (M23: larger histograms)
metric() { curl -s "$MXTL/actuator/prometheus" | awk -v m="$1" '!f && ($1 == m || index($1, m "{") == 1) {v = int($2); f = 1} END {if (f) print v}'; }
load_phase() {  # mode prefix extra-k6-env... -> sets LOAD_JSON
  local mode="$1" prefix="$2"; shift 2
  token
  local sat0; sat0=$(metric mx_dispatch_saturated_total); sat0=${sat0:-0}
  curl -sf -X POST "$WM/__admin/stats/reset" >/dev/null
  rm -f "$OUT/hops-$mode.jsonl"            # M23: MXTL/MI histograms + runner CPU every 2 s during the run
  python3 "$ROOT/scripts/e2e/hop_sampler.py" "$OUT/hops-$mode.jsonl" "$MXTL" "${MI_METRICS:-http://localhost:9201}" 2 &
  local sampler=$!
  docker run --rm --network host -v "$ROOT/tests/k6:/scripts:ro" -v "$OUT:/out" grafana/k6:latest run /scripts/payments-ramp.js \
    -e BASE_URL="$GW/payments/v1" -e TOKEN="$TOKEN" -e INSECURE=1 -e MODE="$mode" -e REF_PREFIX="$prefix" "$@" \
    --summary-export "/out/k6-$mode-summary.json" > "$OUT/k6-$mode.log" 2>&1 \
    || { kill "$sampler" 2>/dev/null; tail -30 "$OUT/k6-$mode.log"; fail "$mode run failed its thresholds (error rate; see k6-$mode.log)"; }
  sleep 3; kill "$sampler" 2>/dev/null; wait "$sampler" 2>/dev/null || true
  local t0; t0=$(grep -o 'LOAD_T0_MS=[0-9]*' "$OUT/k6-$mode.log" | head -1 | cut -d= -f2)
  [[ -n "$t0" ]] || fail "$mode: no LOAD_T0_MS in the k6 output"
  local n t=0
  n=$(sql "SELECT count(*) FROM mx_transaction WHERE op_payment_ref LIKE '$prefix-%'")
  until [[ "$(sql "SELECT count(*) FROM mx_transaction WHERE op_payment_ref LIKE '$prefix-%' AND state = 'COMPLETED'")" == "$n" ]]; do
    t=$((t+5)); (( t > 900 )) && fail "$mode payments not all COMPLETED: $(sql "SELECT string_agg(state || ':' || c, ' ') FROM (SELECT state, count(*) c FROM mx_transaction WHERE op_payment_ref LIKE '$prefix-%' GROUP BY state) x")"
    sleep 5
  done
  sql "SELECT (extract(epoch FROM t.created_at) * 1000)::bigint || ',' || coalesce((SELECT (extract(epoch FROM min(j.recorded_at)) * 1000)::bigint::text
         FROM mx_journal j WHERE j.mx_txn_id = t.mx_txn_id AND j.to_state = 'COMPLETED'), '')
       FROM mx_transaction t WHERE t.op_payment_ref LIKE '$prefix-%'" > "$OUT/$mode-payments.csv"
  local stats; stats=$(curl -s "$WM/__admin/stats")
  local maxf; maxf=$(jq '.max_in_flight' <<<"$stats")
  (( maxf <= NGB_L )) || fail "$mode: $maxf SubmitTransfer calls in flight at NGB, above L=$NGB_L (D-CH52-1)"
  LOAD_JSON=$(python3 "$ROOT/scripts/e2e/load_report.py" "$mode" "$OUT/k6-$mode-summary.json" "$OUT/$mode-payments.csv" "$t0" "$LOAD_PARAMS" "$OUT/hops-$mode.jsonl" \
    | jq -c --argjson n "$n" --argjson maxf "$maxf" --arg lat "$NGB_LATENCY" --argjson l "$NGB_L" \
        --argjson sat "$(( $(metric mx_dispatch_saturated_total || echo 0) - sat0 ))" \
        '. + {payments: $n, all_completed: true, ngb_max_in_flight: $maxf, ngb_limit: $l, dispatch_saturated: $sat, ngb_latency: $lat}')
}
RAMP_JSON='{"skipped": true}'; SPIKE_JSON='{"skipped": true}'
if (( RAMP_TARGET > 0 )); then
  curl -sf -X POST "$WM/__admin/latency" -d "$(latency_json "$NGB_LATENCY")" >/dev/null || fail "could not set NGB latency"
  log "1c ramp: ${RAMP_TARGET}/s target, steps 25/50/75/100/120 %, NGB latency $NGB_LATENCY"
  RATES=$(for p in 25 50 75 100 120; do echo $(( (RAMP_TARGET * p + 50) / 100 > 0 ? (RAMP_TARGET * p + 50) / 100 : 1 )); done | paste -sd, -)
  LOAD_PARAMS=$(jq -nc --argjson r "[$RATES]" '{rates: $r, steps: [25,50,75,100,120], ramp_up_s: 10, step_s: 60, warmup_s: 15}')
  load_phase ramp "RAMP-$RUN" -e TARGET="$RAMP_TARGET" -e STEPS=25,50,75,100,120 -e RAMP_UP_S=10 -e STEP_S=60 -e WARMUP_S=15
  RAMP_JSON="$LOAD_JSON"
  jq -r '.steps[] | "  \(.step) \(.pct)%: offered \(.offered_per_s)/s accepted \(.accepted_per_s)/s completed \(.completed_per_s)/s p95 \(.accept_p95_ms) ms"' <<<"$RAMP_JSON"
  jq -r '.steps[] | .hops as $h | "     hops \(.step): MI \(if $h.mi_p95_ms == null then ($h.mi_note // "-") else "\($h.mi_p95_ms)\($h.mi_note // "")" end) ms, MXTL \($h.mxtl_http_p95_ms // "-") ms, tx \($h.mxtl_tx_p95_ms // "-") ms, pool \($h.pool_acquire_p95_ms // "-") ms (pending max \($h.pool_pending_max // "-")), APIM+MI est \($h.apim_mi_est_p95_ms // "-") ms; GC \($h.gc_pause_ms // "-") ms (max \($h.gc_pause_max_ms // "-")); CPU busy \($h.cpu_busy_pct // "-")% iowait \($h.cpu_iowait_pct // "-")% steal \($h.cpu_steal_pct // "-")%; top \($h.top_containers // "-"); sampler gap max \($h.sampler_max_gap_ms // "-") ms; PG checkpoints \($h.pg_checkpoints // "-") (buffers \($h.pg_ckpt_buffers // "-"), writing \($h.pg_ckpt_write_ms // "-") ms), WAL \($h.pg_wal_mb // "-") MB, FPI \($h.pg_wal_fpi_pct // "-")%"' <<<"$RAMP_JSON"
  [[ "$(jq -r '.latency_rise // empty' <<<"$RAMP_JSON")" ]] && echo "  latency rise not attributed to MX (runner): $(jq -c .latency_rise <<<"$RAMP_JSON")"
  echo "  knee: $(jq -c .knee <<<"$RAMP_JSON"); NGB max in flight $(jq .ngb_max_in_flight <<<"$RAMP_JSON") (L $NGB_L); gate refusals $(jq .dispatch_saturated <<<"$RAMP_JSON")"

  BASE_RATE=$(( RAMP_TARGET / 4 > 0 ? RAMP_TARGET / 4 : 1 ))
  log "1d spike: ${BASE_RATE}/s -> ${SPIKE_RATE}/s for 30 s -> ${BASE_RATE}/s"
  LOAD_PARAMS=$(jq -nc --argjson b "$BASE_RATE" --argjson s "$SPIKE_RATE" '{base: $b, spike: $s, base_s: 60, spike_s: 30}')
  load_phase spike "SPIKE-$RUN" -e TARGET="$RAMP_TARGET" -e BASE="$BASE_RATE" -e SPIKE="$SPIKE_RATE" -e BASE_S=60 -e SPIKE_S=30
  SPIKE_JSON="$LOAD_JSON"
  echo "  spike p95 $(jq '.phases.spike.accept_p95_ms' <<<"$SPIKE_JSON") ms (base $(jq '.phases.base1.accept_p95_ms' <<<"$SPIKE_JSON") ms); recovery $(jq .recovery_s <<<"$SPIKE_JSON") s; NGB max in flight $(jq .ngb_max_in_flight <<<"$SPIKE_JSON") (L $NGB_L); gate refusals $(jq .dispatch_saturated <<<"$SPIKE_JSON")"
  jq -r '.phases | to_entries[] | .key as $p | .value.hops as $h | "     hops \($p): k6 \(.value.accept_p95_ms) ms, APIM+MI est \($h.apim_mi_est_p95_ms // "-") ms, MI \(if $h.mi_p95_ms == null then ($h.mi_note // "-") else "\($h.mi_p95_ms)\($h.mi_note // "")" end) ms, MXTL \($h.mxtl_http_p95_ms // "-") ms, tx \($h.mxtl_tx_p95_ms // "-") ms, pool \($h.pool_acquire_p95_ms // "-") ms; GC \($h.gc_pause_ms // "-") ms; CPU busy \($h.cpu_busy_pct // "-")% iowait \($h.cpu_iowait_pct // "-")% steal \($h.cpu_steal_pct // "-")%; top \($h.top_containers // "-"); PG checkpoints \($h.pg_checkpoints // "-") (writing \($h.pg_ckpt_write_ms // "-") ms), WAL \($h.pg_wal_mb // "-") MB, FPI \($h.pg_wal_fpi_pct // "-")%"' <<<"$SPIKE_JSON"
  curl -sf -X POST "$WM/__admin/latency" -d '{"dist":"none"}' >/dev/null
fi

# ---------------------------------------------------------------------------------------------------- 2 fee sagas
log "2 fee sagas: $FEE_SAGAS quoted, paid and REGISTERED"
token
S0=$(date +%s)
SAGAS=()
for i in $(seq 1 "$FEE_SAGAS"); do
  P="PMT-$RUN-$i"
  qs=$(curl -sk -o /tmp/soak.q -w '%{http_code}' "$GW/permits/v1/$P/fee" -H "Authorization: Bearer $TOKEN")
  [[ "$qs" == 200 ]] || fail "quote $P: $qs $(head -c 300 /tmp/soak.q)"
  body=$(jq -nc --arg a "$(jq -r .amount /tmp/soak.q)" --arg r "FEE-$P" --arg q "$(jq -r .quote_id /tmp/soak.q)" \
    '{op_payment_ref:$r, amount:$a, currency:"IQD", creditor:{ngb_account:"NGB0012345678"}, purpose:"PERMIT_FEE", quote_id:$q}')
  r=$(curl -sk -w '\n%{http_code}' -X POST "$GW/payments/v1/" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
    -H "Idempotency-Key: $(cat /proc/sys/kernel/random/uuid)" -d "$body")
  [[ "$(tail -1 <<<"$r")" == 202 ]] || fail "fee payment $P: $(tail -1 <<<"$r")"
  SAGAS+=("$(head -1 <<<"$r" | jq -r .mx_txn_id)")
done
t=0
until [[ "$(sql "SELECT count(*) FROM mx_saga WHERE state = 'REGISTERED' AND mx_txn_id IN ($(printf "'%s'," "${SAGAS[@]}" | sed 's/,$//'))")" == "$FEE_SAGAS" ]]; do
  t=$((t+5)); (( t > 600 )) && fail "fee sagas not all REGISTERED: $(sql "SELECT string_agg(state || ':' || n, ' ') FROM (SELECT state, count(*) n FROM mx_saga WHERE mx_txn_id IN ($(printf "'%s'," "${SAGAS[@]}" | sed 's/,$//')) GROUP BY state) x")"
  sleep 5
done
REG_CALLS=$(curl -s "$CPR/__admin/calls" | jq --arg p "PMT-$RUN-" '[.calls[] | select(.op == "QuoteFee" and ((.permit_id // "") | startswith($p)))] | length')
[[ "$REG_CALLS" == "$FEE_SAGAS" ]] || fail "$REG_CALLS QuoteFee calls for $FEE_SAGAS quotes"
S1=$(date +%s)
echo "  $FEE_SAGAS sagas REGISTERED in $((S1 - S0)) s"

# ---------------------------------------------------------------------------------------------------- 3 faults
log "3 faults: $FAULT_ROUNDS rounds of cases A-D"
F0=$(date +%s)
for r in $(seq 1 "$FAULT_ROUNDS"); do
  token
  echo "--- round $r"
  "$ROOT/scripts/e2e/fault-cases.sh" > "$OUT/fault-round-$r.log" 2>&1 || { tail -40 "$OUT/fault-round-$r.log"; fail "fault round $r"; }
  grep -E '^== Case|after [0-9]+s' "$OUT/fault-round-$r.log" | tr '\n' ' ' | cut -c1-240; echo
  sleep 2
done
F1=$(date +%s)

# ---------------------------------------------------------------------------------------------------- 4 summary
log "4 summary"
UNK=$(sql "
  WITH u AS (SELECT mx_txn_id, recorded_at t0 FROM mx_journal WHERE to_state = 'UNKNOWN' AND recorded_at >= TIMESTAMPTZ '$START_TS'),
       r AS (SELECT u.t0, (SELECT min(j.recorded_at) FROM mx_journal j WHERE j.mx_txn_id = u.mx_txn_id
                            AND j.from_state = 'UNKNOWN' AND j.recorded_at >= u.t0) t1 FROM u)
  SELECT json_build_object('entered', count(*), 'resolved', count(t1),
           'p50_s', round(CAST(percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM t1 - t0)) AS numeric), 1),
           'p95_s', round(CAST(percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM t1 - t0)) AS numeric), 1),
           'max_s', round(CAST(max(extract(epoch FROM t1 - t0)) AS numeric), 1)) FROM r")
STATES=$(sql "SELECT coalesce(json_object_agg(state, n), '{}') FROM (SELECT state, count(*) n FROM mx_transaction
              WHERE created_at >= TIMESTAMPTZ '$START_TS' GROUP BY state) x")
K6="$OUT/k6-summary.json"
jq -n --arg prefix "$PREFIX" --arg start "$START_TS" --argjson payments "$PAYMENTS" --argjson fee "$FEE_SAGAS" \
  --argjson rounds "$FAULT_ROUNDS" --argjson vus "$VUS" --argjson k6dur "$((T1 - T0))" \
  --argjson first "$FIRST_MS" --argjson last "$LAST_MS" --argjson sagadur "$((S1 - S0))" --argjson faultdur "$((F1 - F0))" \
  --argjson unk "$UNK" --argjson states "$STATES" --argjson open "$OPEN_JSON" --argjson ramp "$RAMP_JSON" --argjson spike "$SPIKE_JSON" --slurpfile k6 "$K6" '
  ($k6[0].metrics) as $m |
  { run: $prefix, started: $start, payments: $payments, fee_sagas: $fee, fault_rounds: $rounds, vus: $vus,
    accept_p95_ms: ($m["http_req_duration{name:accept}"]["p(95)"] // null | if . then (. * 10 | round / 10) else . end),
    accept_avg_ms: ($m["http_req_duration{name:accept}"].avg // null | if . then (. * 10 | round / 10) else . end),
    k6_checks_failed: ($m.checks.fails // null),
    k6_duration_s: $k6dur,
    accepted_per_s: (($payments / $k6dur) * 100 | round / 100),
    completed_per_s: (($payments / ((($last - $first) / 1000) | if . < 1 then 1 else . end)) * 100 | round / 100),
    fee_sagas_duration_s: $sagadur, fault_rounds_duration_s: $faultdur,
    unknown_resolution: $unk, open_model: $open, ramp: $ramp, spike: $spike, states_since_start: $states }' > "$OUT/summary.json"
cat "$OUT/summary.json"
echo
echo "soak PASS (oracle follows)"
