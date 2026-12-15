#!/usr/bin/env bash
# M13 webhook operations on the live compose stack (after webhook-cases.sh). CH-36 TBL-CH36-09 "Re-delivery
# marking" (operator + approver, webhook-dispatch triggers only, original event_id, never a new sequence) and CH-27
# §5.1 partner "not before" (a long Retry-After parks the delivery; lab threshold 10 s, production 60 s).
#   H1 partner down -> UNDELIVERABLE; partner back; re-delivery without tokens 401, by one person 422, four-eyes 204
#      -> DELIVERED with the same event_id and sequence; again -> 409 already-delivered
#   H2 partner answers 503 with Retry-After: 20 -> parked (WEBHOOK_NOT_BEFORE), no attempt before then, delivered
#      after it with the same event_id and sequence, no retry spent
#   H3 503 with Retry-After: 2 (below the threshold) -> ordinary retry, no not-before
set -euo pipefail
source "$(dirname "$0")/approval.sh"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_DIR="$ROOT/deploy/compose"
TOKEN="$(cat "$COMPOSE_DIR/.e2e/partner-token")"
GW="https://localhost:8243/payments/v1"
MXTL="http://localhost:8080"
TOXI="http://localhost:8474"
OP="http://localhost:8090"
RUN=$(date -u +%H%M%S)
log() { printf '\n== %s\n' "$*"; }
sql() { (cd "$COMPOSE_DIR" && docker compose exec -T postgres psql -U mxtl_owner -d mxtl -At -c "$1"); }
fail() {
  echo "CASE FAILED: $*" >&2
  echo "last response: $(head -c 400 /tmp/wo.body 2>/dev/null)"
  (cd "$COMPOSE_DIR" && docker compose logs --no-color --since 5m mi) | grep -iE 'webhook' | tail -20 || true
  curl -sf -X POST "$TOXI/proxies/orbitpay" -d '{"enabled":true}' >/dev/null || true
  exit 1
}
pay() {
  local body resp
  body=$(jq -nc --arg a "$1" --arg r "$2" '{op_payment_ref:$r, amount:$a, currency:"IQD", creditor:{ngb_account:"NGB0012345678"}, purpose:"TRANSFER"}')
  resp=$(curl -sk -w '\n%{http_code}' -X POST "$GW/" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
    -H "Idempotency-Key: $(cat /proc/sys/kernel/random/uuid)" -d "$body")
  [[ "$(tail -1 <<<"$resp")" == 202 ]] || fail "accept for $2 returned $(tail -1 <<<"$resp")"
  head -1 <<<"$resp" | jq -r .mx_txn_id
}
delivery() { sql "SELECT status FROM mx_webhook_delivery WHERE mx_txn_id = '$1'"; }
wait_delivery() {  # id status timeout
  local t=0; until [[ "$(delivery "$1")" == "$2" ]]; do
    t=$((t+2)); (( t > $3 )) && fail "webhook for $1 not $2 within $3 s (now: $(delivery "$1"))"; sleep 2; done
  echo "  webhook $2 after ${t}s"
}
attempts() { curl -s "$OP/__admin/webhooks" | jq -c --arg id "$1" '[.attempts[] | select(.mx_txn_id == $id)]'; }
call() {  # status description path json [header...]
  local want="$1" what="$2" path="$3" json="$4"; shift 4
  local got; got=$(curl -s -o /tmp/wo.body -w '%{http_code}' -X POST "$MXTL$path" -H 'Content-Type: application/json' "$@" -d "$json")
  [[ "$got" == "$want" ]] || fail "$what: HTTP $got (expect $want)"; echo "  $what: $got"
}

log "H1 re-delivery of an undeliverable webhook (four-eyes, same event_id and sequence)"
curl -sf -X POST "$TOXI/proxies/orbitpay" -d '{"enabled":false}' >/dev/null
ID=$(pay 1400 "WH-OPS-1-$RUN"); echo "  mx_txn_id $ID"
wait_delivery "$ID" UNDELIVERABLE 150
curl -sf -X POST "$TOXI/proxies/orbitpay" -d '{"enabled":true}' >/dev/null
read -r EV SEQ <<<"$(sql "SELECT event_id || ' ' || sequence FROM mx_webhook_delivery WHERE mx_txn_id = '$ID'")"
call 401 "re-delivery without tokens" "/v1/webhooks/$ID/redeliver" '{}'
call 422 "re-delivery by one person" "/v1/webhooks/$ID/redeliver" '{}' \
  -H "X-MX-Operator: $(operator_jwt ops.a webhook.redeliver "$ID")" -H "X-MX-Approval: $(approval_jwt ops.a ops-approver webhook.redeliver "$ID")"
