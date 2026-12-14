#!/usr/bin/env bash
# M3 webhook cases (CH-27 T27-04..T27-11) on the live compose stack, after run.sh.
#   W1 COMPLETED payment -> signed webhook accepted, ledger DELIVERED
#   W2 FAILED payment (business fault) -> FAILED webhook accepted, DELIVERED
#   W3 receiver answers 503, 503, then 200 -> retried with fresh signatures -> DELIVERED
#   W4 receiver down (Toxiproxy "orbitpay" disabled: connection refused) -> retries exhausted -> UNDELIVERABLE
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_DIR="$ROOT/deploy/compose"
TOKEN="$(cat "$COMPOSE_DIR/.e2e/partner-token")"
GW="https://localhost:8243/payments/v1"
TOXI="http://localhost:8474"
OP="http://localhost:8090"
RUN="$(date +%s)"
log() { printf '\n== %s\n' "$*"; }
sql() { (cd "$COMPOSE_DIR" && docker compose exec -T postgres psql -U mxtl_owner -d mxtl -At -c "$1"); }
delivery() { sql "SELECT status FROM mx_webhook_delivery WHERE mx_txn_id = '$1'"; }
attempts_for() { curl -s "$OP/__admin/webhooks" | jq -c --arg id "$1" '[.attempts[] | select(.mx_txn_id == $id) | .status]'; }
fail() {
  echo "WEBHOOK CASE FAILED: $*" >&2
  [[ -n "${ID:-}" ]] && { echo "delivery: $(sql "SELECT row_to_json(d) FROM mx_webhook_delivery d WHERE mx_txn_id = '$ID'")"; echo "partner attempts: $(attempts_for "$ID")"; }
  (cd "$COMPOSE_DIR" && docker compose logs --no-color --since 5m mi) | grep -iE 'webhook|error|exception' | grep -v non-existent | tail -40 || true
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
wait_delivery() {  # id status timeout
  local t=0; until [[ "$(delivery "$1")" == "$2" ]]; do
    t=$((t+3)); (( t > $3 )) && fail "webhook for $1 not $2 within $3 s (now: $(delivery "$1"))"; sleep 3; done
  echo "  webhook $2 after ${t}s"
}
accepted_status() { curl -s "$OP/__admin/webhooks" | jq -r --arg id "$1" '[.attempts[] | select(.mx_txn_id == $id and .status == 200)][0].payment_status'; }

log "W1: COMPLETED -> signed webhook accepted"
ID=$(pay 1100 "WH-1-$RUN"); echo "  mx_txn_id $ID"
wait_delivery "$ID" DELIVERED 90
[[ "$(accepted_status "$ID")" == COMPLETED ]] || fail "partner did not accept a COMPLETED webhook"
echo "  partner attempts: $(attempts_for "$ID")"

log "W2: FAILED (business fault) -> FAILED webhook accepted"
ID=$(pay 5999 "WH-2-$RUN"); echo "  mx_txn_id $ID"
wait_delivery "$ID" DELIVERED 90
[[ "$(accepted_status "$ID")" == FAILED ]] || fail "partner did not accept a FAILED webhook"

log "W3: 503, 503, then 200 -> delivered on the third attempt"
curl -sf -X POST "$OP/__admin/fail-next" -d '{"count":2,"status":503}' >/dev/null
ID=$(pay 1200 "WH-3-$RUN"); echo "  mx_txn_id $ID"
wait_delivery "$ID" DELIVERED 120
[[ "$(attempts_for "$ID")" == "[503,503,200]" ]] || fail "expected partner attempts [503,503,200], saw $(attempts_for "$ID")"
echo "  partner attempts: $(attempts_for "$ID")"

log "W4: receiver down -> retries exhausted -> UNDELIVERABLE"
curl -sf -X POST "$TOXI/proxies/orbitpay" -d '{"enabled":false}' >/dev/null
ID=$(pay 1300 "WH-4-$RUN"); echo "  mx_txn_id $ID"
wait_delivery "$ID" UNDELIVERABLE 150
curl -sf -X POST "$TOXI/proxies/orbitpay" -d '{"enabled":true}' >/dev/null
[[ "$(attempts_for "$ID")" == "[]" ]] || fail "partner should have seen nothing while down"
[[ "$(sql "SELECT evidence->>'phase' FROM mx_journal WHERE mx_txn_id = '$ID' AND entry_type = 'WEBHOOK_UNDELIVERABLE'")" == EXHAUSTED ]] \
  || fail "undeliverable not recorded with phase EXHAUSTED"
[[ "$(curl -sk "$GW/$ID" -H "Authorization: Bearer $TOKEN" | jq -r .status)" == COMPLETED ]] || fail "GET fallback not COMPLETED"
echo "  UNDELIVERABLE (EXHAUSTED); partner can still read COMPLETED by GET"

log "All webhook cases passed"
