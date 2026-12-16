#!/usr/bin/env bash
# M11 full-mode DR drill on the live compose stack (last case; the oracle then runs against DC2).
# CH-33 FIG-CH33-02 (declare and fence, start DC2 with dispatch off, reconcile and resume), D-CH33-1/2/3,
# CH-36 TBL-CH36-09 (DR hold, DR_RUNBOOK attempt, DR_EPOCH), CH-40 TBL-CH40-07; P-010 (409 dr-hold, claims refused).
#   S0 DC2 = streaming replica of DC1 (base backup + slot), caught up
#   S1 PH accepted and replicated, then the replication link is cut while NGB is slow: DC1 posts PH, DC2 still
#      shows it RECEIVED/SUBMITTING
#   S2 lost window: PL1, PL2 accepted, posted and webhooked by DC1 only
#   S3 fence DC1 (MXTL, then PostgreSQL stopped, disks kept); promote DC2; MXTL restarts on DC2 with the site hold on
#   S4 runbook (operator + approver tokens): declare FULL; DR_EPOCH; full mode -> PH DR attempt -> UNKNOWN -> inquiry
#      COMPLETED (never re-sent); PN0 accepted under the hold stays RECEIVED (claims refused)
#   S5 Orbit Pay's list: PL1 (with key), PL2 -> held; partner retries -> 409 dr-hold; NGB's file -> MATCHED; four-eyes
#      Present; recreate under their mx_txn_id -> DR attempt -> the waiting records match -> SETTLED, webhooks at
#      sequences above DC1's
#   S6 resume: PN0 re-driven and posted; PN1 accepted and posted on DC2; every e2e_id posted exactly once
set -euo pipefail
source "$(dirname "$0")/approval.sh"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_DIR="$ROOT/deploy/compose"
TOKEN="$(cat "$COMPOSE_DIR/.e2e/partner-token")"
GW="https://localhost:8243"
MXTL="http://localhost:8080"
NGB="http://localhost:8089"
OP="http://localhost:8090"
TOXI="http://localhost:8474"
cd "$COMPOSE_DIR"
DC=(docker compose -f docker-compose.yml -f .e2e/docker-compose.e2e.yml)
log() { printf '\n== %s\n' "$*"; }
sql1() { "${DC[@]}" exec -T postgres psql -U mxtl_owner -d mxtl -At -c "$1"; }
sql2() { "${DC[@]}" --profile dr exec -T postgres-dc2 psql -U mxtl_owner -d mxtl -At -c "$1"; }
fail() { echo "CASE FAILED: $*" >&2; dump; exit 1; }
dump() {
  echo "dc2 site: $(curl -s -H "$(RH)" "$MXTL/v1/dr/site" 2>/dev/null | head -c 400)"
  echo "dc2 rows: $(sql2 "SELECT string_agg(mx_txn_id || '=' || state || '/' || claim_version, ' ') FROM mx_transaction WHERE op_payment_ref LIKE 'DRD-%'" 2>/dev/null)"
  echo "runbook: $(sql2 "SELECT string_agg(step || ':' || operator || '/' || coalesce(approver,'-'), ' ' ORDER BY id) FROM mx_dr_runbook" 2>/dev/null)"
  echo "last response: $(head -c 600 /tmp/drd.body 2>/dev/null)"
  echo "--- mxtl (warn/error, last 5 min)"
  "${DC[@]}" logs --no-color --since 5m mxtl | grep -iE 'warn|error|exception|DR site' | tail -25 || true
  echo "--- mi (last 5 min)"
  "${DC[@]}" logs --no-color --since 5m mi | grep -iE 'error|fault' | tail -15 || true
}
pay() {  # amount ref -> "mx_txn_id key"
  local key body r; key=$(cat /proc/sys/kernel/random/uuid)
  body=$(jq -nc --arg a "$1" --arg r "$2" '{op_payment_ref:$r, amount:$a, currency:"IQD", creditor:{ngb_account:"NGB0012345678"}, purpose:"TRANSFER"}')
  r=$(curl -sk -w '\n%{http_code}' -X POST "$GW/payments/v1/" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
    -H "Idempotency-Key: $key" -d "$body")
  [[ "$(tail -1 <<<"$r")" == 202 ]] || fail "accept for $2 returned $(tail -1 <<<"$r"): $(head -1 <<<"$r")"
  echo "$(head -1 <<<"$r" | jq -r .mx_txn_id) $key"
}
retry() {  # amount ref key -> HTTP status (body in /tmp/drd.body)
  curl -sk -o /tmp/drd.body -w '%{http_code}' -X POST "$GW/payments/v1/" -H "Authorization: Bearer $TOKEN" \
    -H 'Content-Type: application/json' -H "Idempotency-Key: $3" \
    -d "$(jq -nc --arg a "$1" --arg r "$2" '{op_payment_ref:$r, amount:$a, currency:"IQD", creditor:{ngb_account:"NGB0012345678"}, purpose:"TRANSFER"}')"
}
calls() {  # e2e_id -> SubmitTransfer calls at the NGB mock
  curl -s "$NGB/__admin/requests" | jq --arg e "$1" '[.requests[] | select(.request.body | test("SubmitTransferRequest")) | select(.request.body | contains($e))] | length'
}
post() {  # status description path json (tokens for the body's operator and approver)
  approval_args "$3" "$4"
  local got; got=$(curl -s -o /tmp/drd.body -w '%{http_code}' -X POST "$MXTL$3" -H 'Content-Type: application/json' "${APPROVAL_ARGS[@]}" -d "$4")
  [[ "$got" == "$1" ]] || fail "$2: HTTP $got (expect $1)"; echo "  $2: $got"
}
until_eq() {  # description timeout command expected
  local t=0; until [[ "$(eval "$3" 2>/dev/null)" == "$4" ]]; do
    t=$((t+3)); (( t > $2 )) && fail "$1: '$(eval "$3" 2>/dev/null)' after $2 s (expect '$4')"; sleep 3; done; echo "  $1 after ${t}s"
}
S=$(date -u +%H%M%S)

