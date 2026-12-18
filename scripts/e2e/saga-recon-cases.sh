#!/usr/bin/env bash
# M5 cases on the live compose stack (after run.sh): CPR permit-fee saga (CH-45) and settlement reconciliation
# (CH-40). Partners go through the gateway (Permit Fees API + Payments API); operator actions (four-eyes refund
# release, resolution) go to MXTL directly, as the ops console would. Evidence: MXTL saga/ledger state, the
# CPR mock's call journal, the settlement tables.
#   F1 happy path: quote (reused on a second GET) -> PERMIT_FEE payment -> RegisterFeePaid -> REGISTERED
#   F2 CPR timeout: reply after MI's timeout -> CPR_UNKNOWN; no refund can be released (CH-13 rule 2);
#      four-eyes resolution REGISTERED with written evidence
#   F3 definitive refusal (listed code) -> COMPENSATING; one-person release refused; two-person release ->
#      REFUND transaction to NGB -> REFUNDED
#   F4 quote expired at CPR -> LATE_REG_REQUESTED -> late registration -> REGISTERED (two attempt records)
#   F5 request fails the CPR schema in MI -> step DEFECT, nothing sent to CPR
#   R1 match -> SETTLED; R2 amount mismatch -> RECON_EXCEPTION + FIELD_MISMATCH break, partner still COMPLETED;
#   R3 missing in file -> RECON_EXCEPTION + MISSING_IN_FILE break; R4 unknown in file -> UNMATCHED_BANK_RECORD
#   break, no transaction created; R5 truncated file -> QUARANTINED, no record staged
set -euo pipefail
source "$(dirname "$0")/approval.sh"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_DIR="$ROOT/deploy/compose"
TOKEN="$(cat "$COMPOSE_DIR/.e2e/partner-token")"
GW="https://localhost:8243"
MXTL="http://localhost:8080"
NGB="http://localhost:8089"
CPR="http://localhost:8091"
RUN="$(date +%s)"
log() { printf '\n== %s\n' "$*"; }
sql() { (cd "$COMPOSE_DIR" && docker compose exec -T postgres psql -U mxtl_owner -d mxtl -At -c "$1"); }
next_seq() {  # the next regular settlement-file sequence of this year (the demo console may have used earlier ones)
  echo $(( $(sql "SELECT coalesce(max(file_seq),0) FROM mx_settlement_file WHERE replaces IS NULL AND status <> 'QUARANTINED' AND EXTRACT(YEAR FROM business_date) = EXTRACT(YEAR FROM current_date)") + 1 ))
}
fail() { echo "CASE FAILED: $*" >&2; dump; exit 1; }
dump() {
  [[ -n "${SAGA:-}" ]] && { echo "saga: $(curl -s -H "$(RH)" "$MXTL/v1/sagas/$SAGA")"; echo "journal: $(sql "SELECT string_agg(entry_type || ':' || coalesce(to_state,'-'), ',' ORDER BY id) FROM mx_saga_journal WHERE saga_id = '$SAGA'")"; } || true
  echo "cpr calls: $(curl -s "$CPR/__admin/calls" | jq -c '[.calls[] | {op, permit_id, business_ref}]' | tail -c 1500)"
  echo "settlement files: $(curl -s -H "$(RH)" "$MXTL/v1/settlement-files" | head -c 1500)"
  echo "rejections: $(sql "SELECT string_agg(left(evidence::text, 300), ' | ') FROM mx_journal WHERE to_state = 'REJECTED' AND recorded_at > now() - interval '3 minutes'")"
  echo "--- mi (last 5 min, fee/settlement lines)"
  (cd "$COMPOSE_DIR" && docker compose logs --no-color --since 5m mi) | grep -v 'has been deployed\|Initializing' \
    | grep -iE 'permit|cpr|saga|settlement|sftp|file|connector|error|exception|caused' | grep -v non-existent | tail -80 || true
  echo "--- mxtl (last 5 min, warn/error)"
  (cd "$COMPOSE_DIR" && docker compose logs --no-color --since 5m mxtl) | grep -iE 'warn|error|exception' | tail -40 || true
}