[[ "$(delivery "$ID")" == UNDELIVERABLE ]] || fail "refused re-delivery changed the record"
approval_args "/v1/webhooks/$ID/redeliver" '{"operator":"ops.a","approver":"ops.b"}'
call 204 "re-delivery (ops.a + ops.b)" "/v1/webhooks/$ID/redeliver" '{}' "${APPROVAL_ARGS[@]}"
wait_delivery "$ID" DELIVERED 60
[[ "$(sql "SELECT event_id || ' ' || sequence FROM mx_webhook_delivery WHERE mx_txn_id = '$ID'")" == "$EV $SEQ" ]] || fail "event or sequence changed"
[[ "$(attempts "$ID" | jq -r --arg e "$EV" --argjson s "$SEQ" '[.[] | select(.status == 200 and .event_id == $e and .sequence == $s)] | length')" == 1 ]] \
  || fail "partner did not accept $EV / $SEQ: $(attempts "$ID")"
approval_args "/v1/webhooks/$ID/redeliver" '{"operator":"ops.a","approver":"ops.b"}'
call 409 "re-delivery once delivered" "/v1/webhooks/$ID/redeliver" '{}' "${APPROVAL_ARGS[@]}"
echo "  partner accepted $EV at sequence $SEQ after re-delivery"

log "H2 partner 503 with Retry-After: 20 -> not before"
curl -sf -X POST "$OP/__admin/fail-next" -d '{"count":1,"status":503,"retry_after":20}' >/dev/null
ID=$(pay 1500 "WH-OPS-2-$RUN"); echo "  mx_txn_id $ID"
t=0; until [[ "$(attempts "$ID" | jq 'length')" -ge 1 ]]; do t=$((t+1)); (( t > 60 )) && fail "no first attempt"; sleep 1; done
FIRST=$(attempts "$ID" | jq '.[0].received_ms')
[[ "$(attempts "$ID" | jq -r '.[0].status')" == 503 ]] || fail "first attempt not 503"
t=0; until [[ "$(sql "SELECT count(*) FROM mx_journal WHERE mx_txn_id = '$ID' AND entry_type = 'WEBHOOK_NOT_BEFORE'")" == 1 ]]; do
  t=$((t+1)); (( t > 20 )) && fail "no WEBHOOK_NOT_BEFORE"; sleep 1; done
sleep 12
[[ "$(attempts "$ID" | jq 'length')" == 1 ]] || fail "partner called again before its Retry-After: $(attempts "$ID")"
wait_delivery "$ID" DELIVERED 60
GAP=$(( $(attempts "$ID" | jq '[.[] | select(.status == 200)][0].received_ms') - FIRST ))
(( GAP >= 19000 )) || fail "delivered ${GAP} ms after the 503 (Retry-After 20 s)"
[[ "$(attempts "$ID" | jq -r '[.[].event_id] | unique | length')" == 1 ]] || fail "event_id changed"
echo "  parked ${GAP} ms (Retry-After 20 s), delivered with the same event_id"

log "H3 Retry-After: 2 (below the threshold) -> ordinary retry"
curl -sf -X POST "$OP/__admin/fail-next" -d '{"count":1,"status":503,"retry_after":2}' >/dev/null
ID=$(pay 1600 "WH-OPS-3-$RUN"); echo "  mx_txn_id $ID"
wait_delivery "$ID" DELIVERED 90
[[ "$(sql "SELECT count(*) FROM mx_journal WHERE mx_txn_id = '$ID' AND entry_type = 'WEBHOOK_NOT_BEFORE'")" == 0 ]] || fail "short Retry-After parked"
echo "  attempts: $(attempts "$ID" | jq -c '[.[].status]')"
echo
echo "webhook ops cases PASS"
