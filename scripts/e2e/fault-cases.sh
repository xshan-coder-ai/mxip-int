#!/usr/bin/env bash
# LAB-3 fault cases (handbook CASE_STUDY I2, CH-38/CH-39, CH-57 TBL-CH57-03). Runs after run.sh on the
# live compose stack. Faults are injected by mock mode or by Toxiproxy on the MI -> NGB dispatch path;
# inquiry goes direct to the mock, so it stays healthy.
#   A  connection refused (proxy disabled)  -> NOT_SENT, retried with the same e2e_id -> COMPLETED
#   B  posted, reply lost (timeout toxic)   -> UNKNOWN -> COMPLETED by inquiry
#   C  posted, reply late (mock, 15 s > 10 s read timeout) -> UNKNOWN -> COMPLETED by inquiry; late reply never applied
#   D  documented business fault (mock)     -> FAILED with definitive evidence
#   E  five late replies, 2.3 s apart       -> each given up on after NgbCoreBankEP's own timeout, not MI's sweep (P-019)
#   F  posted, answered 401 (mock), no sign-in at the bank -> UNKNOWN -> COMPLETED by inquiry; never sent again (P-020)
# Each case asserts the ledger journal and exactly one SubmitTransfer per e2e_id at the mock.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_DIR="$ROOT/deploy/compose"
TOKEN="$(cat "$COMPOSE_DIR/.e2e/partner-token")"
GW="https://localhost:8243/payments/v1"
TOXI="http://localhost:8474"
WM="http://localhost:8089"
RUN="$(date +%s)"
fail() { echo "CASE FAILED: $*" >&2; dump; exit 1; }
log() { printf '\n== %s\n' "$*"; }

sql() { (cd "$COMPOSE_DIR" && docker compose exec -T postgres psql -U mxtl_owner -d mxtl -At -c "$1"); }
journal_types() { sql "SELECT string_agg(entry_type, ',' ORDER BY id) FROM mx_journal WHERE mx_txn_id = '$1'"; }
state() { sql "SELECT state FROM mx_transaction WHERE mx_txn_id = '$1'"; }
postings() {  # SubmitTransfer calls at the mock for e2e_id $1
  curl -s "$WM/__admin/requests" | jq --arg e "$1" '[.requests[] | select(.request.body | test("SubmitTransferRequest")) | select(.request.body | contains($e))] | length'
}
dump() {
  [[ -n "${ID:-}" ]] && { echo "journal for $ID: $(journal_types "$ID")"; echo "state: $(state "$ID")"; } || true
  echo "--- mi (last 4 min, dispatch/fault lines)"
  (cd "$COMPOSE_DIR" && docker compose logs --no-color --since 4m mi) | grep -vE 'non-existent|payments-accept' \
    | grep -iE 'dispatch|fault|outcome|error|warn|exception|caused|101[0-9]{3}|303001' | tail -60 || true
}

pay() {  # amount ref -> mx_txn_id
  local body resp
  body=$(jq -nc --arg a "$1" --arg r "$2" '{op_payment_ref:$r, amount:$a, currency:"IQD", creditor:{ngb_account:"NGB0012345678"}, purpose:"TRANSFER"}')
  resp=$(curl -sk -w '\n%{http_code}' -X POST "$GW/" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
    -H "Idempotency-Key: $(cat /proc/sys/kernel/random/uuid)" -d "$body")
  [[ "$(tail -1 <<<"$resp")" == 202 ]] || fail "accept for $2 returned $(tail -1 <<<"$resp"): $(head -1 <<<"$resp")"
  head -1 <<<"$resp" | jq -r .mx_txn_id
}
wait_journal() {  # id entry_type timeout
  local t=0; until [[ ",$(journal_types "$1")," == *",$2,"* ]]; do
    t=$((t+3)); (( t > $3 )) && fail "no $2 for $1 within $3 s"; sleep 3; done; echo "  $2 after ${t}s"
}
wait_state() {  # id state timeout
  local t=0; until [[ "$(state "$1")" == "$2" ]]; do
    t=$((t+3)); (( t > $3 )) && fail "$1 not $2 within $3 s"; sleep 3; done; echo "  $2 after ${t}s"
}
partner_status() { curl -sk "$GW/$1" -H "Authorization: Bearer $TOKEN" | jq -r .status; }
one_posting() { local n; n=$(postings "MXE$1"); [[ "$n" == 1 ]] || fail "expected 1 SubmitTransfer for MXE$1, saw $n"; echo "  1 posting at NGB"; }

