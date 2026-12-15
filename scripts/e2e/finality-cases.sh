#!/usr/bin/env bash
# M18 NOT_FOUND -> FAILED after the finality window, end to end (CH-38 I1, CH-35). Needs a stack started with a short
# window (nightly finality job: MXTL_INQUIRY_FINALITYWINDOW=90s, FIRSTDELAY=20s, BACKOFFMAX=20s; FINALITY_S=90 here).
#   N1 request lost before NGB booked it (mock amount ...666: no posting, reply after MI's read timeout) -> UNKNOWN;
#      inquiries inside the window answer NOT_FOUND and leave it UNKNOWN (partner PENDING); the first NOT_FOUND past
#      the window -> FAILED with NGB_NOT_FOUND_AFTER_FINALITY; partner FAILED; no posting, one SubmitTransfer
#   N2 posted, reply late (...777) -> UNKNOWN -> COMPLETED by inquiry: a short window never fails a posted payment
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_DIR="$ROOT/deploy/compose"
TOKEN="$(cat "$COMPOSE_DIR/.e2e/partner-token")"
GW="https://localhost:8243/payments/v1"
WM="http://localhost:8089"
FINALITY_S="${FINALITY_S:-90}"
RUN="$(date +%s)"
log() { printf '\n== %s\n' "$*"; }
sql() { (cd "$COMPOSE_DIR" && docker compose exec -T postgres psql -U mxtl_owner -d mxtl -At -c "$1"); }
journal_types() { sql "SELECT string_agg(entry_type, ',' ORDER BY id) FROM mx_journal WHERE mx_txn_id = '$1'"; }
state() { sql "SELECT state FROM mx_transaction WHERE mx_txn_id = '$1'"; }
fail() { echo "CASE FAILED: $*" >&2; [[ -n "${ID:-}" ]] && echo "journal: $(journal_types "$ID") state: $(state "$ID")"; exit 1; }
submits() { curl -s "$WM/__admin/requests" | jq --arg e "$1" '[.requests[] | select(.request.body | test("SubmitTransferRequest")) | select(.request.body | contains($e))] | length'; }
posted() { curl -s "$WM/__admin/requests" | jq --arg e "$1" '[.requests[] | select(.request.body | test("SubmitTransferRequest")) | select(.request.body | contains($e)) | select(.response.status == 200)] | length'; }
partner_status() { curl -sk "$GW/$1" -H "Authorization: Bearer $TOKEN" | jq -r .status; }
pay() {
  local body resp
  body=$(jq -nc --arg a "$1" --arg r "$2" '{op_payment_ref:$r, amount:$a, currency:"IQD", creditor:{ngb_account:"NGB0012345678"}, purpose:"TRANSFER"}')
  resp=$(curl -sk -w '\n%{http_code}' -X POST "$GW/" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
    -H "Idempotency-Key: $(cat /proc/sys/kernel/random/uuid)" -d "$body")
  [[ "$(tail -1 <<<"$resp")" == 202 ]] || fail "accept for $2 returned $(tail -1 <<<"$resp")"
  head -1 <<<"$resp" | jq -r .mx_txn_id
}
wait_state() { local t=0; until [[ "$(state "$1")" == "$2" ]]; do t=$((t+3)); (( t > $3 )) && fail "$1 not $2 within $3 s"; sleep 3; done; echo "  $2 after ${t}s"; }

log "N1 lost before booking -> UNKNOWN -> NOT_FOUND inside the window (still UNKNOWN) -> FAILED after ${FINALITY_S}s"
ID=$(pay 5666 "FIN-N1-$RUN"); echo "  mx_txn_id $ID"
wait_state "$ID" UNKNOWN 60
t=0; until [[ ",$(journal_types "$ID")," == *",INQUIRY_NOT_FOUND,"* ]]; do t=$((t+3)); (( t > 90 )) && fail "no NOT_FOUND inquiry inside the window"; sleep 3; done
[[ "$(state "$ID")" == UNKNOWN && "$(partner_status "$ID")" == PENDING ]] || fail "NOT_FOUND inside the window changed the payment"
echo "  NOT_FOUND inside the window: still UNKNOWN, partner PENDING"
wait_state "$ID" FAILED $(( FINALITY_S * 3 ))
read -r EV US <<<"$(sql "SELECT evidence->>'evidence_type', evidence->>'unknown_for_s' FROM mx_journal WHERE mx_txn_id = '$ID' AND to_state = 'FAILED'" | tr '|' ' ')"
[[ "$EV" == NGB_NOT_FOUND_AFTER_FINALITY ]] || fail "FAILED evidence $EV"
(( US >= FINALITY_S )) || fail "FAILED after only ${US}s UNKNOWN (window ${FINALITY_S}s)"
ELAPSED=$(sql "SELECT round(extract(epoch FROM (SELECT recorded_at FROM mx_journal WHERE mx_txn_id = '$ID' AND to_state = 'FAILED')
               - (SELECT min(recorded_at) FROM mx_journal WHERE mx_txn_id = '$ID' AND to_state = 'UNKNOWN')))")
(( ELAPSED >= FINALITY_S )) || fail "journal shows FAILED ${ELAPSED}s after UNKNOWN"
NF=$(sql "SELECT count(*) FROM mx_journal WHERE mx_txn_id = '$ID' AND entry_type = 'INQUIRY_NOT_FOUND'")
[[ "$(submits "MXE$ID")" == 1 && "$(posted "MXE$ID")" == 0 ]] || fail "SubmitTransfer calls $(submits "MXE$ID"), posted $(posted "MXE$ID")"
t=0; until [[ "$(partner_status "$ID")" == FAILED ]]; do t=$((t+3)); (( t > 30 )) && fail "partner not FAILED"; sleep 3; done
echo "  FAILED ${ELAPSED}s after UNKNOWN (evidence $EV, unknown_for_s $US) after $NF NOT_FOUND inquiries inside the window; one SubmitTransfer, no posting; partner FAILED"

log "N2 posted, reply late -> UNKNOWN -> COMPLETED by inquiry (the short window never fails a posted payment)"
ID=$(pay 5777 "FIN-N2-$RUN"); echo "  mx_txn_id $ID"
wait_state "$ID" UNKNOWN 60
wait_state "$ID" COMPLETED $(( FINALITY_S * 2 ))
[[ "$(submits "MXE$ID")" == 1 && "$(posted "MXE$ID")" == 1 ]] || fail "postings for N2"
echo "  COMPLETED by inquiry, one posting"
echo
echo "finality cases PASS"
