#!/usr/bin/env bash
# M13/M14 CPR operating windows on the live compose stack (before saga-recon-cases.sh, so the fee payment is in the
# lab settlement file). CH-43 D-CH43-2, T43-04, T43-05; CH-45 TBL-CH45-10; Q-065 (3). Lab drain margin 0 s, test
# permit CPR-TEST-PERMIT, probe interval 5 s.
#   K1 the calendar changes four-eyes: without tokens 401, one person 422, two people 201
#   K2 a fee quote inside the window: 503 cpr-window with Retry-After, CPR not called, nothing recorded
#   K3 a fee payment (quoted before the window) COMPLETED inside it: saga PAID, step HELD, clock paused, no CPR call
#   K4 the window is cancelled four-eyes (shorten to a later end 422); the first two test-permit calls fail: the step
#      stays HELD; after an OK call: clock resumed, step released, one RegisterFeePaid, REGISTERED
#   K5 a future window shortened then cancelled four-eyes; cancel again 409
#   K6 quote cut-off (CH-45 §3): a window starting in 20 min (within quote validity 30 min + lab resolution bound 2 min)
#      refuses a new quote (503 cpr-window, Retry-After until it ends); cancelled, the quote is given
#   K7 overrun (lab grace 20 s): every test-permit call fails -> CPR_WINDOW_OVERRUN, mx_cpr_window_overrun 1 and
#      mx_cpr_held_steps >= 1 (the CprWindowOverrun alert condition), step still HELD; CPR answers again -> released,
#      REGISTERED, both gauges back to 0
set -euo pipefail
source "$(dirname "$0")/approval.sh"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_DIR="$ROOT/deploy/compose"
TOKEN="$(cat "$COMPOSE_DIR/.e2e/partner-token")"
GW="https://localhost:8243"
MXTL="http://localhost:8080"
CPR="http://localhost:8091"
TEST_PERMIT="CPR-TEST-PERMIT"
RUN=$(date -u +%H%M%S)
log() { printf '\n== %s\n' "$*"; }
sql() { (cd "$COMPOSE_DIR" && docker compose exec -T postgres psql -U mxtl_owner -d mxtl -At -c "$1"); }
fail() {
  echo "CASE FAILED: $*" >&2
  echo "saga journal: $(sql "SELECT string_agg(entry_type || coalesce('>' || to_state, ''), ' ' ORDER BY id) FROM mx_saga_journal WHERE saga_id = '${SAGA:-x}'" 2>/dev/null)"
  echo "probes: $(sql "SELECT string_agg(probe_id || ':' || coalesce(result, 'open'), ' ' ORDER BY probe_id) FROM mx_cpr_probe" 2>/dev/null)"
  echo "last response: $(head -c 400 /tmp/cw.body 2>/dev/null)"
  (cd "$COMPOSE_DIR" && docker compose logs --no-color --since 5m mi) | grep -E 'cpr-probe|permit-fee' | tail -10 || true
  exit 1
}
post() {  # status description path json [header...]
  local want="$1" what="$2" path="$3" json="$4"; shift 4
  local got; got=$(curl -s -o /tmp/cw.body -w '%{http_code}' -X POST "$MXTL$path" -H 'Content-Type: application/json' "$@" -d "$json")
  [[ "$got" == "$want" ]] || fail "$what: HTTP $got (expect $want)"; echo "  $what: $got"
}
four_eyes() {  # status description path json
  approval_args "$3" "$4"
  post "$1" "$2" "$3" "$4" "${APPROVAL_ARGS[@]}"
}
pay() {  # amount ref purpose quote_id -> mx_txn_id
  local body r
  body=$(jq -nc --arg a "$1" --arg r "$2" --arg p "$3" --arg q "$4" \
    '{op_payment_ref:$r, amount:$a, currency:"IQD", creditor:{ngb_account:"NGB0012345678"}, purpose:$p, quote_id:$q}')
  r=$(curl -sk -w '\n%{http_code}' -X POST "$GW/payments/v1/" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
    -H "Idempotency-Key: $(cat /proc/sys/kernel/random/uuid)" -d "$body")
  [[ "$(tail -1 <<<"$r")" == 202 ]] || fail "accept for $2 returned $(tail -1 <<<"$r"): $(head -1 <<<"$r")"
  head -1 <<<"$r" | jq -r .mx_txn_id
}
saga_state() { curl -s -H "$(RH)" "$MXTL/v1/sagas/$1" | jq -r .state; }
cpr_calls() { curl -s "$CPR/__admin/calls" | jq --arg o "$1" --arg s "$2" '[.calls[] | select(.op == $o and .business_ref == $s)] | length'; }
quote_calls() { curl -s "$CPR/__admin/calls" | jq --arg p "$1" '[.calls[] | select(.op == "QuoteFee" and .permit_id == $p)] | length'; }
journal() { sql "SELECT count(*) FROM mx_saga_journal WHERE saga_id = '$SAGA' AND entry_type = '$1'"; }
step() { sql "SELECT status || ':' || coalesce(held_reason,'-') FROM mx_saga_step WHERE saga_id = '$SAGA' ORDER BY step_id DESC LIMIT 1"; }
iso() { date -u -d "$1" +%Y-%m-%dT%H:%M:%SZ; }
# reads the whole scrape: an early awk exit makes curl fail with SIGPIPE under pipefail (M23: larger histograms)
metric() { curl -s "$MXTL/actuator/prometheus" | awk -v m="$1" '!f && ($1 == m || index($1, m "{") == 1) {v = int($2); f = 1} END {if (f) print v}'; }

