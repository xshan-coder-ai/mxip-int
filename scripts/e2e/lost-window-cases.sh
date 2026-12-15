#!/usr/bin/env bash
# M9 lost settlement windows, sequence reuse and operator identity on the live compose stack (after
# correction-cases.sh). CH-40 §4.2 (one file per business day, by 06:00 +03:00 on the next business day; NGB calendar
# Sunday-Thursday, placeholders Q-058), T40-24; CH-47 TM47-03/TM47-04 (operator and approver both authenticated).
#   L1 NGB delivers a file for business day B0 (>= 10 days ago): every later business day without a reconciled file
#      and past its deadline opens a P1 LOST_WINDOW break; Friday, Saturday and the lab NGB holiday (M10) never do
#   L2 the D1 break ages past its due time -> ESCALATED; NGB delivers D1's file -> DONE -> CLOSED AUTO_MATCHED citing it
#   L3 a second regular file claiming L2's sequence number (other business date) -> QUARANTINED, nothing staged twice
#   A2 operator identity: acknowledge without an operator token, with an approver-use token, for another break, or
#      without the operator role -> refused; a valid token -> the event names the token's subject, not the body's;
#      revalidation where operator and approver tokens name one person -> 422 whatever the body says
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
  echo "files: $(sql "SELECT string_agg(file_id || ':' || coalesce(business_date::text,'-') || ':' || coalesce(file_seq::text,'-') || ':' || status || ':' || coalesce(reason,''), ' | ' ORDER BY file_id) FROM mx_settlement_file")"
  echo "lost windows: $(sql "SELECT string_agg(break_key || '=' || status, ' | ' ORDER BY break_id) FROM mx_recon_break WHERE break_type = 'LOST_WINDOW'")"
  echo "last response: $(head -c 600 /tmp/lw.body 2>/dev/null)"
  echo "--- mxtl (warn/error, last 5 min)"
  (cd "$COMPOSE_DIR" && docker compose logs --no-color --since 5m mxtl) | grep -iE 'warn|error|exception|lost window' | tail -20 || true
}
call() {  # path json [header...] -> status (body in /tmp/lw.body)
  local path="$1" json="$2"; shift 2
  curl -s -o /tmp/lw.body -w '%{http_code}' -X POST "$MXTL$path" -H 'Content-Type: application/json' "$@" -d "$json"
}
expect() {  # status description path json [header...]
  local want="$1" what="$2"; shift 2
  local got; got=$(call "$@"); [[ "$got" == "$want" ]] || fail "$what: HTTP $got (expect $want)"; echo "  $what: $got"
}
wait_file() {  # name status timeout
  local t=0; until [[ "$(sql "SELECT status FROM mx_settlement_file WHERE name = '$1' ORDER BY file_id DESC LIMIT 1")" == "$2" ]]; do
    t=$((t+5)); (( t > $3 )) && fail "$1 not $2 within $3 s"; sleep 5; done; echo "  $1 $2 after ${t}s"
}
bstatus() { sql "SELECT status FROM mx_recon_break WHERE break_key = '$1'"; }
wait_break() {  # key status timeout
  local t=0; until [[ "$(bstatus "$1")" == "$2" ]]; do
    t=$((t+5)); (( t > $3 )) && fail "$1 not $2 within $3 s (is $(bstatus "$1"))"; sleep 5; done; echo "  $1 $2 after ${t}s"
}
ngb() { TZ=Etc/GMT-3 date -d "$1" +%F; }                # NGB's calendar date (+03:00)
HOLIDAYS="$(cat "$COMPOSE_DIR/.e2e/ngb-holidays" 2>/dev/null || true)"          # M10 lab NGB holiday (run.sh)
business() { local u; u=$(date -d "$1" +%u); [[ "$u" != 5 && "$u" != 6 && " $HOLIDAYS " != *" $1 "* ]]; }   # Sun-Thu, not a holiday
next_seq() { echo $(( $(sql "SELECT coalesce(max(file_seq), 0) FROM mx_settlement_file WHERE replaces IS NULL AND status <> 'QUARANTINED' AND EXTRACT(YEAR FROM business_date) = EXTRACT(YEAR FROM DATE '$1')") + 1 )); }
deliver() {  # business_date seq -> file name (an empty file: posts:false)
  curl -sf -X POST "$NGB/__admin/settlement-file" -H 'Content-Type: application/json' \
    -d "$(jq -nc --arg bd "$1" --argjson s "$2" '{business_date:$bd, file_seq:$s, posts:false}')" | jq -r .name
}

