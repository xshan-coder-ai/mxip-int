#!/usr/bin/env bash
# M7 break workflow on the live compose stack (after reversal-cases.sh). CH-40 §6, TBL-CH40-06, FIG-CH40-02, T40-20.
# Closes every break type the M5/M6 cases opened, each four-eyes through mx_resolve:
#   X1 FIELD_MISMATCH      NGB letter -> MANUAL_RESOLUTION SETTLED; closure by its own operator refused (T40-20)
#   X2 MISSING_IN_FILE     bank query + answer; SETTLED refused without a posting; COMPLETED on NGB's letter;
#                          the operator cannot reject their own proposal
#   X3 UNMATCHED_BANK_RECORD  NO_STATE_CHANGE on NGB's statement (no payment to touch)
#   X4 UNEXPECTED_REVERSAL REVERSAL_PENDING refused on a note; accepted on NGB's REV record; then REVERSAL_CONFIRMED
#                          citing the record -> REVERSED (partner REVERSING, then REVERSED)
#   X5 BREAK_EVIDENCE      a target on a SETTLED payment refused (not in RECON_EXCEPTION); NO_STATE_CHANGE
#   X6 REFUND_AND_REVERSAL write-off: one approver, or the operator as approver2, refused; two finance approvers ->
#                          CLOSED WRITTEN_OFF, payment REVERSED (its posting was reversed by NGB)
#   X7 DUPLICATE_REVERSAL  NO_STATE_CHANGE on NGB's letter (extra reversal undone at NGB)
#   X8 alert-ready metric: SFTP down -> MI's fault sequence reports -> mx_settlement_pull_faults_total in MXTL
set -euo pipefail
source "$(dirname "$0")/approval.sh"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_DIR="$ROOT/deploy/compose"
TOKEN="$(cat "$COMPOSE_DIR/.e2e/partner-token")"
GW="https://localhost:8243"
MXTL="http://localhost:8080"
log() { printf '\n== %s\n' "$*"; }
sql() { (cd "$COMPOSE_DIR" && docker compose exec -T postgres psql -U mxtl_owner -d mxtl -At -c "$1"); }
fail() { echo "CASE FAILED: $*" >&2; dump; exit 1; }
dump() {
  echo "breaks: $(sql "SELECT string_agg(break_id || ':' || break_type || ':' || status || ':' || coalesce(resolution,'-'), ' | ' ORDER BY break_id) FROM mx_recon_break")"
  echo "last response: $(cat /tmp/brk.body 2>/dev/null | head -c 600)"
  echo "--- mxtl (warn/error, last 5 min)"
  (cd "$COMPOSE_DIR" && docker compose logs --no-color --since 5m mxtl) | grep -iE 'warn|error|exception' | tail -20 || true
}
state() { sql "SELECT state FROM mx_transaction WHERE mx_txn_id = '$1'"; }
partner() { curl -sk "$GW/payments/v1/$1" -H "Authorization: Bearer $TOKEN" | jq -r .status; }
bid() { sql "SELECT break_id FROM mx_recon_break WHERE break_type = '$1' AND status <> 'CLOSED' ORDER BY break_id LIMIT 1"; }
btxn() { sql "SELECT mx_txn_id FROM mx_recon_break WHERE break_id = $1"; }
bstatus() { sql "SELECT status FROM mx_recon_break WHERE break_id = $1"; }
post() {  # path json -> status (body in /tmp/brk.body); approval endpoints carry the approver's signed token
  approval_args "$1" "$2"
  curl -s -o /tmp/brk.body -w '%{http_code}' -X POST "$MXTL$1" -H 'Content-Type: application/json' "${APPROVAL_ARGS[@]}" -d "$2"
}
expect() {  # expected-status description path json
  local got; got=$(post "$3" "$4"); [[ "$got" == "$1" ]] || fail "$2: HTTP $got (expect $1)"; echo "  $2: $got"
}
rev_record() {  # mx_txn_id -> "file_id rec_no" of its REV record
  sql "SELECT r.file_id || ' ' || r.rec_no FROM mx_settlement_record r JOIN mx_transaction t ON t.e2e_id = r.e2e_id
        WHERE t.mx_txn_id = '$1' AND r.rec_type = 'REV' ORDER BY r.file_id LIMIT 1"
}
ack() { expect 200 "acknowledge $1" "/v1/recon/breaks/$1/acknowledge" '{"actor":"ops.a"}'; }

log "Open breaks from the M5/M6 cases"
echo "  $(sql "SELECT string_agg(break_type || '=' || status, ' ' ORDER BY break_id) FROM mx_recon_break WHERE status <> 'CLOSED'")"

