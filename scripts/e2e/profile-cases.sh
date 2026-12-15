#!/usr/bin/env bash
# M12 per-partner decimal profiles (D-CH35-1) on the live compose stack, straight to MXTL's internal accept endpoint
# (as MI calls it, X-MX-Client-Id set). Lab profiles: deploy/compose/mxtl/decimal-profiles.yaml.
#   D1 partner-b (IQD 3 places): 10.500 accepted; 10.5005 -> 422 too-many-decimals (nothing stored but the 422)
#   D2 partner-z (no profile, IQD default 0): 10.5 -> 422 too-many-decimals; 10 accepted
#   D3 partner-c (USD 0 places): 5.50 -> 422; partner-b (USD 2 places): 5.555 -> 422 (USD acceptance is covered by
#      DecimalProfileIT: the lab settlement file is single-currency IQD, so no USD payment is dispatched here)
#   D4 profiles applied from configuration (source config), and the accepted payments reach NGB once each
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_DIR="$ROOT/deploy/compose"
MXTL="http://localhost:8080"
NGB="http://localhost:8089"
log() { printf '\n== %s\n' "$*"; }
sql() { (cd "$COMPOSE_DIR" && docker compose exec -T postgres psql -U mxtl_owner -d mxtl -At -c "$1"); }
fail() { echo "CASE FAILED: $*" >&2; echo "last response: $(head -c 400 /tmp/pf.body)"; exit 1; }
S=$(date -u +%H%M%S)
accept() {  # client amount currency ref -> status (body in /tmp/pf.body)
  curl -s -o /tmp/pf.body -w '%{http_code}' -X POST "$MXTL/v1/accept" -H 'Content-Type: application/json' \
    -H "X-MX-Client-Id: $1" -H "Idempotency-Key: $(cat /proc/sys/kernel/random/uuid)" \
    -d "$(jq -nc --arg a "$2" --arg c "$3" --arg r "$4" '{op_payment_ref:$r, amount:$a, currency:$c, creditor:{ngb_account:"NGB0012345678"}, purpose:"TRANSFER"}')"
}
expect() {  # status problem-or-dash description client amount currency
  local got; got=$(accept "$4" "$5" "$6" "PF-$S-$RANDOM"); [[ "$got" == "$1" ]] || fail "$3: HTTP $got (expect $1)"
  if [[ "$2" != - ]]; then [[ "$(jq -r .type /tmp/pf.body)" == *"/$2" ]] || fail "$3: type $(jq -r .type /tmp/pf.body)"; fi
  [[ "$got" == 202 ]] && ACCEPTED+=("$(jq -r .mx_txn_id /tmp/pf.body)")
  echo "  $3: $got"
}
ACCEPTED=()

log "D4 profiles from configuration"
[[ "$(sql "SELECT string_agg(client_id || ':' || currency || '=' || max_accept_decimals || '/' || source, ' ' ORDER BY client_id, currency) FROM mx_partner_currency_profile WHERE client_id IN ('partner-b','partner-c')")" \
   == "partner-b:IQD=3/config partner-b:USD=2/config partner-c:USD=0/config" ]] || fail "profiles: $(sql "SELECT count(*) FROM mx_partner_currency_profile")"
echo "  partner-b IQD 3 / USD 2, partner-c USD 0 (source config)"

log "D1 partner-b sends fils"
expect 202 - "partner-b IQD 10.500" partner-b 10.500 IQD
expect 422 too-many-decimals "partner-b IQD 10.5005" partner-b 10.5005 IQD
log "D2 partner-z has no profile (IQD default 0)"
expect 422 too-many-decimals "partner-z IQD 10.5" partner-z 10.5 IQD
expect 202 - "partner-z IQD 10" partner-z 10 IQD
log "D3 partner-c whole dollars; partner-b USD 2 places"
expect 422 too-many-decimals "partner-c USD 5.50" partner-c 5.50 USD
expect 422 too-many-decimals "partner-b USD 5.555" partner-b 5.555 USD

log "D4 accepted payments reach NGB once each"
for id in "${ACCEPTED[@]}"; do
  t=0; until [[ "$(sql "SELECT state FROM mx_transaction WHERE mx_txn_id = '$id'")" == COMPLETED ]]; do
    t=$((t+3)); (( t > 90 )) && fail "$id not COMPLETED ($(sql "SELECT state FROM mx_transaction WHERE mx_txn_id = '$id'"))"; sleep 3; done
  n=$(curl -s "$NGB/__admin/requests" | jq --arg e "MXE$id" '[.requests[] | select(.request.body | test("SubmitTransferRequest")) | select(.request.body | contains($e))] | length')
  [[ "$n" == 1 ]] || fail "$id posted $n times"
done
echo "  ${#ACCEPTED[@]} payments COMPLETED, one SubmitTransfer each"
echo
echo "profile cases PASS"
