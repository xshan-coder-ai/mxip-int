#!/usr/bin/env bash
# M8 settlement corrections and approver identity on the live compose stack (after break-cases.sh: files 1-3 DONE,
# the truncated file 2 still quarantined). CH-40 §4.3 (labelled corrections, `replaces`), T40-05, T40-24;
# CH-47 TM47-03/TM47-04 (G-02: the approver presents a separate signed token, verified by MXTL).
#   A1 approver identity on POST /v1/settlement-files/{id}/revalidate (truncated file 2): no token, foreign key,
#      expired, other target, other action, wrong role -> refused, nothing recorded; approver = operator -> 422;
#      a valid token -> 422 still-quarantined (re-validated, never re-uploaded); the same token again -> 401 (replay)
#   C1 NGB's correction of file 4 arrives before file 4 -> quarantined (unknown original)
#   C2 file 4 (P, Q, R) -> DONE; four-eyes revalidation of the correction -> staged once, reconciled after file 4:
#        P identical -> REPEAT (stays SETTLED)
#        Q changed amount -> BREAK_CORRECTION: CORRECTION break, RECON_EXCEPTION
#        R dropped -> WITHDRAWN_IN_CORRECTION break, SETTLEMENT_BREAK -> RECON_EXCEPTION; never an automatic undo
#   C3 a second correction of file 4 -> quarantined
#   C4 both breaks closed four-eyes (approver tokens) through mx_resolve: Q SETTLED on NGB's letter, R COMPLETED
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
  echo "files: $(sql "SELECT string_agg(file_id || ':' || name || ':' || status || ':' || coalesce(replaces,'-') || ':' || coalesce(reason,''), ' | ' ORDER BY file_id) FROM mx_settlement_file")"
  echo "rows: $(sql "SELECT string_agg(mx_txn_id || '=' || state, ' ') FROM mx_transaction WHERE mx_txn_id IN ('${P:-}','${Q:-}','${R:-}')")"
  echo "breaks: $(sql "SELECT string_agg(break_id || ':' || break_type || ':' || status, ' | ' ORDER BY break_id) FROM mx_recon_break WHERE break_type IN ('CORRECTION','WITHDRAWN_IN_CORRECTION')")"
  echo "approvals: $(sql "SELECT count(*) FROM mx_approval_use")"
  echo "last response: $(head -c 600 /tmp/cor.body 2>/dev/null)"
  echo "--- mxtl (warn/error, last 5 min)"
  (cd "$COMPOSE_DIR" && docker compose logs --no-color --since 5m mxtl) | grep -iE 'warn|error|exception' | tail -20 || true
}
state() { sql "SELECT state FROM mx_transaction WHERE mx_txn_id = '$1'"; }
call() {  # path json [header...] -> status (body in /tmp/cor.body); headers given explicitly (negative cases)
  local path="$1" json="$2"; shift 2
  curl -s -o /tmp/cor.body -w '%{http_code}' -X POST "$MXTL$path" -H 'Content-Type: application/json' "$@" -d "$json"
}
expect() {  # status description path json [header...]
  local want="$1" what="$2"; shift 2
  local got; got=$(call "$@"); [[ "$got" == "$want" ]] || fail "$what: HTTP $got (expect $want)"; echo "  $what: $got"
}
post() {  # status description path json: approval endpoints carry tokens minted for the body's approver(s)
  approval_args "$3" "$4"; expect "$1" "$2" "$3" "$4" "${APPROVAL_ARGS[@]}"
}
wait_file() {  # name status timeout
  local t=0; until [[ "$(sql "SELECT status FROM mx_settlement_file WHERE name = '$1' ORDER BY file_id DESC LIMIT 1")" == "$2" ]]; do
    t=$((t+5)); (( t > $3 )) && fail "$1 not $2 within $3 s"; sleep 5; done; echo "  $1 $2 after ${t}s"
}
wait_state() {
  local t=0; until [[ "$(state "$1")" == "$2" ]]; do
    t=$((t+5)); (( t > $3 )) && fail "$1 not $2 within $3 s (is $(state "$1"))"; sleep 5; done; echo "  $1 $2 after ${t}s"
}
uses() { sql "SELECT count(*) FROM mx_approval_use WHERE kind = 'approver' AND action = '$1' AND target = '$2'"; }

log "A1 approver identity on revalidate (truncated file 2 stays quarantined)"
QF=$(sql "SELECT file_id FROM mx_settlement_file WHERE status = 'QUARANTINED' AND reason LIKE 'trailer%' ORDER BY file_id LIMIT 1")
[[ -n "$QF" ]] || QF=$(sql "SELECT file_id FROM mx_settlement_file WHERE status = 'QUARANTINED' ORDER BY file_id LIMIT 1")
[[ -n "$QF" ]] || fail "no quarantined file from the saga-recon cases"
BODY='{"operator":"ops.a"}'
H="X-MX-Approval"
OPH() { printf 'X-MX-Operator: %s' "$(operator_jwt ops.a file.revalidate "$QF")"; }   # M9: the operator's own token
expect 401 "no approver token" "/v1/settlement-files/$QF/revalidate" "$BODY" -H "$(OPH)"
expect 401 "token from a foreign key" "/v1/settlement-files/$QF/revalidate" "$BODY" -H "$(OPH)" \
  -H "$H: $(approval_jwt ops.b ops-approver file.revalidate "$QF" 300 "$APPROVAL_DIR/foreign.key.pem")"