log "S0 start DC2 as a streaming replica of DC1"
"${DC[@]}" --profile dr up -d --no-deps postgres-dc2
until_eq "DC2 in recovery" 180 'sql2 "SELECT pg_is_in_recovery()"' t
until_eq "DC1 streams to DC2" 60 "sql1 \"SELECT count(*) FROM pg_stat_replication WHERE state = 'streaming'\"" 1
until_eq "DC2 caught up" 60 'sql2 "SELECT count(*) FROM mx_journal"' "$(sql1 "SELECT count(*) FROM mx_journal")"
CID2=$("${DC[@]}" --profile dr ps -q postgres-dc2)
NET=$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}' "$CID2")

log "S1 PH replicated, then the link is cut while NGB answers slowly"
curl -sf -X POST "$TOXI/proxies/ngb/toxics" \
  -d '{"name":"dr_slow","type":"latency","stream":"downstream","toxicity":1.0,"attributes":{"latency":7000}}' >/dev/null
read -r PH PH_KEY <<<"$(pay 31 "DRD-H-$S")"
until_eq "PH on DC2" 20 "sql2 \"SELECT count(*) FROM mx_transaction WHERE mx_txn_id = '$PH'\"" 1
docker network disconnect "$NET" "$CID2"
PH_DC2=$(sql2 "SELECT state FROM mx_transaction WHERE mx_txn_id = '$PH'")
[[ "$PH_DC2" == RECEIVED || "$PH_DC2" == SUBMITTING ]] || fail "PH on DC2 is $PH_DC2 (expected RECEIVED/SUBMITTING)"
until_eq "PH COMPLETED on DC1" 60 "sql1 \"SELECT state FROM mx_transaction WHERE mx_txn_id = '$PH'\"" COMPLETED
curl -sf -X DELETE "$TOXI/proxies/ngb/toxics/dr_slow" >/dev/null
echo "  DC2 holds PH as $PH_DC2; DC1 posted it"