log "X1 FIELD_MISMATCH: NGB letter -> SETTLED; own closure refused (T40-20)"
B=$(bid FIELD_MISMATCH); [[ -n "$B" ]] || fail "no FIELD_MISMATCH break"; T=$(btxn "$B")
ack "$B"
expect 200 "propose SETTLED on NGB's letter" "/v1/recon/breaks/$B/propose" \
  '{"operator":"ops.a","target":"SETTLED","ngb_letter":"NGB letter: posted amount corrected (lab)"}'
expect 422 "approve by the operator" "/v1/recon/breaks/$B/approve" '{"approver":"ops.a"}'
[[ "$(state "$T")" == RECON_EXCEPTION ]] || fail "refused closure changed the payment"
expect 200 "approve by a second person" "/v1/recon/breaks/$B/approve" '{"approver":"ops.b"}'
[[ "$(state "$T")" == SETTLED && "$(partner "$T")" == COMPLETED ]] || fail "$T is $(state "$T") / $(partner "$T")"
echo "  $T SETTLED, partner COMPLETED"

log "X2 MISSING_IN_FILE: bank query; SETTLED refused without a posting; COMPLETED on NGB's letter"
B=$(bid MISSING_IN_FILE); [[ -n "$B" ]] || fail "no MISSING_IN_FILE break"; T=$(btxn "$B")
ack "$B"
expect 200 "bank query" "/v1/recon/breaks/$B/bank-query" '{"actor":"ops.a","note":"NGB case 4711"}'
expect 409 "propose while BANK_QUERY" "/v1/recon/breaks/$B/propose" '{"operator":"ops.a","target":"COMPLETED","ngb_letter":"x"}'
expect 200 "bank answer" "/v1/recon/breaks/$B/bank-answer" '{"actor":"ops.a","note":"NGB letter: posted, booked on the next day (lab)"}'
expect 422 "propose SETTLED without a posting record" "/v1/recon/breaks/$B/propose" \
  '{"operator":"ops.a","target":"SETTLED","ngb_letter":"NGB letter (lab)"}'
expect 200 "propose COMPLETED on NGB's letter" "/v1/recon/breaks/$B/propose" \
  '{"operator":"ops.a","target":"COMPLETED","ngb_letter":"NGB letter: posted, booked on the next day (lab)"}'
expect 422 "operator rejects own proposal" "/v1/recon/breaks/$B/reject" '{"approver":"ops.a","reason":"x"}'
expect 200 "approve" "/v1/recon/breaks/$B/approve" '{"approver":"ops.b"}'
[[ "$(state "$T")" == COMPLETED ]] || fail "$T is $(state "$T")"
echo "  $T COMPLETED"

log "X3 UNMATCHED_BANK_RECORD: NO_STATE_CHANGE on NGB's statement"
B=$(bid UNMATCHED_BANK_RECORD); [[ -n "$B" ]] || fail "no UNMATCHED_BANK_RECORD break"
ack "$B"
expect 422 "a target with no payment" "/v1/recon/breaks/$B/propose" '{"operator":"ops.a","target":"SETTLED","note":"x"}'
expect 200 "propose NO_STATE_CHANGE" "/v1/recon/breaks/$B/propose" '{"operator":"ops.a","note":"NGB statement: not an MX payment (lab)"}'
expect 200 "approve" "/v1/recon/breaks/$B/approve" '{"approver":"ops.b"}'

log "X4 UNEXPECTED_REVERSAL: REVERSAL_PENDING on NGB's REV record, then REVERSAL_CONFIRMED -> REVERSED"
B=$(bid UNEXPECTED_REVERSAL); [[ -n "$B" ]] || fail "no UNEXPECTED_REVERSAL break"; T=$(btxn "$B")
read -r RF RN <<<"$(rev_record "$T")"
ack "$B"
expect 422 "propose REVERSAL_PENDING on a note" "/v1/recon/breaks/$B/propose" \
  '{"operator":"ops.a","target":"REVERSAL_PENDING","note":"looks reversed"}'
expect 200 "propose REVERSAL_PENDING citing the REV record" "/v1/recon/breaks/$B/propose" \
  "{\"operator\":\"ops.a\",\"target\":\"REVERSAL_PENDING\",\"record_file_id\":$RF,\"record_no\":$RN}"
expect 200 "approve" "/v1/recon/breaks/$B/approve" '{"approver":"ops.b"}'
[[ "$(state "$T")" == REVERSAL_PENDING && "$(partner "$T")" == REVERSING ]] || fail "$T is $(state "$T") / $(partner "$T")"
expect 422 "confirm by one person" "/v1/transactions/$T/reversal-confirmation" \
  "{\"operator\":\"ops.c\",\"approver\":\"ops.c\",\"record_file_id\":$RF,\"record_no\":$RN}"
