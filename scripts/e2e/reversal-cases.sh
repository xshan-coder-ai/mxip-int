#!/usr/bin/env bash
# M6 reversal cases on the live compose stack (after saga-recon-cases.sh: file 1 DONE, file 2 quarantined).
# Profile reversal_mechanism: file (lab). CH-40 D-CH40-3, TBL-CH40-04, T40-12, T40-16..17, T40-22, T40-23.
#   V1 four-eyes REVERSAL_REQUESTED on a SETTLED payment: one name 422, two names -> REVERSAL_PENDING, partner REVERSING
#   V2 REVERSAL_REQUESTED then NGB's written refusal -> back to SETTLED, partner COMPLETED again
#   V3 REVERSAL_REQUESTED refused: on a FAILED payment; on a fee payment with a linked refund (never both)
#   V4 NGB re-sends file 2 with REV records, pulled over SFTP:
#        REV of V1's posting -> REVERSED, partner REVERSED
#        unrequested REV on a SETTLED payment -> RECON_EXCEPTION + UNEXPECTED_REVERSAL, partner keeps COMPLETED
#        REV citing another ngb_ref -> BREAK_EVIDENCE, state unchanged
#        REV of the refunded fee payment -> P1 REFUND_AND_REVERSAL, RECON_EXCEPTION
#   V5 file 3: a second REV for V1's posting -> P1 DUPLICATE_REVERSAL, state stays REVERSED
set -euo pipefail
source "$(dirname "$0")/approval.sh"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_DIR="$ROOT/deploy/compose"
TOKEN="$(cat "$COMPOSE_DIR/.e2e/partner-token")"
GW="https://localhost:8243"
MXTL="http://localhost:8080"
NGB="http://localhost:8089"
log() { printf '\n== %s\n' "$*"; }
sql() { (cd "$COMPOSE_DIR" && docker compose exec -T postgres psql -U mxtl_owner -d mxtl -At -c "$1"); }
next_seq() {  # the next regular settlement-file sequence of this year (the demo console may have used earlier ones)
  echo $(( $(sql "SELECT coalesce(max(file_seq),0) FROM mx_settlement_file WHERE replaces IS NULL AND status <> 'QUARANTINED' AND EXTRACT(YEAR FROM business_date) = EXTRACT(YEAR FROM current_date)") + 1 ))
}
fail() { echo "CASE FAILED: $*" >&2; dump; exit 1; }
dump() {
  echo "rows: $(sql "SELECT string_agg(mx_txn_id || '=' || state, ' ') FROM mx_transaction WHERE mx_txn_id IN ('${A:-}','${B:-}','${C:-}','${D:-}','${E:-}')")"
  echo "files: $(sql "SELECT string_agg(name || ':' || status || ':' || coalesce(reason,''), ' | ' ORDER BY file_id) FROM mx_settlement_file")"
  echo "rev outcomes: $(sql "SELECT string_agg(e2e_id || ':' || ngb_ref || ':' || coalesce(outcome,'NULL'), ' | ') FROM mx_settlement_record WHERE rec_type = 'REV'")"
  echo "--- mi (settlement lines, last 5 min)"
  (cd "$COMPOSE_DIR" && docker compose logs --no-color --since 5m mi) | grep -iE 'settlement|sftp' | grep -v SftpClientFactory | tail -30 || true
  echo "--- mxtl (warn/error, last 5 min)"
  (cd "$COMPOSE_DIR" && docker compose logs --no-color --since 5m mxtl) | grep -iE 'warn|error|exception' | tail -30 || true
}
state() { sql "SELECT state FROM mx_transaction WHERE mx_txn_id = '$1'"; }
partner() { curl -sk "$GW/payments/v1/$1" -H "Authorization: Bearer $TOKEN" | jq -r .status; }
op() {  # path json -> status (body in /tmp/op.body); approval endpoints carry the approver's signed token
  approval_args "$1" "$2"
  curl -s -o /tmp/op.body -w '%{http_code}' -X POST "$MXTL$1" -H 'Content-Type: application/json' "${APPROVAL_ARGS[@]}" -d "$2"
}
wait_state() {
  local t=0; until [[ "$(state "$1")" == "$2" ]]; do
    t=$((t+5)); (( t > $3 )) && fail "$1 not $2 within $3 s (is $(state "$1"))"; sleep 5; done; echo "  $1 $2 after ${t}s"
}
wait_file() {  # name status timeout
  local t=0; until [[ "$(sql "SELECT status FROM mx_settlement_file WHERE name = '$1' ORDER BY file_id DESC LIMIT 1")" == "$2" ]]; do
    t=$((t+5)); (( t > $3 )) && fail "$1 not $2 within $3 s"; sleep 5; done; echo "  $1 $2 after ${t}s"
}
breaks() { sql "SELECT count(*) FROM mx_recon_break WHERE mx_txn_id = '$1' AND break_type = '$2'"; }