P="PMT-$RUN-WIN"
QS=$(curl -sk -o /tmp/cw.body -w '%{http_code}' "$GW/permits/v1/$P/fee" -H "Authorization: Bearer $TOKEN")
[[ "$QS" == 200 ]] || fail "quote before the window: $QS"
QID=$(jq -r .quote_id /tmp/cw.body); AMT=$(jq -r .amount /tmp/cw.body)
echo "  quoted $P before the window: $QID"

START=$(iso '+3 seconds'); END=$(iso '+10 minutes')
WIN=$(jq -nc --arg s "$START" --arg e "$END" '{starts_at:$s, ends_at:$e, reason:"CPR maintenance (lab)", operator:"ops.a", approver:"ops.b"}')
log "K1 CPR window $START .. $END (four-eyes calendar)"
post 401 "window without tokens" /v1/cpr/windows "$WIN"
post 422 "window by one person" /v1/cpr/windows "$WIN" -H "X-MX-Operator: $(operator_jwt ops.a cpr.window calendar)" \
  -H "X-MX-Approval: $(approval_jwt ops.a ops-approver cpr.window calendar)"
four_eyes 201 "window (ops.a + ops.b)" /v1/cpr/windows "$WIN"
WID=$(jq -r .window_id /tmp/cw.body)
sleep 4

log "K2 fee quote inside the window: 503 cpr-window, Retry-After, CPR not called"
Q="PMT-$RUN-INWIN"
QS=$(curl -sk -D /tmp/cw.hdr -o /tmp/cw.body -w '%{http_code}' "$GW/permits/v1/$Q/fee" -H "Authorization: Bearer $TOKEN")
[[ "$QS" == 503 ]] || fail "quote inside the window returned $QS"
jq -e '.type | endswith("cpr-window")' /tmp/cw.body >/dev/null || fail "problem type: $(cat /tmp/cw.body)"
RA=$(grep -i '^retry-after:' /tmp/cw.hdr | tr -dc '0-9' || true)
[[ -n "$RA" ]] && (( RA > 60 )) || fail "Retry-After '$RA' (window ends in about 10 min); headers: $(tr -d '\r' < /tmp/cw.hdr | tr '\n' ' ')"
[[ "$(quote_calls "$Q")" == 0 ]] || fail "CPR QuoteFee called inside the window"
[[ "$(sql "SELECT count(*) FROM mx_quote WHERE permit_id = '$Q'")" == 0 ]] || fail "quote recorded inside the window"
echo "  503 cpr-window, Retry-After ${RA} s, no QuoteFee, nothing recorded"