expect 200 "confirm citing the REV record" "/v1/transactions/$T/reversal-confirmation" \
  "{\"operator\":\"ops.c\",\"approver\":\"ops.d\",\"record_file_id\":$RF,\"record_no\":$RN}"
[[ "$(state "$T")" == REVERSED && "$(partner "$T")" == REVERSED ]] || fail "$T is $(state "$T") / $(partner "$T")"
echo "  $T REVERSAL_PENDING (partner REVERSING) then REVERSED"

log "X5 BREAK_EVIDENCE: no state change on a SETTLED payment"
B=$(bid EVIDENCE); [[ -n "$B" ]] || fail "no EVIDENCE break"
ack "$B"
expect 409 "a target on a payment not in RECON_EXCEPTION" "/v1/recon/breaks/$B/propose" \
  '{"operator":"ops.a","target":"SETTLED","note":"x"}'
expect 200 "propose NO_STATE_CHANGE" "/v1/recon/breaks/$B/propose" '{"operator":"ops.a","note":"REV of another ngb_ref; NGB confirms ours stands (lab)"}'
expect 200 "approve" "/v1/recon/breaks/$B/approve" '{"approver":"ops.b"}'

log "X6 REFUND_AND_REVERSAL: write-off by two finance approvers; payment REVERSED"
B=$(bid REFUND_AND_REVERSAL); [[ -n "$B" ]] || fail "no REFUND_AND_REVERSAL break"; T=$(btxn "$B")
read -r RF RN <<<"$(rev_record "$T")"
ack "$B"
expect 200 "propose write-off, REVERSED on the REV record" "/v1/recon/breaks/$B/write-off" \
  "{\"operator\":\"ops.a\",\"target\":\"REVERSED\",\"record_file_id\":$RF,\"record_no\":$RN,\"note\":\"refund not recoverable (lab)\"}"
expect 401 "one finance approver (no second token)" "/v1/recon/breaks/$B/write-off/approve" '{"approver":"fin.a"}'
expect 422 "operator as second approver" "/v1/recon/breaks/$B/write-off/approve" '{"approver":"fin.a","approver2":"ops.a"}'
expect 200 "two finance approvers" "/v1/recon/breaks/$B/write-off/approve" '{"approver":"fin.a","approver2":"fin.b"}'
[[ "$(sql "SELECT resolution FROM mx_recon_break WHERE break_id = $B")" == WRITTEN_OFF ]] || fail "not WRITTEN_OFF"
[[ "$(state "$T")" == REVERSED && "$(partner "$T")" == REVERSED ]] || fail "$T is $(state "$T") / $(partner "$T")"
echo "  break WRITTEN_OFF; $T REVERSED"

log "X7 DUPLICATE_REVERSAL: closed on NGB's letter, no state change"
B=$(bid DUPLICATE_REVERSAL); [[ -n "$B" ]] || fail "no DUPLICATE_REVERSAL break"
ack "$B"
expect 200 "propose NO_STATE_CHANGE" "/v1/recon/breaks/$B/propose" '{"operator":"ops.a","ngb_letter":"NGB letter: extra reversal undone (lab)"}'
expect 200 "approve" "/v1/recon/breaks/$B/approve" '{"approver":"ops.b"}'

OPEN=$(sql "SELECT count(*) FROM mx_recon_break WHERE status <> 'CLOSED'")
[[ "$OPEN" == 0 ]] || fail "$OPEN breaks still open"
[[ "$(sql "SELECT count(*) FROM mx_transaction WHERE state = 'RECON_EXCEPTION'")" == 0 ]] || fail "payments left in RECON_EXCEPTION"
echo "  every break CLOSED; no payment left in RECON_EXCEPTION"

log "X8 settlement pull faults are an alert-ready metric (SFTP down -> MI reports -> MXTL counter)"
(cd "$COMPOSE_DIR" && docker compose stop -t 2 sftp >/dev/null)
t=0; N=0
until (( N > 0 )); do
  N=$(curl -s "$MXTL/actuator/prometheus" | awk '/^mx_settlement_pull_faults_total\{/ {s+=$2} END {print int(s)}')
  t=$((t+5)); (( t > 120 )) && { (cd "$COMPOSE_DIR" && docker compose start sftp >/dev/null); fail "no pull fault counted in 120 s"; }
  (( N > 0 )) || sleep 5
done
curl -s "$MXTL/actuator/prometheus" | grep -E '^mx_settlement_pull_(faults_total|consecutive_faults)' | head -5
(cd "$COMPOSE_DIR" && docker compose start sftp >/dev/null)
echo "  $N fault(s) counted after ${t}s; SFTP restarted"
log "break cases: PASS"
