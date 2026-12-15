#!/usr/bin/env bash
# M10 DR lost-window register on the live compose stack (after lost-window-cases.sh). CH-40 §6.3, TBL-CH40-07,
# D-CH33-3, TBL-CH36-09 (DR holds). Lab finality window 1 day (MXTL_DR_FINALITY_WINDOW); production placeholder 2 days.
#   G1 declaration of Orbit Pay's list needs operator and approver tokens (two people); five entries:
#      E1 listed mx_txn_id, E2 listed without id, E3 listed id accepted 5 days ago, E4 listed id accepted 1 h ago,
#      E5 a payment DC2 already holds (IN_LEDGER, no hold)
#   G2 NGB's file: E1's derived e2e_id -> MATCHED (its UNMATCHED_BANK_RECORD break joins); a record of E2's amount and
#      creditor -> CANDIDATE; an unlisted MXE record stays UNMATCHED_BANK_RECORD; E3 nothing by T+1 10:00 -> ESCALATED
#   G3 refusals: no operator token 401; one person on both tokens 422; Present citing another payment's record 422;
#      Absent while a record matches 409; Absent inside the finality window 409; Absent without NGB's letter 422
#   G4 four-eyes releases: E1 Present, E2 Present (resolved to NGB's e2e_id), E3 Absent on NGB's window report; their
#      holds end with them; E4 stays held
set -euo pipefail
source "$(dirname "$0")/approval.sh"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_DIR="$ROOT/deploy/compose"
MXTL="http://localhost:8080"
NGB="http://localhost:8089"
log() { printf '\n== %s\n' "$*"; }
sql() { (cd "$COMPOSE_DIR" && docker compose exec -T postgres psql -U mxtl_owner -d mxtl -At -c "$1"); }
fail() { echo "CASE FAILED: $*" >&2; dump; exit 1; }
dump() {
  echo "entries: $(sql "SELECT string_agg(entry_id || ':' || op_payment_ref || ':' || status || ':' || coalesce(record_file_id || '/' || record_no, '-'), ' | ' ORDER BY entry_id) FROM mx_lost_window")"
  echo "holds: $(sql "SELECT string_agg(entry_id || ':' || kind || ':' || status || ':' || coalesce(outcome,'-'), ' | ' ORDER BY hold_id) FROM mx_dr_hold")"
  echo "last response: $(head -c 600 /tmp/dr.body 2>/dev/null)"
  echo "--- mxtl (warn/error, last 5 min)"
  (cd "$COMPOSE_DIR" && docker compose logs --no-color --since 5m mxtl) | grep -iE 'warn|error|exception|lost-window' | tail -20 || true
}
call() {  # path json [header...] -> status (body in /tmp/dr.body)
  local path="$1" json="$2"; shift 2
  curl -s -o /tmp/dr.body -w '%{http_code}' -X POST "$MXTL$path" -H 'Content-Type: application/json' "$@" -d "$json"
}
expect() {  # status description path json [header...]
  local want="$1" what="$2"; shift 2
  local got; got=$(call "$@"); [[ "$got" == "$want" ]] || fail "$what: HTTP $got (expect $want)"; echo "  $what: $got"
}
post() {  # status description path json: tokens minted for the body's operator and approver
  approval_args "$3" "$4"; expect "$1" "$2" "$3" "$4" "${APPROVAL_ARGS[@]}"
}
ulid() { printf '01%s' "$(LC_ALL=C tr -dc '0-9A-HJKMNP-TV-Z' </dev/urandom | head -c 24)"; }
estatus() { sql "SELECT status FROM mx_lost_window WHERE entry_id = $1"; }
wait_entry() {  # id status timeout
  local t=0; until [[ "$(estatus "$1")" == "$2" ]]; do
    t=$((t+5)); (( t > $3 )) && fail "entry $1 not $2 within $3 s (is $(estatus "$1"))"; sleep 5; done; echo "  entry $1 $2 after ${t}s"
}
wait_file() {
  local t=0; until [[ "$(sql "SELECT status FROM mx_settlement_file WHERE name = '$1' ORDER BY file_id DESC LIMIT 1")" == "$2" ]]; do
    t=$((t+5)); (( t > $3 )) && fail "$1 not $2 within $3 s"; sleep 5; done; echo "  $1 $2 after ${t}s"
}
rec() { sql "SELECT file_id || ' ' || rec_no FROM mx_settlement_record WHERE e2e_id = '$1' ORDER BY file_id LIMIT 1"; }
iso() { date -u -d "$1" +%Y-%m-%dT%H:%M:%SZ; }