expect 401 "expired token" "/v1/settlement-files/$QF/revalidate" "$BODY" -H "$(OPH)" \
  -H "$H: $(approval_jwt ops.b ops-approver file.revalidate "$QF" 300 "$APPROVAL_DIR/issuer.key.pem" -900)"
expect 401 "token for another file" "/v1/settlement-files/$QF/revalidate" "$BODY" -H "$(OPH)" \
  -H "$H: $(approval_jwt ops.b ops-approver file.revalidate 999999)"
expect 401 "token for another action" "/v1/settlement-files/$QF/revalidate" "$BODY" -H "$(OPH)" \
  -H "$H: $(approval_jwt ops.b ops-approver break.approve "$QF")"
expect 403 "approver without the ops role" "/v1/settlement-files/$QF/revalidate" "$BODY" -H "$(OPH)" \
  -H "$H: $(approval_jwt ops.b finance-approver file.revalidate "$QF")"
[[ "$(uses file.revalidate "$QF")" == 0 ]] || fail "a refused approver token was recorded as used"
expect 422 "approver is the operator" "/v1/settlement-files/$QF/revalidate" "$BODY" -H "$(OPH)" \
  -H "$H: $(approval_jwt ops.a ops-approver file.revalidate "$QF")"
TOK=$(approval_jwt ops.b ops-approver file.revalidate "$QF")
expect 422 "four-eyes revalidation of a truncated file" "/v1/settlement-files/$QF/revalidate" "$BODY" -H "$(OPH)" -H "$H: $TOK"
[[ "$(jq -r .type /tmp/cor.body)" == *still-quarantined* ]] || fail "expected still-quarantined"
expect 401 "the same token again (replay)" "/v1/settlement-files/$QF/revalidate" "$BODY" -H "$(OPH)" -H "$H: $TOK"
[[ "$(sql "SELECT status FROM mx_settlement_file WHERE file_id = $QF")" == QUARANTINED ]] || fail "file $QF left quarantine"
[[ "$(sql "SELECT count(*) FROM mx_file_revalidation WHERE file_id = $QF AND outcome = 'STILL_QUARANTINED' AND approver = 'ops.b'")" == 1 ]] \
  || fail "revalidation attempt not recorded"
echo "  file $QF stays QUARANTINED; one attempt recorded (operator ops.a, approver ops.b from the token)"