TODAY=$(ngb now)
B0=$(ngb "$TODAY -10 days"); while ! business "$B0"; do B0=$(ngb "$B0 -1 day"); done
D1=$(ngb "$B0 +1 day"); while ! business "$D1"; do D1=$(ngb "$D1 +1 day"); done
D2=$(ngb "$D1 +1 day"); while ! business "$D2"; do D2=$(ngb "$D2 +1 day"); done
echo "  NGB today $TODAY; B0=$B0 D1=$D1 D2=$D2 (each past its deadline)"
[[ "$(sql "SELECT count(*) FROM mx_settlement_file WHERE business_date = '$B0'")" == 0 ]] || fail "B0 already delivered"

log "L1 file for $B0 -> later business days past their deadline open LOST_WINDOW breaks"
S0=$(next_seq "$B0")
F0=$(deliver "$B0" "$S0"); wait_file "$F0" DONE 90
wait_break "LOST_WINDOW:DAY:$D1" OPEN 60
[[ "$(bstatus "LOST_WINDOW:DAY:$D2")" == OPEN ]] || fail "no break for $D2"
for d in $(seq 1 9); do
  day=$(ngb "$B0 +$d days"); business "$day" && continue
  [[ -z "$(bstatus "LOST_WINDOW:DAY:$day")" ]] || fail "lost-window break on non-business day $day"
done
for h in $HOLIDAYS; do
  [[ -z "$(bstatus "LOST_WINDOW:DAY:$h")" ]] || fail "lost-window break on NGB holiday $h"
  echo "  NGB holiday $h ($(date -d "$h" +%a)): no LOST_WINDOW break"
done
[[ "$(sql "SELECT owner FROM mx_recon_break WHERE break_key = 'LOST_WINDOW:DAY:$D1'")" == reconciliation-p1 ]] || fail "not P1"
echo "  open: $(sql "SELECT count(*) FROM mx_recon_break WHERE break_type = 'LOST_WINDOW' AND status <> 'CLOSED'") lost windows (P1); none on Friday/Saturday"

log "L2 the $D1 break escalates; NGB's late file closes it (AUTO_MATCHED)"
sql "UPDATE mx_recon_break SET due_at = now() - interval '1 minute' WHERE break_key = 'LOST_WINDOW:DAY:$D1'" >/dev/null
wait_break "LOST_WINDOW:DAY:$D1" ESCALATED 60
S1=$(next_seq "$D1")
F1=$(deliver "$D1" "$S1"); wait_file "$F1" DONE 90
wait_break "LOST_WINDOW:DAY:$D1" CLOSED 60
[[ "$(sql "SELECT resolution || ':' || (evidence->'matched_file'->>'file_id') FROM mx_recon_break WHERE break_key = 'LOST_WINDOW:DAY:$D1'")" \
   == "AUTO_MATCHED:$(sql "SELECT file_id FROM mx_settlement_file WHERE name = '$F1'")" ]] || fail "closure does not cite $F1"
[[ "$(sql "SELECT string_agg(coalesce(e.from_status,'-') || '>' || e.to_status, ' ' ORDER BY e.id) FROM mx_break_event e
            JOIN mx_recon_break b ON b.break_id = e.break_id WHERE b.break_key = 'LOST_WINDOW:DAY:$D1'")" == "->OPEN OPEN>ESCALATED ESCALATED>CLOSED" ]] \
  || fail "event chain"
