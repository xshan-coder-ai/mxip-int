#!/usr/bin/env bash
# M13 CPR operating window with a paused saga clock on the live compose stack (before saga-recon-cases.sh, so the fee
# payment is in the lab settlement file). CH-43 D-CH43-2, T43-05; CH-45 TBL-CH45-10. Lab drain margin 0 s.
#   K1 the calendar changes four-eyes: without tokens 401, one person 422, two people 201
#   K2 a fee payment COMPLETED inside the window: saga PAID, step HELD, clock paused, no RegisterFeePaid
#   K3 the window ends: clock resumed (paused time added to the step clock), step released, one RegisterFeePaid
#      after the end, saga REGISTERED
set -euo pipefail
source "$(dirname "$0")/approval.sh"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_DIR="$ROOT/deploy/compose"
TOKEN="$(cat "$COMPOSE_DIR/.e2e/partner-token")"
GW="https://localhost:8243"
MXTL="http://localhost:8080"
CPR="http://localhost:8091"
RUN=$(date -u +%H%M%S)
log() { printf '\n== %s\n' "$*"; }
sql() { (cd "$COMPOSE_DIR" && docker compose exec -T postgres psql -U mxtl_owner -d mxtl -At -c "$1"); }
fail() {
  echo "CASE FAILED: $*" >&2
  echo "saga journal: $(sql "SELECT string_agg(entry_type || coalesce('>' || to_state, ''), ' ' ORDER BY id) FROM mx_saga_journal WHERE saga_id = '${SAGA:-x}'" 2>/dev/null)"
  echo "last response: $(head -c 400 /tmp/cw.body 2>/dev/null)"
  exit 1
}
call() {  # status description json [header...]
  local want="$1" what="$2" json="$3"; shift 3
  local got; got=$(curl -s -o /tmp/cw.body -w '%{http_code}' -X POST "$MXTL/v1/cpr/windows" -H 'Content-Type: application/json' "$@" -d "$json")
  [[ "$got" == "$want" ]] || fail "$what: HTTP $got (expect $want)"; echo "  $what: $got"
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
saga_state() { curl -s "$MXTL/v1/sagas/$1" | jq -r .state; }
cpr_calls() { curl -s "$CPR/__admin/calls" | jq --arg o "$1" --arg s "$2" '[.calls[] | select(.op == $o and .business_ref == $s)] | length'; }
journal() { sql "SELECT count(*) FROM mx_saga_journal WHERE saga_id = '$SAGA' AND entry_type = '$1'"; }
iso() { date -u -d "$1" +%Y-%m-%dT%H:%M:%SZ; }

START=$(iso '+3 seconds'); END=$(iso '+60 seconds')
WIN=$(jq -nc --arg s "$START" --arg e "$END" '{starts_at:$s, ends_at:$e, reason:"CPR maintenance (lab)", operator:"ops.a", approver:"ops.b"}')
log "K1 CPR window $START .. $END (four-eyes calendar)"
call 401 "window without tokens" "$WIN"
call 422 "window by one person" "$WIN" -H "X-MX-Operator: $(operator_jwt ops.a cpr.window calendar)" \
  -H "X-MX-Approval: $(approval_jwt ops.a ops-approver cpr.window calendar)"
approval_args /v1/cpr/windows "$WIN"
call 201 "window (ops.a + ops.b)" "$WIN" "${APPROVAL_ARGS[@]}"
sleep 4

log "K2 fee payment inside the window: step HELD, clock paused, CPR not called"
P="PMT-$RUN-WIN"
QS=$(curl -sk -o /tmp/cw.body -w '%{http_code}' "$GW/permits/v1/$P/fee" -H "Authorization: Bearer $TOKEN")
[[ "$QS" == 200 ]] || fail "quote $QS: $(cat /tmp/cw.body)"
QID=$(jq -r .quote_id /tmp/cw.body); AMT=$(jq -r .amount /tmp/cw.body)
ID=$(pay "$AMT" "FEE-$P" PERMIT_FEE "$QID")
t=0; until SAGA=$(curl -s "$MXTL/v1/sagas/by-payment/$ID" | jq -r .saga_id) && [[ "$SAGA" =~ ^[0-9A-Z]{26}$ ]]; do
  t=$((t+2)); (( t > 30 )) && fail "no saga for $ID"; sleep 2; done
t=0; until [[ "$(saga_state "$SAGA")" == PAID ]]; do t=$((t+2)); (( t > 60 )) && fail "saga not PAID ($(saga_state "$SAGA"))"; sleep 2; done
t=0; until [[ "$(journal CLOCK_PAUSED)" == 1 ]]; do t=$((t+2)); (( t > 20 )) && fail "clock not paused"; sleep 2; done
[[ "$(sql "SELECT status || ':' || coalesce(held_reason,'-') FROM mx_saga_step WHERE saga_id = '$SAGA'")" == HELD:CPR_WINDOW ]] \
  || fail "step: $(sql "SELECT status || ':' || coalesce(held_reason,'-') FROM mx_saga_step WHERE saga_id = '$SAGA'")"
echo "  saga $SAGA PAID, step HELD (CPR_WINDOW), clock paused"
while (( $(date -u +%s) < $(date -u -d "$END" +%s) - 3 )); do
  [[ "$(cpr_calls RegisterFeePaid "$SAGA")" == 0 ]] || fail "RegisterFeePaid inside the window"; sleep 3
done
[[ "$(saga_state "$SAGA")" == PAID ]] || fail "saga moved inside the window: $(saga_state "$SAGA")"
echo "  no RegisterFeePaid until the window ended"

log "K3 window ends: clock resumed, step released, one RegisterFeePaid, REGISTERED"
t=0; until [[ "$(saga_state "$SAGA")" == REGISTERED ]]; do t=$((t+3)); (( t > 90 )) && fail "saga not REGISTERED ($(saga_state "$SAGA"))"; sleep 3; done
[[ "$(cpr_calls RegisterFeePaid "$SAGA")" == 1 ]] || fail "RegisterFeePaid calls: $(cpr_calls RegisterFeePaid "$SAGA")"
[[ "$(journal CLOCK_RESUMED)" == 1 && "$(journal STEP_RELEASED)" == 1 ]] || fail "resume/release not journalled"
PAUSED=$(sql "SELECT round(extract(epoch FROM clock_paused_total)) FROM mx_saga WHERE saga_id = '$SAGA'")
(( PAUSED >= 10 )) || fail "paused only $PAUSED s"
[[ "$(sql "SELECT count(*) FROM mx_saga_journal j WHERE saga_id = '$SAGA' AND entry_type = 'CPR_ATTEMPT_STARTED' AND recorded_at < TIMESTAMPTZ '$END'")" == 0 ]] \
  || fail "CPR attempt inside the window"
echo "  clock paused ${PAUSED} s (added to the step clock); step released; RegisterFeePaid once after the end; REGISTERED"
echo
echo "cpr window cases PASS"