log "K3 fee payment inside the window: step HELD, clock paused, CPR not called"
ID=$(pay "$AMT" "FEE-$P" PERMIT_FEE "$QID")
t=0; until SAGA=$(curl -s -H "$(RH)" "$MXTL/v1/sagas/by-payment/$ID" | jq -r .saga_id) && [[ "$SAGA" =~ ^[0-9A-Z]{26}$ ]]; do
  t=$((t+2)); (( t > 30 )) && fail "no saga for $ID"; sleep 2; done
t=0; until [[ "$(saga_state "$SAGA")" == PAID ]]; do t=$((t+2)); (( t > 60 )) && fail "saga not PAID ($(saga_state "$SAGA"))"; sleep 2; done
t=0; until [[ "$(journal CLOCK_PAUSED)" == 1 ]]; do t=$((t+2)); (( t > 20 )) && fail "clock not paused"; sleep 2; done
[[ "$(step)" == HELD:CPR_WINDOW ]] || fail "step: $(step)"
sleep 10
[[ "$(cpr_calls RegisterFeePaid "$SAGA")" == 0 ]] || fail "RegisterFeePaid inside the window"
echo "  saga $SAGA PAID, step HELD (CPR_WINDOW), clock paused, no RegisterFeePaid"

log "K4 cancel the window four-eyes; failing test-permit calls keep the step HELD; an OK call releases it"
LATER=$(jq -nc --arg e "$(iso '+20 minutes')" '{ends_at:$e, reason:"extend", operator:"ops.a", approver:"ops.b"}')
four_eyes 422 "shorten to a later end" "/v1/cpr/windows/$WID/shorten" "$LATER"
CANCEL='{"reason":"CPR back early (lab)","operator":"ops.a","approver":"ops.b"}'
post 422 "cancel by one person" "/v1/cpr/windows/$WID/cancel" "$CANCEL" \
  -H "X-MX-Operator: $(operator_jwt ops.a cpr.window "$WID")" -H "X-MX-Approval: $(approval_jwt ops.a ops-approver cpr.window "$WID")"
curl -sf -X POST "$CPR/__admin/fail-quote" -d "{\"permit_id\":\"$TEST_PERMIT\",\"count\":2}" >/dev/null
four_eyes 200 "cancel (ops.a + ops.b)" "/v1/cpr/windows/$WID/cancel" "$CANCEL"
CANCELLED_MS=$(sql "SELECT (extract(epoch FROM cancelled_at) * 1000)::bigint FROM mx_cpr_window WHERE window_id = $WID")
t=0; until [[ "$(sql "SELECT count(*) FROM mx_cpr_probe WHERE result = 'FAILED' AND completed_at >= to_timestamp($CANCELLED_MS / 1000.0)")" -ge 2 ]]; do
  t=$((t+3)); (( t > 120 )) && fail "two failed test-permit calls not seen"; sleep 3; done