log "Pick settled payments from the earlier cases"
# The gateway partner's own payments only (the partner reads them back through the gateway); internal test clients
# (relay bench, decimal profile cases) are not visible to it.
GW_CLIENT=$(sql "SELECT client_id FROM mx_transaction WHERE client_id NOT IN ('mx-saga', 'relay-bench') AND client_id NOT LIKE 'partner-%'
                  GROUP BY client_id ORDER BY count(*) DESC LIMIT 1")
mapfile -t S < <(sql "SELECT mx_txn_id FROM mx_transaction WHERE state = 'SETTLED' AND purpose = 'TRANSFER'
                       AND client_id = '$GW_CLIENT' AND ngb_ref IS NOT NULL ORDER BY created_at DESC LIMIT 4")
(( ${#S[@]} == 4 )) || fail "need 4 SETTLED transfers, found ${#S[@]}"
A=${S[0]}; B=${S[1]}; C=${S[2]}; D=${S[3]}
E=$(sql "SELECT o.mx_txn_id FROM mx_transaction o JOIN mx_transaction f ON f.refund_of = o.mx_txn_id
          WHERE f.state <> 'FAILED' LIMIT 1")
[[ -n "$E" ]] || fail "no refunded fee payment from F3"
FAILED_ID=$(sql "SELECT mx_txn_id FROM mx_transaction WHERE state = 'FAILED' LIMIT 1")
echo "  A=$A B=$B C=$C D=$D E(refunded original)=$E ($(state "$E")) failed=$FAILED_ID"

log "V1: four-eyes REVERSAL_REQUESTED -> REVERSAL_PENDING, partner REVERSING"
S1=$(op "/v1/transactions/$A/reversal-request" '{"operator":"ops.a","approver":"ops.a","reason":"posted twice"}')
[[ "$S1" == 422 ]] || fail "one-person reversal request returned $S1"
S1=$(op "/v1/transactions/$A/reversal-request" '{"operator":"ops.a","approver":"ops.b","reason":"posted twice"}')
[[ "$S1" == 200 ]] || fail "reversal request returned $S1: $(cat /tmp/op.body)"
[[ "$(state "$A")" == REVERSAL_PENDING ]] || fail "A is $(state "$A")"
[[ "$(partner "$A")" == REVERSING ]] || fail "partner sees $(partner "$A") for A"
echo "  one name 422; A REVERSAL_PENDING, partner REVERSING"

log "V2: NGB's written refusal returns D to SETTLED"
[[ "$(op "/v1/transactions/$D/reversal-request" '{"operator":"ops.a","approver":"ops.b","reason":"suspected duplicate"}')" == 200 ]] \
  || fail "request on D: $(cat /tmp/op.body)"
S2=$(op "/v1/transactions/$D/reversal-refusal" '{"operator":"ops.a","approver":"ops.b","evidence":"NGB letter: posting valid (lab)"}')
[[ "$S2" == 200 ]] || fail "refusal returned $S2: $(cat /tmp/op.body)"
[[ "$(state "$D")" == SETTLED ]] || fail "D is $(state "$D") after refusal"
[[ "$(partner "$D")" == COMPLETED ]] || fail "partner sees $(partner "$D") for D"
echo "  D SETTLED again; partner COMPLETED"

log "V3: refused on a FAILED payment and on a payment with a linked refund (never both)"
if [[ -n "$FAILED_ID" ]]; then
  S3=$(op "/v1/transactions/$FAILED_ID/reversal-request" '{"operator":"ops.a","approver":"ops.b","reason":"x"}')
  [[ "$S3" == 409 ]] || fail "reversal of a FAILED payment returned $S3"
fi
S3=$(op "/v1/transactions/$E/reversal-request" '{"operator":"ops.a","approver":"ops.b","reason":"x"}')
[[ "$S3" == 409 && "$(jq -r .type /tmp/op.body)" == *refund-linked ]] || fail "reversal with a refund returned $S3: $(cat /tmp/op.body)"
echo "  FAILED 409; refund linked 409 refund-linked"

log "V4: NGB sends the next file with REV records; MI pulls it over SFTP"
REQ=$(jq -nc --argjson s "$(next_seq)" --arg a "MXE$A" --arg b "MXE$B" --arg c "MXE$C" --arg e "MXE$E" \
  '{file_seq:$s, posts:false, reversals:[{e2e_id:$a}, {e2e_id:$b}, {e2e_id:$c, orig_ngb_ref:"NGBOTHERPOST1"}, {e2e_id:$e}]}')
F2=$(curl -sf -X POST "$NGB/__admin/settlement-file" -H 'Content-Type: application/json' -d "$REQ" | jq -r .name)
echo "  NGB wrote $F2"
wait_file "$F2" DONE 180
wait_state "$A" REVERSED 30
[[ "$(partner "$A")" == REVERSED ]] || fail "partner sees $(partner "$A") for A"
wait_state "$B" RECON_EXCEPTION 30
[[ "$(breaks "$B" UNEXPECTED_REVERSAL)" == 1 ]] || fail "no UNEXPECTED_REVERSAL break for B"
[[ "$(partner "$B")" == COMPLETED ]] || fail "partner status of B changed under RECON_EXCEPTION"
[[ "$(state "$C")" == SETTLED ]] || fail "C is $(state "$C") after a REV of another posting"
[[ "$(sql "SELECT outcome FROM mx_settlement_record WHERE e2e_id = 'MXE$C' AND rec_type = 'REV'")" == BREAK_EVIDENCE ]] \
  || fail "REV of another posting not BREAK_EVIDENCE"
wait_state "$E" RECON_EXCEPTION 30
[[ "$(sql "SELECT owner FROM mx_recon_break WHERE mx_txn_id = '$E' AND break_type = 'REFUND_AND_REVERSAL'")" == reconciliation-p1 ]] \
  || fail "no P1 REFUND_AND_REVERSAL break for E"
echo "  A REVERSED (partner REVERSED); B RECON_EXCEPTION + UNEXPECTED_REVERSAL; C evidence only; E P1 REFUND_AND_REVERSAL"

log "V5: file 3 carries a second REV for A's posting -> P1 DUPLICATE_REVERSAL"
A_REF=$(sql "SELECT ngb_ref FROM mx_transaction WHERE mx_txn_id = '$A'")
REQ=$(jq -nc --argjson s "$(next_seq)" --arg a "MXE$A" --arg r "$A_REF" '{file_seq:$s, posts:false, reversals:[{e2e_id:$a, ngb_ref:"NGBREVDUP0001", orig_ngb_ref:$r}]}')
F3=$(curl -sf -X POST "$NGB/__admin/settlement-file" -H 'Content-Type: application/json' -d "$REQ" | jq -r .name)
wait_file "$F3" DONE 180
[[ "$(breaks "$A" DUPLICATE_REVERSAL)" == 1 ]] || fail "no DUPLICATE_REVERSAL break for A"
[[ "$(state "$A")" == REVERSED ]] || fail "A is $(state "$A") after a duplicate REV"
echo "  A stays REVERSED; DUPLICATE_REVERSAL break opened"
log "reversal cases: PASS"