log "S2 lost window: PL1, PL2 on DC1 only"
read -r PL1 PL1_KEY <<<"$(pay 41 "DRD-L1-$S")"
read -r PL2 PL2_KEY <<<"$(pay 42 "DRD-L2-$S")"
until_eq "PL1 COMPLETED on DC1" 60 "sql1 \"SELECT state FROM mx_transaction WHERE mx_txn_id = '$PL1'\"" COMPLETED
until_eq "PL2 COMPLETED on DC1" 60 "sql1 \"SELECT state FROM mx_transaction WHERE mx_txn_id = '$PL2'\"" COMPLETED
until_eq "DC1 webhook for PL1 delivered" 60 "curl -s $OP/__admin/webhooks | jq -r --arg id $PL1 '[.attempts[] | select(.mx_txn_id == \$id and .status == 200)] | length > 0'" true
[[ "$(sql2 "SELECT count(*) FROM mx_transaction WHERE mx_txn_id IN ('$PL1','$PL2')")" == 0 ]] || fail "lost window reached DC2"
CLIENT=$(sql1 "SELECT client_id FROM mx_transaction WHERE mx_txn_id = '$PL1'")
AT1=$(sql1 "SELECT to_char(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') FROM mx_transaction WHERE mx_txn_id = '$PL1'")
AT2=$(sql1 "SELECT to_char(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') FROM mx_transaction WHERE mx_txn_id = '$PL2'")
DC1_SEQ=$(curl -s "$OP/__admin/webhooks" | jq --arg id "$PL1" '[.attempts[] | select(.mx_txn_id == $id and .status == 200) | .sequence] | max')
echo "  PL1, PL2 posted and webhooked (PL1 sequence $DC1_SEQ) by DC1; DC2 has neither"

log "S3 fence DC1, promote DC2, MXTL on DC2 with the site hold on"
"${DC[@]}" stop mxtl
"${DC[@]}" stop postgres
[[ "$(sql2 "SELECT pg_promote(true, 60)")" == t ]] || fail "promotion"
docker network connect --alias postgres-dc2 "$NET" "$CID2"
[[ "$(sql2 "SELECT pg_is_in_recovery()")" == f ]] || fail "DC2 still in recovery"
"${DC[@]}" -f dr-site.yml up -d --no-deps mxtl
until_eq "MXTL on DC2 ready" 180 "curl -s $MXTL/actuator/health/readiness | jq -r .status" UP
[[ "$(curl -s -H "$(RH)" "$MXTL/v1/dr/site" | jq -r .mode)" == DR_HOLD ]] || fail "site hold not on at start"
sleep 35                                                    # MI's DNS cache (JVM 30 s) forgets DC1's address
until_eq "gateway reaches DC2" 90 "curl -sk -o /dev/null -w '%{http_code}' $GW/payments/v1/$PH -H 'Authorization: Bearer $TOKEN'" 200
echo "  DC1 fenced; DC2 promoted; site hold on from start"

DEC="DRD-$S"
log "S4 runbook: declare FULL, DR_EPOCH, full mode"
DECL=$(jq -nc --arg d "$DEC" '{declaration_id:$d, mode:"FULL", operator:"ops.a", approver:"ops.b"}')
curl -s -o /tmp/drd.body -w '%{http_code}' -X POST "$MXTL/v1/dr/site/declare" -H 'Content-Type: application/json' -d "$DECL" \
  | grep -qx 401 || fail "declare without tokens"; echo "  declare without tokens: 401"