[[ "$(step)" == HELD:CPR_WINDOW && "$(journal STEP_RELEASED)" == 0 ]] || fail "released after failed calls only: $(step)"
[[ "$(cpr_calls RegisterFeePaid "$SAGA")" == 0 ]] || fail "RegisterFeePaid before an OK test-permit call"
echo "  two failed test-permit calls after the end: step still HELD, no RegisterFeePaid"
t=0; until [[ "$(saga_state "$SAGA")" == REGISTERED ]]; do t=$((t+3)); (( t > 120 )) && fail "saga not REGISTERED ($(saga_state "$SAGA"))"; sleep 3; done
[[ "$(cpr_calls RegisterFeePaid "$SAGA")" == 1 ]] || fail "RegisterFeePaid calls: $(cpr_calls RegisterFeePaid "$SAGA")"
[[ "$(journal CLOCK_RESUMED)" == 1 && "$(journal STEP_RELEASED)" == 1 ]] || fail "resume/release not journalled once"
PROBE=$(sql "SELECT evidence->>'probe_id' FROM mx_saga_journal WHERE saga_id = '$SAGA' AND entry_type = 'STEP_RELEASED'")
[[ "$(sql "SELECT count(*) FROM mx_cpr_probe p JOIN mx_saga_journal j ON j.saga_id = '$SAGA' AND j.entry_type = 'STEP_RELEASED'
          WHERE p.probe_id = '$PROBE' AND p.result = 'OK' AND p.completed_at <= j.recorded_at")" == 1 ]] || fail "release not after OK probe $PROBE"
PAUSED=$(sql "SELECT round(extract(epoch FROM clock_paused_total)) FROM mx_saga WHERE saga_id = '$SAGA'")
echo "  released after OK test-permit call $PROBE; clock paused ${PAUSED} s; RegisterFeePaid once; REGISTERED"

log "K5 a future window shortened then cancelled (four-eyes)"
FUT=$(jq -nc --arg s "$(iso '+1 hour')" --arg e "$(iso '+2 hours')" '{starts_at:$s, ends_at:$e, reason:"CPR upgrade (lab)", operator:"ops.a", approver:"ops.b"}')
four_eyes 201 "future window" /v1/cpr/windows "$FUT"
FID=$(jq -r .window_id /tmp/cw.body)
SHORT=$(jq -nc --arg e "$(iso '+90 minutes')" '{ends_at:$e, reason:"shorter upgrade", operator:"ops.a", approver:"ops.b"}')
four_eyes 200 "shorten by 30 min" "/v1/cpr/windows/$FID/shorten" "$SHORT"
four_eyes 200 "cancel" "/v1/cpr/windows/$FID/cancel" "$CANCEL"
four_eyes 409 "cancel again" "/v1/cpr/windows/$FID/cancel" "$CANCEL"
[[ "$(sql "SELECT string_agg(kind, ',' ORDER BY change_id) FROM mx_cpr_window_change WHERE window_id = $FID")" == SHORTEN,CANCEL ]] \
  || fail "changes not recorded"

log "K6 quote cut-off: a window starting within quote validity + resolution bound refuses new quotes"
SOON=$(jq -nc --arg s "$(iso '+20 minutes')" --arg e "$(iso '+30 minutes')" '{starts_at:$s, ends_at:$e, reason:"CPR patch (lab)", operator:"ops.a", approver:"ops.b"}')
four_eyes 201 "window in 20 min" /v1/cpr/windows "$SOON"
SID=$(jq -r .window_id /tmp/cw.body)
C="PMT-$RUN-CUT"
QS=$(curl -sk -D /tmp/cw.hdr -o /tmp/cw.body -w '%{http_code}' "$GW/permits/v1/$C/fee" -H "Authorization: Bearer $TOKEN")
[[ "$QS" == 503 ]] || fail "quote with a window inside its validity returned $QS"
RA=$(grep -i '^retry-after:' /tmp/cw.hdr | tr -dc '0-9' || true)
[[ -n "$RA" ]] && (( RA > 1500 )) || fail "Retry-After '$RA' (the window ends in about 30 min)"
[[ "$(quote_calls "$C")" == 0 && "$(sql "SELECT count(*) FROM mx_quote WHERE permit_id = '$C'")" == 0 ]] || fail "quote fetched or recorded"
echo "  503 cpr-window, Retry-After ${RA} s, no QuoteFee"
four_eyes 200 "window postponed (cancel)" "/v1/cpr/windows/$SID/cancel" "$CANCEL"
QS=$(curl -sk -o /tmp/cw.body -w '%{http_code}' "$GW/permits/v1/$C/fee" -H "Authorization: Bearer $TOKEN")
[[ "$QS" == 200 ]] || fail "quote after the cancel returned $QS"
echo "  after the cancel the quote is given"