echo "  OPEN > ESCALATED > CLOSED, citing $F1"

log "L3 another file claiming sequence $S1 of $(cut -c1-4 <<<"$D1") -> QUARANTINED (T40-24: staged once)"
F2=$(deliver "$D2" "$S1"); wait_file "$F2" QUARANTINED 90
R=$(sql "SELECT reason FROM mx_settlement_file WHERE name = '$F2'"); [[ "$R" == *"already used"* ]] || fail "reason: $R"
[[ "$(bstatus "LOST_WINDOW:DAY:$D2")" == OPEN ]] || fail "$D2 break closed by a quarantined file"
echo "  reason: $R; $D2 stays a lost window"

log "A2 operator identity (break LOST_WINDOW:DAY:$D2, file $F2)"
B2=$(sql "SELECT break_id FROM mx_recon_break WHERE break_key = 'LOST_WINDOW:DAY:$D2'")
OB='{"actor":"ops.z"}'
expect 401 "acknowledge without an operator token" "/v1/recon/breaks/$B2/acknowledge" "$OB"
expect 401 "an approver-use token as operator" "/v1/recon/breaks/$B2/acknowledge" "$OB" \
  -H "X-MX-Operator: $(approval_jwt ops.k ops-operator break.acknowledge "$B2")"
expect 401 "operator token for another break" "/v1/recon/breaks/$B2/acknowledge" "$OB" \
  -H "X-MX-Operator: $(operator_jwt ops.k break.acknowledge 999999)"
expect 403 "operator token without the operator role" "/v1/recon/breaks/$B2/acknowledge" "$OB" \
  -H "X-MX-Operator: $(approval_jwt ops.k ops-approver break.acknowledge "$B2" 300 "$APPROVAL_DIR/issuer.key.pem" 0 "" operator)"
[[ "$(bstatus "LOST_WINDOW:DAY:$D2")" == OPEN ]] || fail "refused acknowledge moved the break"
expect 200 "acknowledge (token ops.k, body says ops.z)" "/v1/recon/breaks/$B2/acknowledge" "$OB" \
  -H "X-MX-Operator: $(operator_jwt ops.k break.acknowledge "$B2")"
[[ "$(sql "SELECT actor FROM mx_break_event WHERE break_id = $B2 ORDER BY id DESC LIMIT 1")" == ops.k ]] || fail "actor not the token subject"
QF2=$(sql "SELECT file_id FROM mx_settlement_file WHERE name = '$F2'")
expect 422 "operator and approver tokens name one person (body says ops.a / ops.c)" "/v1/settlement-files/$QF2/revalidate" \
  '{"operator":"ops.a","approver":"ops.c"}' \
  -H "X-MX-Operator: $(operator_jwt ops.b file.revalidate "$QF2")" -H "X-MX-Approval: $(approval_jwt ops.b ops-approver file.revalidate "$QF2")"
[[ "$(jq -r .type /tmp/lw.body)" == *four-eyes* ]] || fail "expected four-eyes"
expect 422 "revalidate (operator ops.a token, approver ops.b token): still quarantined" "/v1/settlement-files/$QF2/revalidate" \
  '{"operator":"ops.z"}' \
  -H "X-MX-Operator: $(operator_jwt ops.a file.revalidate "$QF2")" -H "X-MX-Approval: $(approval_jwt ops.b ops-approver file.revalidate "$QF2")"
[[ "$(sql "SELECT operator || '/' || approver FROM mx_file_revalidation WHERE file_id = $QF2")" == ops.a/ops.b ]] \
  || fail "revalidation names not from the tokens"
echo "  operator and approver recorded from verified tokens only"
echo
echo "lost-window cases PASS"