quote() {  # permit -> sets QS (status) and QB (body) in this shell
  QS=$(curl -sk -o /tmp/quote.body -w '%{http_code}' "$GW/permits/v1/$1/fee" -H "Authorization: Bearer $TOKEN")
  QB=$(cat /tmp/quote.body)
}
pay() {  # amount ref purpose [quote_id] -> mx_txn_id
  local body r
  body=$(jq -nc --arg a "$1" --arg r "$2" --arg p "$3" --arg q "${4:-}" \
    '{op_payment_ref:$r, amount:$a, currency:"IQD", creditor:{ngb_account:"NGB0012345678"}, purpose:$p}
     + (if $q == "" then {} else {quote_id:$q} end)')
  r=$(curl -sk -w '\n%{http_code}' -X POST "$GW/payments/v1/" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
    -H "Idempotency-Key: $(cat /proc/sys/kernel/random/uuid)" -d "$body")
  [[ "$(tail -1 <<<"$r")" == 202 ]] || fail "accept for $2 returned $(tail -1 <<<"$r"): $(head -1 <<<"$r")"
  head -1 <<<"$r" | jq -r .mx_txn_id
}
saga_of() { curl -s -H "$(RH)" "$MXTL/v1/sagas/by-payment/$1" | jq -r .saga_id; }
saga_state() { curl -s -H "$(RH)" "$MXTL/v1/sagas/$1" | jq -r .state; }
wait_saga() {  # saga state timeout
  local t=0; until [[ "$(saga_state "$1")" == "$2" ]]; do
    t=$((t+3)); (( t > $3 )) && fail "saga $1 not $2 within $3 s (is $(saga_state "$1"))"; sleep 3; done; echo "  saga $2 after ${t}s"
}
state() { sql "SELECT state FROM mx_transaction WHERE mx_txn_id = '$1'"; }
wait_state() {
  local t=0; until [[ "$(state "$1")" == "$2" ]]; do
    t=$((t+3)); (( t > $3 )) && fail "$1 not $2 within $3 s (is $(state "$1"))"; sleep 3; done; echo "  $1 $2 after ${t}s"
}
cpr_calls() {  # op saga_id -> count at the mock
  curl -s "$CPR/__admin/calls" | jq --arg o "$1" --arg s "$2" '[.calls[] | select(.op == $o and .business_ref == $s)] | length'
}
attempts() { sql "SELECT count(*) FROM mx_saga_journal WHERE saga_id = '$1' AND entry_type = 'CPR_ATTEMPT_STARTED'"; }
fee_payment() {  # permit -> sets QID, ID, SAGA
  quote "$1"; local b="$QB"; [[ "$QS" == 200 ]] || fail "quote for $1 returned $QS: $b"
  QID=$(jq -r .quote_id <<<"$b"); local amt; amt=$(jq -r .amount <<<"$b")
  [[ "$QID" =~ ^[0-9A-Z]{26}$ ]] || fail "no quote_id for $1: $b"
  ID=$(pay "$amt" "FEE-$1" PERMIT_FEE "$QID")
  local t=0; until SAGA=$(saga_of "$ID") && [[ "$SAGA" =~ ^[0-9A-Z]{26}$ ]]; do
    t=$((t+2)); (( t > 30 )) && fail "no saga for payment $ID"; sleep 2; done
  echo "  permit $1 quote $QID payment $ID saga $SAGA"
}
op() {  # method path json -> status (body in /tmp/op.body); approval endpoints carry the approver's signed token
  approval_args "$2" "$3"
  curl -s -o /tmp/op.body -w '%{http_code}' -X "$1" "$MXTL$2" -H 'Content-Type: application/json' "${APPROVAL_ARGS[@]}" -d "$3"
}

# ------------------------------------------------------------------------------------------------ saga
log "Layer probes (status + body): MXTL quote endpoints direct, then the fee API through the gateway"
probe() { echo "--- $1"; shift; curl -sk -o /tmp/probe.body -w 'HTTP %{http_code}\n' "$@" || true; head -c 400 /tmp/probe.body; echo; }
probe "MXTL GET live quote, none yet (expect 404)" "$MXTL/v1/quotes/live?permit_id=PROBE-$RUN" -H 'X-MX-Client-Id: probe-client'
probe "MXTL POST quote (expect 201)" -X POST "$MXTL/v1/quotes" -H 'X-MX-Client-Id: probe-client' -H 'Content-Type: application/json' \
  -d "{\"permit_id\":\"PROBE-$RUN\",\"cpr_quote_ref\":\"CPRQ-PROBE-$RUN\",\"amount\":\"25000.000\",\"currency\":\"IQD\",\"expires_at\":\"$(date -u -d '+20 min' +%Y-%m-%dT%H:%M:%SZ)\",\"cpr_response\":\"probe\"}"
probe "CPR mock QuoteFee direct, unsigned (expect 500 wsse:InvalidSecurity since M16)" -X POST "$CPR/cpr/fees" -H 'Content-Type: text/xml' -H 'X-Lab-Direct: 1' \
  -d '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"><soapenv:Body><cpr:QuoteFee xmlns:cpr="urn:example:cpr:fees:v1"><cpr:PermitId>PROBE-X</cpr:PermitId></cpr:QuoteFee></soapenv:Body></soapenv:Envelope>'
probe "gateway GET fee (expect 200)" "$GW/permits/v1/PROBE2-$RUN/fee" -H "Authorization: Bearer $TOKEN"
(cd "$COMPOSE_DIR" && docker compose logs --no-color --since 2m mi) | grep -E 'permit-fee|PermitFees' | tail -5 || true

case_f1() {
  log "F1: quote reused, PERMIT_FEE paid, RegisterFeePaid once -> REGISTERED"
  P="PMT-$RUN-OK"
  quote "$P"; B1="$QB"; [[ "$QS" == 200 ]] || fail "first quote $QS: $B1"
  quote "$P"; B2="$QB"; [[ "$QS" == 200 ]] || fail "second quote $QS: $B2"
  [[ "$(jq -r .quote_id <<<"$B1")" == "$(jq -r .quote_id <<<"$B2")" ]] || fail "live quote not reused: $B1 / $B2"
  grep -qi 'Layla' <<<"$B1" && fail "permit holder name left MI: $B1"
  WRONG=$(jq -nc --arg q "$(jq -r .quote_id <<<"$B1")" '{op_payment_ref:"FEE-WRONG", amount:"1", currency:"IQD", creditor:{ngb_account:"NGB0012345678"}, purpose:"PERMIT_FEE", quote_id:$q}')
  S=$(curl -sk -o /tmp/op.body -w '%{http_code}' -X POST "$GW/payments/v1/" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
    -H "Idempotency-Key: $(cat /proc/sys/kernel/random/uuid)" -d "$WRONG")
  [[ "$S" == 422 ]] || fail "payment with a wrong fee amount returned $S: $(cat /tmp/op.body)"
  echo "  wrong amount -> 422 $(jq -r .type /tmp/op.body)"
  fee_payment "$P"
  wait_state "$ID" COMPLETED 120
  wait_saga "$SAGA" REGISTERED 90
  [[ "$(cpr_calls RegisterFeePaid "$SAGA")" == 1 ]] || fail "expected 1 RegisterFeePaid for $SAGA"
  echo "  1 RegisterFeePaid"
}

case_f2() {
  log "F2: CPR timeout -> CPR_UNKNOWN, no refund; four-eyes resolution"
  fee_payment "PMT-$RUN-SLOW"
  quote "PMT-$RUN-SLOW"; [[ "$QS" == 409 ]] || fail "quote while the fee is in progress returned $QS (S9: 409)"
  echo "  second quote while in progress -> 409"
  wait_saga "$SAGA" CPR_UNKNOWN 120
  [[ "$(curl -s -H "$(RH)" "$MXTL/v1/sagas/$SAGA" | jq -r .refund_txn_id)" == null ]] || fail "refund exists on an unknown"
  S=$(op POST "/v1/sagas/$SAGA/refund-release" '{"operator":"ops.a","approver":"ops.b"}')
  [[ "$S" == 409 ]] || fail "refund release on CPR_UNKNOWN returned $S: $(cat /tmp/op.body)"
  echo "  refund release refused ($S $(jq -r .type /tmp/op.body 2>/dev/null))"
  S=$(op POST "/v1/sagas/$SAGA/resolve" '{"decision":"REGISTERED","operator":"ops.a","approver":"ops.a","evidence":"x"}')
  [[ "$S" == 422 ]] || fail "one-person resolution returned $S"
  S=$(op POST "/v1/sagas/$SAGA/resolve" '{"decision":"REGISTERED","operator":"ops.a","approver":"ops.b","evidence":"CPR fee register shows business ref (lab)"}')
  [[ "$S" == 204 ]] || fail "resolution returned $S: $(cat /tmp/op.body)"
  wait_saga "$SAGA" REGISTERED 10
  [[ "$(attempts "$SAGA")" == 1 ]] || fail "expected 1 attempt record for $SAGA, saw $(attempts "$SAGA")"
}

case_f3() {
  log "F3: listed refusal -> COMPENSATING -> two-person refund release -> REFUNDED"
  fee_payment "PMT-$RUN-REF"
  wait_saga "$SAGA" COMPENSATING 120
  S=$(op POST "/v1/sagas/$SAGA/refund-release" '{"operator":"ops.a","approver":"ops.a"}')
  [[ "$S" == 422 ]] || fail "one-person refund release returned $S"
  S=$(op POST "/v1/sagas/$SAGA/refund-release" '{"operator":"fin.a","approver":"fin.b"}')
  [[ "$S" == 201 ]] || fail "refund release returned $S: $(cat /tmp/op.body)"
  RF=$(jq -r .refund_txn_id /tmp/op.body); echo "  refund $RF"
  S=$(op POST "/v1/sagas/$SAGA/refund-release" '{"operator":"fin.a","approver":"fin.b"}')
  [[ "$S" == 200 || "$S" == 409 ]] || fail "repeated release returned $S"
  [[ "$(sql "SELECT count(*) FROM mx_transaction WHERE refund_of = '$ID'")" == 1 ]] || fail "repeated release made a second refund"
  wait_saga "$SAGA" REFUNDED 150
  echo "  refund $(state "$RF"); one refund for $ID"
}

case_f4() {
  log "F4: quote expired at CPR -> late registration -> REGISTERED"
  fee_payment "PMT-$RUN-EXP"
  wait_saga "$SAGA" REGISTERED 150
  [[ "$(cpr_calls RequestLateRegistration "$SAGA")" == 1 ]] || fail "expected 1 RequestLateRegistration for $SAGA"
  [[ "$(attempts "$SAGA")" == 2 ]] || fail "expected 2 attempt records for $SAGA, saw $(attempts "$SAGA")"
  grep -q LATE_REG_REQUESTED <<<"$(sql "SELECT string_agg(coalesce(to_state,''), ',') FROM mx_saga_journal WHERE saga_id = '$SAGA'")" \
    || fail "saga never passed LATE_REG_REQUESTED"
}

case_f5() {
  log "F5: request outside the CPR schema -> step DEFECT, no CPR call"
  fee_payment "PMT-$RUN-$(printf 'L%.0s' {1..30})"   # 45 chars > CPR PermitId maxLength 40
  t=0; until [[ "$(sql "SELECT count(*) FROM mx_saga_step WHERE saga_id = '$SAGA' AND status = 'DEFECT'")" == 1 ]]; do
    t=$((t+3)); (( t > 120 )) && fail "no DEFECT step for $SAGA"; sleep 3; done
  [[ "$(cpr_calls RegisterFeePaid "$SAGA")" == 0 ]] || fail "CPR saw a registration for a defective request"
  [[ "$(saga_state "$SAGA")" == PAID ]] || fail "defect saga state $(saga_state "$SAGA")"
  echo "  DEFECT after ${t}s; saga PAID awaiting review; nothing sent"
}

case_recon() {
  log "R0: three fresh payments"
  PM=$(pay 1100 "RCN-M-$RUN" TRANSFER); PA=$(pay 1200 "RCN-A-$RUN" TRANSFER); PX=$(pay 1300 "RCN-X-$RUN" TRANSFER)
  for i in "$PM" "$PA" "$PX"; do wait_state "$i" COMPLETED 120; done
  sleep 2   # NGB's file header time has second precision; the cut-off must follow the payments
  UNKNOWN_E2E="MXE01$(tr -dc 'A-HJKMNP-TV-Z0-9' </dev/urandom | head -c 24)"
  SEQ=$(next_seq)
  REQ=$(jq -nc --argjson s "$SEQ" --arg a "MXE$PA" --arg x "MXE$PX" --arg u "$UNKNOWN_E2E" \
    '{file_seq:$s, amount_delta:{($a):"1.000"}, omit:[$x], extra:[{e2e_id:$u, amount:"50.000"}]}')
  FILE=$(curl -sf -X POST "$NGB/__admin/settlement-file" -H 'Content-Type: application/json' -d "$REQ" | jq -r .name)
  echo "  NGB wrote $FILE"

  log "R1-R4: MI pulls the file over SFTP; MXTL reconciles"
  t=0; until [[ "$(sql "SELECT status FROM mx_settlement_file WHERE name = '$FILE'")" == DONE ]]; do
    t=$((t+5)); (( t > 180 )) && fail "$FILE not reconciled within 180 s (status $(sql "SELECT status FROM mx_settlement_file WHERE name = '$FILE'"))"; sleep 5; done
  echo "  $FILE DONE after ${t}s"
  wait_state "$PM" SETTLED 30
  wait_state "$PA" RECON_EXCEPTION 30
  [[ "$(sql "SELECT break_type FROM mx_recon_break WHERE mx_txn_id = '$PA'")" == FIELD_MISMATCH ]] || fail "no FIELD_MISMATCH break for $PA"
  [[ "$(curl -sk "$GW/payments/v1/$PA" -H "Authorization: Bearer $TOKEN" | jq -r .status)" == COMPLETED ]] \
    || fail "partner status changed under RECON_EXCEPTION"
  wait_state "$PX" RECON_EXCEPTION 30
  [[ "$(sql "SELECT break_type FROM mx_recon_break WHERE mx_txn_id = '$PX'")" == MISSING_IN_FILE ]] || fail "no MISSING_IN_FILE break for $PX"
  [[ "$(sql "SELECT count(*) FROM mx_recon_break WHERE e2e_id = '$UNKNOWN_E2E' AND break_type = 'UNMATCHED_BANK_RECORD'")" == 1 ]] \
    || fail "no UNMATCHED_BANK_RECORD break for $UNKNOWN_E2E"
  [[ "$(sql "SELECT count(*) FROM mx_transaction WHERE e2e_id = '$UNKNOWN_E2E'")" == 0 ]] || fail "a transaction was created for an unknown record"
  echo "  match SETTLED; mismatch and missing RECON_EXCEPTION with breaks; unknown record -> break only"
  echo "  states now: $(sql "SELECT string_agg(state || '=' || n, ' ') FROM (SELECT state, count(*) n FROM mx_transaction GROUP BY state) s")"

  log "R5: truncated file -> QUARANTINED, nothing staged"
  BAD=$(curl -sf -X POST "$NGB/__admin/settlement-file" -H 'Content-Type: application/json' -d "{\"file_seq\":$((SEQ+1)),\"truncate\":true}" | jq -r .name)
  t=0; until [[ "$(sql "SELECT status FROM mx_settlement_file WHERE name = '$BAD'")" == QUARANTINED ]]; do
    t=$((t+5)); (( t > 120 )) && fail "$BAD not quarantined within 120 s"; sleep 5; done
  [[ "$(sql "SELECT count(*) FROM mx_settlement_record r JOIN mx_settlement_file f USING (file_id) WHERE f.name = '$BAD'")" == 0 ]] \
    || fail "records staged from a quarantined file"
  echo "  $BAD QUARANTINED after ${t}s ($(sql "SELECT reason FROM mx_settlement_file WHERE name = '$BAD'"))"
}

# Each case runs in its own subshell: a failure is reported and the next case still runs (one CI cycle shows
# every remaining problem). The script fails at the end if any case failed.
FAILED=()
for c in case_f1 case_f2 case_f3 case_f4 case_f5 case_recon; do
  ( set -euo pipefail; "$c" ) || FAILED+=("$c")
done
if (( ${#FAILED[@]} )); then echo "saga + recon cases FAILED: ${FAILED[*]}" >&2; exit 1; fi
log "saga + recon cases: PASS"