log "K7 overrun: test-permit calls keep failing past the grace"
R="PMT-$RUN-OVR"
QS=$(curl -sk -o /tmp/cw.body -w '%{http_code}' "$GW/permits/v1/$R/fee" -H "Authorization: Bearer $TOKEN")
[[ "$QS" == 200 ]] || fail "quote for $R: $QS"
RQID=$(jq -r .quote_id /tmp/cw.body); RAMT=$(jq -r .amount /tmp/cw.body)
curl -sf -X POST "$CPR/__admin/fail-quote" -d "{\"permit_id\":\"$TEST_PERMIT\",\"count\":1000}" >/dev/null
OVW=$(jq -nc --arg s "$(iso '+3 seconds')" --arg e "$(iso '+1 hour')" '{starts_at:$s, ends_at:$e, reason:"CPR outage (lab)", operator:"ops.a", approver:"ops.b"}')
four_eyes 201 "window" /v1/cpr/windows "$OVW"
OID=$(jq -r .window_id /tmp/cw.body)
sleep 4
ID=$(pay "$RAMT" "FEE-$R" PERMIT_FEE "$RQID")
t=0; until SAGA=$(curl -s -H "$(RH)" "$MXTL/v1/sagas/by-payment/$ID" | jq -r .saga_id) && [[ "$SAGA" =~ ^[0-9A-Z]{26}$ ]]; do
  t=$((t+2)); (( t > 30 )) && fail "no saga for $ID"; sleep 2; done
t=0; until [[ "$(step)" == HELD:CPR_WINDOW && "$(journal CLOCK_PAUSED)" == 1 ]]; do
  t=$((t+2)); (( t > 60 )) && fail "step not HELD / clock not paused: $(step)"; sleep 2; done
four_eyes 200 "window ended (cancel)" "/v1/cpr/windows/$OID/cancel" "$CANCEL"
t=0; until [[ "$(journal CPR_WINDOW_OVERRUN)" -ge 1 ]]; do t=$((t+3)); (( t > 90 )) && fail "no overrun"; sleep 3; done
sleep 6                                                       # one more timer tick refreshes the gauges
[[ "$(metric mx_cpr_window_overrun)" == 1 ]] || fail "mx_cpr_window_overrun $(metric mx_cpr_window_overrun)"
(( $(metric mx_cpr_held_steps) >= 1 )) || fail "mx_cpr_held_steps $(metric mx_cpr_held_steps)"
[[ "$(step)" == HELD:CPR_WINDOW && "$(cpr_calls RegisterFeePaid "$SAGA")" == 0 ]] || fail "released during the overrun"
[[ "$(sql "SELECT clock_paused_at IS NULL FROM mx_saga WHERE saga_id = '$SAGA'")" == t ]] || fail "clock still paused in the overrun"
echo "  overrun: mx_cpr_window_overrun 1, mx_cpr_held_steps $(metric mx_cpr_held_steps), step HELD, clock running"
curl -sf -X POST "$CPR/__admin/fail-quote" -d "{\"permit_id\":\"$TEST_PERMIT\",\"count\":0}" >/dev/null
t=0; until [[ "$(saga_state "$SAGA")" == REGISTERED ]]; do t=$((t+3)); (( t > 120 )) && fail "saga not REGISTERED ($(saga_state "$SAGA"))"; sleep 3; done
[[ "$(cpr_calls RegisterFeePaid "$SAGA")" == 1 && "$(journal STEP_RELEASED)" == 1 ]] || fail "release after the overrun"
t=0; until [[ "$(metric mx_cpr_window_overrun)" == 0 && "$(metric mx_cpr_held_steps)" == 0 ]]; do
  t=$((t+3)); (( t > 30 )) && fail "gauges not reset"; sleep 3; done
echo "  CPR back: released once, REGISTERED, gauges 0"
echo
echo "cpr window cases PASS"
