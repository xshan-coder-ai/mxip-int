#!/usr/bin/env bash
# M16 CPR WS-Security on the live compose stack (CH-41 §5.1, U-100). MI signs every CPR request (Timestamp + Body,
# RSA-SHA256, exclusive C14N) with the dev-only key generated per run; the CPR mock verifies against the certificate
# MX registered. Runs before saga-recon-cases.sh (the fee payments go into the lab settlement file).
#   S1 an unsigned request (sent directly, X-Lab-Direct) -> SOAP fault wsse:InvalidSecurity
#   S2 a signed request with its Body or Timestamp changed (direct) -> wsse:FailedAuthentication
#   S3 a fee through MI: quote and RegisterFeePaid signed and accepted -> REGISTERED
#   S4 CPR holds a different key for MX ("unregistered key"): RegisterFeePaid -> security fault -> CPR_UNKNOWN, never a
#      refund, one call; restored afterwards
source "$(dirname "${BASH_SOURCE[0]}")/approval.sh"   # read tokens for the ops GETs (P-015)
set -euo pipefail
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
  echo "cpr calls: $(curl -s "$CPR/__admin/calls" | jq -c '[.calls[-6:][] | {op, business_ref, permit_id, status, signature, lab_direct}]')"
  (cd "$COMPOSE_DIR" && docker compose logs --no-color --since 5m mi) | grep -iE 'cpr-step|ws-security|permit-fee' | tail -10 || true
  curl -s -X POST "$CPR/__admin/trust" -d '{"mode":"registered"}' >/dev/null || true
  exit 1
}
direct() {  # file -> HTTP status, body in /tmp/ws.body
  curl -s -o /tmp/ws.body -w '%{http_code}' -X POST "$CPR/cpr/fees" -H 'Content-Type: text/xml; charset=UTF-8' \
    -H 'SOAPAction: "urn:example:cpr:fees:v1:QuoteFee"' -H 'X-Lab-Direct: 1' --data-binary @"$1"
}
calls_for() {  # op ref|permit -> json list of {status, signature, signature_valid}
  curl -s "$CPR/__admin/calls" | jq -c --arg o "$1" --arg r "$2" \
    '[.calls[] | select(.op == $o and (.business_ref == $r or .permit_id == $r) and (.lab_direct | not)) | {status, signature, signature_valid}]'
}
saga_state() { curl -s -H "$(RH)" "$MXTL/v1/sagas/$1" | jq -r .state; }
pay() {  # amount ref quote_id -> mx_txn_id
  local body r
  body=$(jq -nc --arg a "$1" --arg r "$2" --arg q "$3" \
    '{op_payment_ref:$r, amount:$a, currency:"IQD", creditor:{ngb_account:"NGB0012345678"}, purpose:"PERMIT_FEE", quote_id:$q}')
  r=$(curl -sk -w '\n%{http_code}' -X POST "$GW/payments/v1/" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
    -H "Idempotency-Key: $(cat /proc/sys/kernel/random/uuid)" -d "$body")
  [[ "$(tail -1 <<<"$r")" == 202 ]] || fail "accept for $2 returned $(tail -1 <<<"$r")"
  head -1 <<<"$r" | jq -r .mx_txn_id
}
fee() {  # permit -> sets QID AMT ID SAGA
  local qs; qs=$(curl -sk -o /tmp/ws.body -w '%{http_code}' "$GW/permits/v1/$1/fee" -H "Authorization: Bearer $TOKEN")
  [[ "$qs" == 200 ]] || fail "quote for $1 returned $qs: $(cat /tmp/ws.body)"
  QID=$(jq -r .quote_id /tmp/ws.body); AMT=$(jq -r .amount /tmp/ws.body)
}
saga_for() {
  local t=0; until SAGA=$(curl -s -H "$(RH)" "$MXTL/v1/sagas/by-payment/$1" | jq -r .saga_id) && [[ "$SAGA" =~ ^[0-9A-Z]{26}$ ]]; do
    t=$((t+2)); (( t > 30 )) && fail "no saga for $1"; sleep 2; done
}

log "S1 unsigned request -> wsse:InvalidSecurity"
cat > /tmp/ws.unsigned.xml <<XML
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"><soapenv:Body><cpr:QuoteFee xmlns:cpr="urn:example:cpr:fees:v1"><cpr:PermitId>PMT-$RUN-UNSIGNED</cpr:PermitId></cpr:QuoteFee></soapenv:Body></soapenv:Envelope>
XML
S=$(direct /tmp/ws.unsigned.xml)
[[ "$S" == 500 ]] && grep -q 'wsse:InvalidSecurity' /tmp/ws.body || fail "unsigned: $S $(head -c 300 /tmp/ws.body)"
echo "  500 wsse:InvalidSecurity"