I1=$(ulid); I3=$(ulid); I4=$(ulid); U2=$(ulid); U9=$(ulid)
E5_ID=$(sql "SELECT mx_txn_id FROM mx_transaction WHERE state = 'SETTLED' ORDER BY created_at LIMIT 1")
DEC="DR-$(date -u +%Y%m%d%H%M%S)"
REG=$(jq -nc --arg d "$DEC" --arg i1 "$I1" --arg i3 "$I3" --arg i4 "$I4" --arg i5 "$E5_ID" \
  --arg now1 "$(iso '-1 hour')" --arg old "$(iso '-5 days')" '{declaration_id:$d, source:"ORBIT_PAY_LIST",
   operator:"ops.a", approver:"ops.b", entries:[
    {mx_txn_id:$i1, client_id:"orbit-pay", op_payment_ref:("DR-1-" + $d), amount:"75", currency:"IQD", creditor_account:"NGB0000000075", accepted_at:$now1},
    {client_id:"orbit-pay", op_payment_ref:("DR-2-" + $d), amount:"88", currency:"IQD", creditor_account:"NGB0000000088", accepted_at:$now1},
    {mx_txn_id:$i3, client_id:"orbit-pay", op_payment_ref:("DR-3-" + $d), amount:"66", currency:"IQD", creditor_account:"NGB0000000066", accepted_at:$old},
    {mx_txn_id:$i4, client_id:"orbit-pay", op_payment_ref:("DR-4-" + $d), amount:"44", currency:"IQD", creditor_account:"NGB0000000044", accepted_at:$now1},
    {mx_txn_id:$i5, client_id:"orbit-pay", op_payment_ref:("DR-5-" + $d), amount:"10", currency:"IQD", creditor_account:"NGB0000000010", accepted_at:$now1}]}')

log "G1 declaration $DEC (Orbit Pay's list) needs two verified people"
expect 401 "declare without an operator token" /v1/dr/lost-window "$REG"
expect 422 "operator and approver tokens name one person" /v1/dr/lost-window "$REG" \
  -H "X-MX-Operator: $(operator_jwt ops.a dr.register "$DEC")" -H "X-MX-Approval: $(approval_jwt ops.a ops-approver dr.register "$DEC")"
[[ "$(sql "SELECT count(*) FROM mx_dr_declaration WHERE declaration_id = '$DEC'")" == 0 ]] || fail "refused declaration stored"
post 201 "declare (operator ops.a, approver ops.b)" /v1/dr/lost-window "$REG"
mapfile -t E < <(sql "SELECT entry_id FROM mx_lost_window WHERE declaration_id = '$DEC' ORDER BY entry_id")
E1=${E[0]}; E2=${E[1]}; E3=${E[2]}; E4=${E[3]}; E5=${E[4]}
[[ "$(estatus "$E5")" == IN_LEDGER && "$(sql "SELECT count(*) FROM mx_dr_hold WHERE entry_id = $E5")" == 0 ]] || fail "E5 should be IN_LEDGER without holds"
[[ "$(sql "SELECT string_agg(kind, ',' ORDER BY kind) FROM mx_dr_hold WHERE entry_id = $E1 AND status = 'HELD'")" == REF,ROW ]] || fail "E1 holds"
[[ "$(sql "SELECT string_agg(kind, ',') FROM mx_dr_hold WHERE entry_id = $E2 AND status = 'HELD'")" == REF ]] || fail "E2 holds"
echo "  E1..E4 OPEN with holds (ROW+REF, REF); E5 IN_LEDGER, no hold"

log "G2 NGB's file: E1's e2e_id, a record matching E2, an unlisted MXE record"
SEQ=$(( $(sql "SELECT coalesce(max(file_seq),0) FROM mx_settlement_file WHERE replaces IS NULL AND status <> 'QUARANTINED' AND EXTRACT(YEAR FROM business_date) = EXTRACT(YEAR FROM current_date)") + 1 ))
REQ=$(jq -nc --argjson s "$SEQ" --arg a "MXE$I1" --arg b "MXE$U2" --arg c "MXE$U9" '{file_seq:$s, posts:false, extra:[
  {e2e_id:$a, amount:"75.000", creditor:"NGB0000000075", ngb_ref:"NGBDR00000001"},
  {e2e_id:$b, amount:"88.000", creditor:"NGB0000000088", ngb_ref:"NGBDR00000002"},
  {e2e_id:$c, amount:"99.000", creditor:"NGB0000000099", ngb_ref:"NGBDR00000009"}]}')