log "Pick three settled payments with no break and no reversal"
mapfile -t S < <(sql "SELECT t.mx_txn_id FROM mx_transaction t
                       WHERE t.state = 'SETTLED' AND t.purpose = 'TRANSFER' AND t.client_id <> 'mx-saga'
                         AND NOT EXISTS (SELECT 1 FROM mx_recon_break b WHERE b.mx_txn_id = t.mx_txn_id)
                         AND NOT EXISTS (SELECT 1 FROM mx_settlement_record r WHERE r.e2e_id = t.e2e_id AND r.rec_type = 'REV')
                       ORDER BY t.created_at LIMIT 3")
(( ${#S[@]} == 3 )) || fail "need 3 clean SETTLED transfers, found ${#S[@]}"
P=${S[0]}; Q=${S[1]}; R=${S[2]}
EP=$(sql "SELECT e2e_id FROM mx_transaction WHERE mx_txn_id = '$P'")
EQ=$(sql "SELECT e2e_id FROM mx_transaction WHERE mx_txn_id = '$Q'")
ER=$(sql "SELECT e2e_id FROM mx_transaction WHERE mx_txn_id = '$R'")
echo "  P=$P Q=$Q R=$R"
SEQ=$(( $(sql "SELECT max(file_seq) FROM mx_settlement_file WHERE status = 'DONE' AND replaces IS NULL") + 1 ))
BD=$(date -u +%F)
ORIG_ID=$(printf 'NGB-STL-%s-%04d' "$BD" "$SEQ")

log "C1 NGB's correction of $ORIG_ID arrives first -> quarantined (unknown original)"
REQ=$(jq -nc --argjson s "$SEQ" --arg bd "$BD" --arg o "$ORIG_ID" --arg p "$EP" --arg q "$EQ" \
  '{file_seq:$s, business_date:$bd, replaces:$o, only:[$p,$q], amount_delta:{($q):"1.000"}}')
CF=$(curl -sf -X POST "$NGB/__admin/settlement-file" -H 'Content-Type: application/json' -d "$REQ" | jq -r .name)
wait_file "$CF" QUARANTINED 120
CID=$(sql "SELECT file_id FROM mx_settlement_file WHERE name = '$CF'")
echo "  reason: $(sql "SELECT reason FROM mx_settlement_file WHERE file_id = $CID")"

log "C2 file $SEQ (P, Q, R), then four-eyes revalidation of the correction (T40-24, T40-05)"
REQ=$(jq -nc --argjson s "$SEQ" --arg bd "$BD" --arg p "$EP" --arg q "$EQ" --arg r "$ER" '{file_seq:$s, business_date:$bd, only:[$p,$q,$r]}')
OF=$(curl -sf -X POST "$NGB/__admin/settlement-file" -H 'Content-Type: application/json' -d "$REQ" | jq -r .name)
wait_file "$OF" DONE 180
post 422 "operator approves own revalidation" "/v1/settlement-files/$CID/revalidate" '{"operator":"ops.a","approver":"ops.a"}'
post 201 "revalidate the correction (ops.a + token ops.b)" "/v1/settlement-files/$CID/revalidate" '{"operator":"ops.a","approver":"ops.b"}'
post 409 "revalidate again (no longer quarantined)" "/v1/settlement-files/$CID/revalidate" '{"operator":"ops.a","approver":"ops.c"}'
[[ "$(sql "SELECT count(*) FROM mx_settlement_file WHERE name = '$CF'")" == 1 ]] || fail "correction staged twice"
wait_file "$CF" DONE 120
OUT_P=$(sql "SELECT outcome FROM mx_settlement_record WHERE file_id = $CID AND e2e_id = '$EP'")
OUT_Q=$(sql "SELECT outcome FROM mx_settlement_record WHERE file_id = $CID AND e2e_id = '$EQ'")
[[ "$OUT_P" == REPEAT && "$OUT_Q" == BREAK_CORRECTION ]] || fail "outcomes P=$OUT_P Q=$OUT_Q"
[[ "$(state "$P")" == SETTLED ]] || fail "identical record moved P to $(state "$P")"
wait_state "$Q" RECON_EXCEPTION 30
wait_state "$R" RECON_EXCEPTION 30
BQ=$(sql "SELECT break_id FROM mx_recon_break WHERE mx_txn_id = '$Q' AND break_type = 'CORRECTION' AND status = 'OPEN'")
BR=$(sql "SELECT break_id FROM mx_recon_break WHERE mx_txn_id = '$R' AND break_type = 'WITHDRAWN_IN_CORRECTION' AND status = 'OPEN'")
[[ -n "$BQ" && -n "$BR" ]] || fail "breaks: CORRECTION=$BQ WITHDRAWN=$BR"
[[ "$(sql "SELECT count(*) FROM mx_journal WHERE mx_txn_id = '$R' AND entry_type = 'SETTLEMENT_BREAK'
            AND evidence->>'break_type' = 'WITHDRAWN_IN_CORRECTION'")" == 1 ]] || fail "no SETTLEMENT_BREAK on R's row"
echo "  P REPEAT (SETTLED); Q CORRECTION break $BQ; R WITHDRAWN_IN_CORRECTION break $BR; no automatic undo"

log "C3 a second correction of $ORIG_ID -> quarantined"
REQ=$(jq -nc --argjson s "$SEQ" --arg bd "$BD" --arg o "$ORIG_ID" --arg p "$EP" '{file_seq:$s, business_date:$bd, replaces:$o, correction_suffix:"C2", only:[$p]}')
CF2=$(curl -sf -X POST "$NGB/__admin/settlement-file" -H 'Content-Type: application/json' -d "$REQ" | jq -r .name)
wait_file "$CF2" QUARANTINED 120

log "C4 close both breaks four-eyes through mx_resolve (approver tokens)"
post 200 "acknowledge Q" "/v1/recon/breaks/$BQ/acknowledge" '{"actor":"ops.a"}'
post 200 "propose SETTLED on NGB's letter" "/v1/recon/breaks/$BQ/propose" \
  '{"operator":"ops.a","target":"SETTLED","ngb_letter":"NGB letter: correction amount keyed in error (lab)"}'
expect 401 "approve without a token" "/v1/recon/breaks/$BQ/approve" '{"approver":"ops.b"}'
post 422 "approve by the operator (token ops.a)" "/v1/recon/breaks/$BQ/approve" '{"approver":"ops.a"}'
post 200 "approve (token ops.b)" "/v1/recon/breaks/$BQ/approve" '{"approver":"ops.b"}'
wait_state "$Q" SETTLED 10
post 200 "acknowledge R" "/v1/recon/breaks/$BR/acknowledge" '{"actor":"ops.a"}'
post 200 "propose COMPLETED on NGB's letter" "/v1/recon/breaks/$BR/propose" \
  '{"operator":"ops.a","target":"COMPLETED","ngb_letter":"NGB letter: posting withdrawn, re-booked next business day (lab)"}'
post 200 "approve (token ops.b)" "/v1/recon/breaks/$BR/approve" '{"approver":"ops.b"}'
wait_state "$R" COMPLETED 10
[[ "$(sql "SELECT approver FROM mx_recon_break WHERE break_id = $BQ")" == ops.b ]] || fail "approver not the token subject"
echo "  CORRECTION and WITHDRAWN_IN_CORRECTION closed; approvers recorded from verified tokens"
echo
echo "correction cases PASS"