log "Case A: connection refused -> NOT_SENT -> retried -> COMPLETED"
curl -sf -X POST "$TOXI/proxies/ngb" -d '{"enabled":false}' >/dev/null
ID=$(pay 1000 "CASE-A-$RUN"); echo "  mx_txn_id $ID"
wait_journal "$ID" OUTCOME_NOT_SENT 60
[[ "$(postings "MXE$ID")" == 0 ]] || fail "NGB saw a request while the proxy refused connections"
[[ "$(partner_status "$ID")" == PENDING ]] || fail "partner status not PENDING during refusal"
curl -sf -X POST "$TOXI/proxies/ngb" -d '{"enabled":true}' >/dev/null
wait_state "$ID" COMPLETED 150
one_posting "$ID"

log "Case B: posted, reply lost -> UNKNOWN -> COMPLETED by inquiry"
curl -sf -X POST "$TOXI/proxies/ngb/toxics" \
  -d '{"name":"reply_lost","type":"timeout","stream":"downstream","toxicity":1.0,"attributes":{"timeout":0}}' >/dev/null
ID=$(pay 2000 "CASE-B-$RUN"); echo "  mx_txn_id $ID"
wait_journal "$ID" OUTCOME_AMBIGUOUS 60
curl -sf -X DELETE "$TOXI/proxies/ngb/toxics/reply_lost" >/dev/null
[[ "$(state "$ID")" == UNKNOWN ]] || fail "expected UNKNOWN after the lost reply, got $(state "$ID")"
[[ "$(partner_status "$ID")" == PENDING ]] || fail "partner status not PENDING while UNKNOWN"
wait_journal "$ID" INQUIRY_RESOLVED 180
wait_state "$ID" COMPLETED 10
one_posting "$ID"

log "Case C: posted, reply late (after the read timeout) -> UNKNOWN -> COMPLETED by inquiry"
ID=$(pay 3777 "CASE-C-$RUN"); echo "  mx_txn_id $ID"
wait_journal "$ID" OUTCOME_AMBIGUOUS 60
wait_journal "$ID" INQUIRY_RESOLVED 180
wait_state "$ID" COMPLETED 10
[[ ",$(journal_types "$ID")," != *",OUTCOME_COMPLETED,"* ]] || fail "late reply was applied after UNKNOWN"
one_posting "$ID"

log "Case D: documented business fault -> FAILED with evidence"
ID=$(pay 4999 "CASE-D-$RUN"); echo "  mx_txn_id $ID"
wait_state "$ID" FAILED 60
[[ "$(sql "SELECT evidence->>'fault_code' FROM mx_journal WHERE mx_txn_id = '$ID' AND to_state = 'FAILED'")" == *InsufficientFunds* ]] \
  || fail "FAILED without the bank's fault code"
[[ "$(partner_status "$ID")" == FAILED ]] || fail "partner status not FAILED"
echo "  FAILED with fault_code InsufficientFunds"

log "Case E: MI waits for the bank as long as NgbCoreBankEP says (P-019)"
LIMIT_MS=$(sed -n 's:.*<duration>\([0-9]*\)</duration>.*:\1:p' "$ROOT/integration/mi/src/main/wso2mi/artifacts/endpoints/NgbCoreBankEP.xml" | head -1)
MOST_MS=$((LIMIT_MS + 2500))               # one 1 s sweep, plus 1.5 s for the calls around it
IDS=()
for i in 1 2 3 4 5; do                     # 9.2 s apart on the sweep's clock: with the 15 s default at least one is over
  IDS+=("$(pay 3777 "CASE-E-$RUN-$i")"); sleep 2.3
done
for ID in "${IDS[@]}"; do
  wait_journal "$ID" OUTCOME_AMBIGUOUS 60
  WAITED=$(sql "SELECT round(1000 * extract(epoch FROM max(recorded_at) FILTER (WHERE entry_type = 'OUTCOME_AMBIGUOUS')
                 - max(recorded_at) FILTER (WHERE entry_type = 'ATTEMPT_STARTED'))) FROM mx_journal WHERE mx_txn_id = '$ID'")
  (( WAITED >= LIMIT_MS && WAITED <= MOST_MS )) || fail "MI waited $WAITED ms for the bank, allowed $LIMIT_MS to $MOST_MS"
  echo "  MI waited $WAITED ms (allowed $LIMIT_MS to $MOST_MS)"
done
for ID in "${IDS[@]}"; do wait_state "$ID" COMPLETED 180; one_posting "$ID"; done

log "Case F: 401 from a bank the platform does not sign in to -> UNKNOWN, never sent again (P-020)"
ID=$(pay 1401401 "CASE-F-$RUN"); echo "  mx_txn_id $ID"
wait_journal "$ID" OUTCOME_AMBIGUOUS 60
one_posting "$ID"
wait_journal "$ID" INQUIRY_RESOLVED 180
wait_state "$ID" COMPLETED 10
[[ ",$(journal_types "$ID")," != *",OUTCOME_NOT_SENT,"* ]] || fail "a 401 without a sign-in was taken as not sent"
one_posting "$ID"

log "All fault cases passed"