F=$(curl -sf -X POST "$NGB/__admin/settlement-file" -H 'Content-Type: application/json' -d "$REQ" | jq -r .name)
wait_file "$F" DONE 90
wait_entry "$E1" MATCHED 60
wait_entry "$E2" CANDIDATE 30
wait_entry "$E3" ESCALATED 30
[[ "$(estatus "$E4")" == OPEN ]] || fail "E4 should stay OPEN (deadline not reached)"
B1=$(sql "SELECT break_id FROM mx_recon_break WHERE e2e_id = 'MXE$I1' AND break_type = 'UNMATCHED_BANK_RECORD'")
[[ -n "$B1" && "$(sql "SELECT break_id FROM mx_lost_window WHERE entry_id = $E1")" == "$B1" ]] || fail "E1 not joined to its break"
[[ -n "$(sql "SELECT break_id FROM mx_recon_break WHERE e2e_id = 'MXE$U9' AND break_type = 'UNMATCHED_BANK_RECORD'")" ]] || fail "unlisted record without break"
[[ "$(sql "SELECT count(*) FROM mx_lost_window WHERE e2e_id = 'MXE$U9'")" == 0 ]] || fail "unlisted record cited"
echo "  E1 MATCHED (break $B1 joins), E2 CANDIDATE, E3 ESCALATED, E4 OPEN; unlisted MXE record: UNMATCHED_BANK_RECORD only"

read -r F1 N1 <<<"$(rec "MXE$I1")"; read -r F2 N2 <<<"$(rec "MXE$U2")"; read -r F9 N9 <<<"$(rec "MXE$U9")"
log "G3 refusals"
expect 401 "Present without an operator token" "/v1/dr/lost-window/$E1/present" "{\"record_file_id\":$F1,\"record_no\":$N1}" \
  -H "X-MX-Approval: $(approval_jwt ops.b ops-approver dr.present "$E1")"
expect 422 "Present by one person on both tokens" "/v1/dr/lost-window/$E1/present" "{\"record_file_id\":$F1,\"record_no\":$N1}" \
  -H "X-MX-Operator: $(operator_jwt ops.a dr.present "$E1")" -H "X-MX-Approval: $(approval_jwt ops.a ops-approver dr.present "$E1")"
post 422 "Present E1 citing another payment's record" "/v1/dr/lost-window/$E1/present" "{\"operator\":\"ops.a\",\"approver\":\"ops.b\",\"record_file_id\":$F2,\"record_no\":$N2}"
post 409 "Absent E1 while its record is in the file" "/v1/dr/lost-window/$E1/absent" '{"operator":"ops.a","approver":"ops.b","ngb_letter":"x"}'
post 422 "Present E3 citing the unlisted record" "/v1/dr/lost-window/$E3/present" "{\"operator\":\"ops.a\",\"approver\":\"ops.b\",\"record_file_id\":$F9,\"record_no\":$N9}"
post 409 "Absent E4 inside the finality window" "/v1/dr/lost-window/$E4/absent" '{"operator":"ops.a","approver":"ops.b","ngb_letter":"NGB window report (lab)"}'
post 422 "Absent E3 without NGB's letter" "/v1/dr/lost-window/$E3/absent" '{"operator":"ops.a","approver":"ops.b"}'
[[ "$(sql "SELECT count(*) FROM mx_dr_hold WHERE status = 'RELEASED' AND entry_id IN ($E1,$E2,$E3,$E4)")" == 0 ]] || fail "a refusal released a hold"

log "G4 four-eyes releases; holds end with their entries"
post 200 "E1 Present on its record" "/v1/dr/lost-window/$E1/present" "{\"operator\":\"ops.a\",\"approver\":\"ops.b\",\"record_file_id\":$F1,\"record_no\":$N1}"
post 200 "E2 Present on the candidate" "/v1/dr/lost-window/$E2/present" "{\"operator\":\"ops.c\",\"approver\":\"ops.b\",\"record_file_id\":$F2,\"record_no\":$N2}"
[[ "$(sql "SELECT resolved_mx_txn_id FROM mx_lost_window WHERE entry_id = $E2")" == "$U2" ]] || fail "E2 not resolved to NGB's e2e_id"
post 200 "E3 Absent on NGB's window report" "/v1/dr/lost-window/$E3/absent" '{"operator":"ops.a","approver":"ops.d","ngb_letter":"NGB window report 2026-12: no posting (lab)"}'
[[ "$(sql "SELECT string_agg(entry_id || ':' || outcome || ':' || operator || '/' || approver, ' ' ORDER BY hold_id) FROM mx_dr_hold WHERE status = 'RELEASED'")" \
   == "$E1:PRESENT:ops.a/ops.b $E1:PRESENT:ops.a/ops.b $E2:PRESENT:ops.c/ops.b $E3:ABSENT:ops.a/ops.d $E3:ABSENT:ops.a/ops.d" ]] || fail "released holds"
[[ "$(sql "SELECT string_agg(kind || ':' || status, ',' ORDER BY kind) FROM mx_dr_hold WHERE entry_id = $E4")" == "REF:HELD,ROW:HELD" ]] || fail "E4 holds"
post 409 "E1 again (already Present)" "/v1/dr/lost-window/$E1/present" "{\"operator\":\"ops.a\",\"approver\":\"ops.b\",\"record_file_id\":$F1,\"record_no\":$N1}"
echo "  E1, E2 PRESENT; E3 ABSENT; holds released with evidence and two verified names; E4 still held"
echo
echo "dr cases PASS"