post 200 "declare $DEC (FULL)" /v1/dr/site/declare "$DECL"
read -r PN0 PN0_KEY <<<"$(pay 51 "DRD-N0-$S")"              # accepted under the hold: no claim
post 200 "DR_EPOCH" /v1/dr/site/epoch "$(jq -nc --arg d "$DEC" '{declaration_id:$d, operator:"ops.a", approver:"ops.c"}')"
[[ "$(jq -r .webhook_floor /tmp/drd.body)" == 1000000 ]] || fail "webhook floor"
EP=$(sql2 "SELECT claim_version FROM mx_transaction WHERE mx_txn_id = '$PH'"); (( EP >= 1000000 )) || fail "PH claim_version $EP below E"
post 200 "full mode" /v1/dr/site/full-mode "$(jq -nc --arg d "$DEC" '{declaration_id:$d, operator:"ops.a", approver:"ops.b"}')"
until_eq "PH COMPLETED on DC2 by inquiry" 150 "sql2 \"SELECT state FROM mx_transaction WHERE mx_txn_id = '$PH'\"" COMPLETED
[[ "$(sql2 "SELECT count(*) FROM mx_journal WHERE mx_txn_id = '$PH' AND entry_type = 'DR_ATTEMPT_UNKNOWN'")" == 1 ]] || fail "PH without DR attempt"
[[ "$(sql2 "SELECT state FROM mx_transaction WHERE mx_txn_id = '$PN0'")" == RECEIVED ]] || fail "PN0 claimed under the hold"
[[ "$(calls "MXE$PH")" == 1 && "$(calls "MXE$PN0")" == 0 ]] || fail "PH sent $(calls "MXE$PH") times, PN0 $(calls "MXE$PN0")"
echo "  PH: DR attempt -> UNKNOWN -> COMPLETED by inquiry, one SubmitTransfer; PN0 waits (claims refused)"

log "S5 Orbit Pay's list, holds, NGB's file, four-eyes Present, recreate"
REG=$(jq -nc --arg d "$DEC-LIST" --arg c "$CLIENT" --arg p1 "$PL1" --arg p2 "$PL2" --arg k1 "$PL1_KEY" --arg ph "$PH" \
  --arg r1 "DRD-L1-$S" --arg r2 "DRD-L2-$S" --arg rh "DRD-H-$S" --arg a1 "$AT1" --arg a2 "$AT2" \
  '{declaration_id:$d, source:"ORBIT_PAY_LIST", operator:"ops.a", approver:"ops.b", entries:[
     {mx_txn_id:$p1, client_id:$c, op_payment_ref:$r1, amount:"41", currency:"IQD", creditor_account:"NGB0012345678", accepted_at:$a1, idempotency_key:$k1},
     {mx_txn_id:$p2, client_id:$c, op_payment_ref:$r2, amount:"42", currency:"IQD", creditor_account:"NGB0012345678", accepted_at:$a2},
     {mx_txn_id:$ph, client_id:$c, op_payment_ref:$rh, amount:"31", currency:"IQD", creditor_account:"NGB0012345678", accepted_at:$a1}]}')
post 201 "load Orbit Pay's list" /v1/dr/lost-window "$REG"
E1=$(sql2 "SELECT entry_id FROM mx_lost_window WHERE listed_mx_txn_id = '$PL1'")
E2=$(sql2 "SELECT entry_id FROM mx_lost_window WHERE listed_mx_txn_id = '$PL2'")
[[ "$(sql2 "SELECT status FROM mx_lost_window WHERE listed_mx_txn_id = '$PH'")" == IN_LEDGER ]] || fail "PH entry"
[[ "$(retry 41 "DRD-L1-$S" "$(cat /proc/sys/kernel/random/uuid)")" == 409 && "$(jq -r .type /tmp/drd.body)" == *dr-hold ]] \
  || fail "retry of PL1's reference: $(cat /tmp/drd.body)"; echo "  partner retries PL1's reference: 409 dr-hold"
[[ "$(retry 41 "DRD-L1-$S" "$PL1_KEY")" == 409 ]] || fail "retry with PL1's key"; echo "  partner retries PL1's key: 409 dr-hold"
SEQ=$(( $(sql2 "SELECT coalesce(max(file_seq),0) FROM mx_settlement_file WHERE replaces IS NULL AND status <> 'QUARANTINED' AND EXTRACT(YEAR FROM business_date) = EXTRACT(YEAR FROM current_date)") + 1 ))
F=$(curl -sf -X POST "$NGB/__admin/settlement-file" -H 'Content-Type: application/json' \
  -d "$(jq -nc --argjson s "$SEQ" --arg a "MXE$PH" --arg b "MXE$PL1" --arg c "MXE$PL2" '{file_seq:$s, only:[$a,$b,$c]}')" | jq -r .name)