log "S2 signed request with Body or Timestamp changed -> wsse:FailedAuthentication"
curl -sf "$CPR/__admin/last-signed" -o /tmp/ws.signed.xml || fail "no signed request seen yet"
grep -q 'wsse:Security' /tmp/ws.signed.xml || fail "last request carries no wsse:Security"
sed -E 's#(<cpr:PermitId>)([^<]*)#\1\2-X#' /tmp/ws.signed.xml > /tmp/ws.body-changed.xml
cmp -s /tmp/ws.signed.xml /tmp/ws.body-changed.xml && fail "Body not changed"
S=$(direct /tmp/ws.body-changed.xml)
[[ "$S" == 500 ]] && grep -q 'wsse:FailedAuthentication' /tmp/ws.body || fail "changed Body: $S $(head -c 300 /tmp/ws.body)"
echo "  Body changed: 500 wsse:FailedAuthentication"
sed -E 's#(<wsu:Expires>)[0-9]{4}#\12099#' /tmp/ws.signed.xml > /tmp/ws.ts-changed.xml
cmp -s /tmp/ws.signed.xml /tmp/ws.ts-changed.xml && fail "Timestamp not changed"
S=$(direct /tmp/ws.ts-changed.xml)
[[ "$S" == 500 ]] && grep -q 'wsse:FailedAuthentication' /tmp/ws.body || fail "changed Timestamp: $S $(head -c 300 /tmp/ws.body)"
echo "  Timestamp changed: 500 wsse:FailedAuthentication"

log "S3 fee through MI: signed QuoteFee and RegisterFeePaid -> REGISTERED"
P="PMT-$RUN-SIG"
fee "$P"
ID=$(pay "$AMT" "FEE-$P" "$QID"); saga_for "$ID"
t=0; until [[ "$(saga_state "$SAGA")" == REGISTERED ]]; do t=$((t+3)); (( t > 120 )) && fail "saga not REGISTERED ($(saga_state "$SAGA"))"; sleep 3; done
[[ "$(calls_for QuoteFee "$P")" == '[{"status":200,"signature":"valid","signature_valid":true}]' ]] || fail "QuoteFee: $(calls_for QuoteFee "$P")"
[[ "$(calls_for RegisterFeePaid "$SAGA")" == '[{"status":200,"signature":"valid","signature_valid":true}]' ]] || fail "RegisterFeePaid: $(calls_for RegisterFeePaid "$SAGA")"
echo "  QuoteFee and RegisterFeePaid signed (valid), saga $SAGA REGISTERED"

log "S4 CPR holds a different key for MX: security fault -> CPR_UNKNOWN, never a refund"
P="PMT-$RUN-KEY"
fee "$P"
curl -sf -X POST "$CPR/__admin/trust" -d '{"mode":"foreign"}' >/dev/null
ID=$(pay "$AMT" "FEE-$P" "$QID"); saga_for "$ID"
t=0; until [[ "$(saga_state "$SAGA")" == CPR_UNKNOWN ]]; do t=$((t+3)); (( t > 120 )) && fail "saga not CPR_UNKNOWN ($(saga_state "$SAGA"))"; sleep 3; done
curl -sf -X POST "$CPR/__admin/trust" -d '{"mode":"registered"}' >/dev/null
[[ "$(calls_for RegisterFeePaid "$SAGA")" == '[{"status":500,"signature":"untrusted","signature_valid":true}]' ]] || fail "RegisterFeePaid: $(calls_for RegisterFeePaid "$SAGA")"
sleep 10
[[ "$(saga_state "$SAGA")" == CPR_UNKNOWN ]] || fail "saga moved on its own: $(saga_state "$SAGA")"
[[ "$(curl -s -H "$(RH)" "$MXTL/v1/sagas/$SAGA" | jq -r '.refund_txn_id // "none"')" == none ]] || fail "refund created"
[[ "$(sql "SELECT count(*) FROM mx_saga_journal WHERE saga_id = '$SAGA' AND to_state IN ('COMPENSATING','REFUNDED')")" == 0 ]] || fail "compensation started"
[[ "$(calls_for RegisterFeePaid "$SAGA" | jq length)" == 1 ]] || fail "RegisterFeePaid retried without evidence"
echo "  one RegisterFeePaid (signed with MX's key, untrusted by CPR) -> CPR_UNKNOWN; no refund, no retry"
echo
echo "cpr wssec cases PASS"