until_eq "NGB file DONE on DC2" 120 "sql2 \"SELECT status FROM mx_settlement_file WHERE name = '$F'\"" DONE
until_eq "PH SETTLED" 60 "sql2 \"SELECT state FROM mx_transaction WHERE mx_txn_id = '$PH'\"" SETTLED
until_eq "PL1 entry MATCHED" 60 "sql2 \"SELECT status FROM mx_lost_window WHERE entry_id = $E1\"" MATCHED
until_eq "PL2 entry MATCHED" 30 "sql2 \"SELECT status FROM mx_lost_window WHERE entry_id = $E2\"" MATCHED
for E in "$E1" "$E2"; do
  read -r RF RN <<<"$(sql2 "SELECT record_file_id || ' ' || record_no FROM mx_lost_window WHERE entry_id = $E")"
  post 200 "entry $E Present" "/v1/dr/lost-window/$E/present" "{\"operator\":\"ops.a\",\"approver\":\"ops.b\",\"record_file_id\":$RF,\"record_no\":$RN}"
done
post 409 "recreate PH's entry (in the ledger)" "/v1/dr/lost-window/$(sql2 "SELECT entry_id FROM mx_lost_window WHERE listed_mx_txn_id = '$PH'")/recreate" '{"operator":"ops.a","approver":"ops.b"}'
post 200 "recreate PL1 under its mx_txn_id" "/v1/dr/lost-window/$E1/recreate" '{"operator":"ops.a","approver":"ops.b"}'
post 200 "recreate PL2 under its mx_txn_id" "/v1/dr/lost-window/$E2/recreate" '{"operator":"ops.c","approver":"ops.b"}'
until_eq "PL1 SETTLED on DC2" 120 "sql2 \"SELECT state FROM mx_transaction WHERE mx_txn_id = '$PL1'\"" SETTLED
until_eq "PL2 SETTLED on DC2" 60 "sql2 \"SELECT state FROM mx_transaction WHERE mx_txn_id = '$PL2'\"" SETTLED
until_eq "DC2 webhook for PL1 above DC1's" 90 "curl -s $OP/__admin/webhooks | jq --arg id $PL1 '[.attempts[] | select(.mx_txn_id == \$id and .status == 200) | .sequence] | max >= 1000000'" true
[[ "$(calls "MXE$PL1")" == 1 && "$(calls "MXE$PL2")" == 1 ]] || fail "lost-window payments re-sent"
echo "  PL1, PL2 recreated, matched to NGB's waiting records, SETTLED; webhook sequence >= 1000000 (DC1: $DC1_SEQ); posted once"

log "S6 resume dispatch"
post 409 "resume another declaration" /v1/dr/site/resume '{"declaration_id":"DR-OTHER","operator":"ops.a","approver":"ops.b"}'
post 200 "resume" /v1/dr/site/resume "$(jq -nc --arg d "$DEC" '{declaration_id:$d, operator:"ops.a", approver:"ops.b"}')"
[[ "$(curl -s -H "$(RH)" "$MXTL/v1/dr/site" | jq -r .mode)" == NORMAL ]] || fail "site still held"
until_eq "PN0 COMPLETED after re-drive" 120 "sql2 \"SELECT state FROM mx_transaction WHERE mx_txn_id = '$PN0'\"" COMPLETED
read -r PN1 _ <<<"$(pay 52 "DRD-N1-$S")"
until_eq "PN1 COMPLETED on DC2" 120 "sql2 \"SELECT state FROM mx_transaction WHERE mx_txn_id = '$PN1'\"" COMPLETED
for p in "$PH" "$PL1" "$PL2" "$PN0" "$PN1"; do [[ "$(calls "MXE$p")" == 1 ]] || fail "$p posted $(calls "MXE$p") times"; done
echo "  every drill payment posted exactly once across both sites"
echo "  runbook: $(sql2 "SELECT string_agg(step, ' > ' ORDER BY id) FROM mx_dr_runbook")"
echo
echo "dr drill PASS"
