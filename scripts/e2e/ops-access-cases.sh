#!/usr/bin/env bash
# M25 operator view (P-015) on the live compose stack, after dr-cases.sh (breaks and DR holds exist).
#   P1 read token on ops GETs (8080): none 401; read token 200 and reusable; expired, over 15 min, foreign key,
#      operator-use token 401; read use without the ops-viewer role 403
#   P2 MI's paths unchanged: a payment's status and the live quote need no token (never 401)
#   P3 operations listener (8081): ops GETs (with a read token) and four-eyes actions only; MI's paths (accept,
#      status, outcome, saga steps, webhooks) and actuator 404
#   P4 ledger gauges from MXTL (no SQL exporter): every gauge exposed; open breaks and DR holds match the ledger
#   P5 dashboards: Grafana provisioned with the four operator dashboards and Prometheus as its only datasource;
#      every panel query valid in Prometheus; the gauges they read are scraped
set -euo pipefail
source "$(dirname "$0")/approval.sh"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_DIR="$ROOT/deploy/compose"
MXTL="http://localhost:8080"
OPS="http://localhost:8081"
PROM="http://localhost:9090"
GRAFANA="http://localhost:3000"
log() { printf '\n== %s\n' "$*"; }
sql() { (cd "$COMPOSE_DIR" && docker compose exec -T postgres psql -U mxtl_owner -d mxtl -At -c "$1"); }
fail() { echo "CASE FAILED: $*" >&2; echo "last response: $(head -c 600 /tmp/ops.body 2>/dev/null)" >&2; exit 1; }
code() {  # method url [header...] -> status (body in /tmp/ops.body)
  local m="$1" u="$2"; shift 2
  curl -s -o /tmp/ops.body -w '%{http_code}' -X "$m" "$u" "$@" $([[ "$m" == POST ]] && echo "-H Content-Type:application/json -d {}")
}
expect() {  # status description method url [header...]
  local want="$1" what="$2"; shift 2
  local got; got=$(code "$@"); [[ "$got" == "$want" ]] || fail "$what: HTTP $got (expect $want)"; echo "  $what: $got"
}
H=X-MX-Operator

log "P1 read token on ops GETs (8080)"
expect 401 "GET breaks without a token" GET "$MXTL/v1/recon/breaks"
READ=$(read_jwt ops.v)
expect 200 "GET breaks with a read token" GET "$MXTL/v1/recon/breaks" -H "$H: $READ"
expect 200 "the same read token again (reusable)" GET "$MXTL/v1/recon/breaks" -H "$H: $READ"
expect 200 "GET DR site" GET "$MXTL/v1/dr/site" -H "$H: $READ"
expect 200 "GET CPR windows" GET "$MXTL/v1/cpr/windows" -H "$H: $READ"
expect 200 "GET DR register" GET "$MXTL/v1/dr/lost-window" -H "$H: $READ"
expect 401 "expired read token" GET "$MXTL/v1/recon/breaks" \
  -H "$H: $(approval_jwt ops.v ops-viewer "" "" 300 "$APPROVAL_DIR/issuer.key.pem" -900 "" read)"
expect 401 "read token living over 15 min" GET "$MXTL/v1/recon/breaks" \
  -H "$H: $(approval_jwt ops.v ops-viewer "" "" 3600 "$APPROVAL_DIR/issuer.key.pem" 0 "" read)"
expect 401 "read token from a foreign key" GET "$MXTL/v1/recon/breaks" \
  -H "$H: $(approval_jwt ops.v ops-viewer "" "" 300 "$APPROVAL_DIR/foreign.key.pem" 0 "" read)"
expect 401 "an operator-use token" GET "$MXTL/v1/recon/breaks" -H "$H: $(read_jwt ops.v 300 ops-viewer operator)"
expect 403 "read use without the ops-viewer role" GET "$MXTL/v1/recon/breaks" -H "$H: $(read_jwt ops.v 300 ops-operator)"
[[ "$(jq -r .type /tmp/ops.body)" == *approval-role* ]] || fail "403 body: $(head -c 200 /tmp/ops.body)"

log "P2 MI's paths need no token"
ID=$(sql "SELECT mx_txn_id FROM mx_transaction WHERE state IN ('COMPLETED','SETTLED') ORDER BY created_at LIMIT 1")
[[ -n "$ID" ]] || fail "no payment to read"
expect 200 "GET a payment's status (MI path)" GET "$MXTL/v1/transactions/$ID" -H "X-MX-Client-Id: $(sql "SELECT client_id FROM mx_transaction WHERE mx_txn_id = '$ID'")"
got=$(code GET "$MXTL/v1/quotes/live?permit_id=OPS-NONE" -H 'X-MX-Client-Id: probe-client')
[[ "$got" != 401 && "$got" != 403 ]] || fail "live quote (MI path) asked for a token: $got"; echo "  GET live quote (MI path): $got"

log "P3 operations listener (8081)"
expect 200 "GET breaks with a read token" GET "$OPS/v1/recon/breaks" -H "$H: $READ"
expect 401 "GET breaks without a token" GET "$OPS/v1/recon/breaks"
BRK=$(sql "SELECT break_id FROM mx_recon_break WHERE status NOT IN ('CLOSED') ORDER BY break_id LIMIT 1")
[[ -n "$BRK" ]] || BRK=$(sql "SELECT break_id FROM mx_recon_break ORDER BY break_id LIMIT 1")
expect 401 "four-eyes action reaches MXTL (no operator token)" POST "$OPS/v1/recon/breaks/$BRK/acknowledge"
expect 404 "POST accept (MI path)" POST "$OPS/v1/accept"
expect 404 "GET a payment's status (MI path)" GET "$OPS/v1/transactions/$ID"
expect 404 "POST an outcome (MI path)" POST "$OPS/v1/transactions/$ID/outcome"
expect 404 "POST a claim (MI path)" POST "$OPS/v1/transactions/$ID/claim"
expect 404 "POST a saga step claim (MI path)" POST "$OPS/v1/saga-steps/1/claim"
expect 404 "POST a webhook render (MI path)" POST "$OPS/v1/webhooks/$ID/render"
expect 404 "POST settlement ingest (MI path)" POST "$OPS/v1/settlement-files"
expect 404 "actuator" GET "$OPS/actuator/prometheus"
got=$(code POST "$OPS//v1/accept"); [[ "$got" == 404 || "$got" == 400 ]] || fail "a dodge with a double slash: $got"
echo "  a dodge with a double slash: $got"

log "P4 ledger gauges from MXTL"
sleep 16                                    # one refresh (15 s) after the cases above
scrape=$(curl -s "$MXTL/actuator/prometheus")
for m in mx_unknown_oldest_age_seconds mx_received_oldest_age_seconds mx_outbox_unpublished_oldest_age_seconds \
         mx_webhook_undelivered_oldest_age_seconds mx_webhook_undeliverable mx_transactions_by_state mx_recon_breaks_open \
         mx_dr_site_mode mx_dr_held_entries; do
  grep -qE "^$m(\{| )" <<<"$scrape" || fail "gauge $m not exposed"
done
gsum() { awk -v m="$1" -v l="${2:-}" '($1 == m || index($1, m "{") == 1) && (l == "" || index($1, l) > 0) {s += $2} END {print int(s)}' <<<"$scrape"; }
OPEN=$(sql "SELECT count(*) FROM mx_recon_break WHERE status <> 'CLOSED'")
HELD=$(sql "SELECT count(*) FROM mx_dr_hold WHERE status = 'HELD'")
[[ "$(gsum mx_recon_breaks_open)" == "$OPEN" ]] || fail "mx_recon_breaks_open $(gsum mx_recon_breaks_open), ledger $OPEN"
[[ "$(gsum mx_dr_held_entries)" == "$HELD" ]] || fail "mx_dr_held_entries $(gsum mx_dr_held_entries), ledger $HELD"
[[ "$(gsum mx_dr_site_mode 'mode="NORMAL"')" == 1 ]] || fail "site mode gauge: $(grep '^mx_dr_site_mode' <<<"$scrape")"
echo "  every ledger gauge exposed; open breaks $OPEN, DR holds $HELD and site mode NORMAL match the ledger"

log "P5 dashboards (Grafana provisioned from the chart's files, Prometheus only)"
(cd "$COMPOSE_DIR" && docker compose -f docker-compose.yml -f .e2e/docker-compose.e2e.yml up -d prometheus grafana >/dev/null 2>&1)
t=0; until curl -sf "$GRAFANA/api/health" >/dev/null; do t=$((t+2)); (( t > 120 )) && fail "grafana not up"; sleep 2; done
t=0; until [[ "$(curl -s "$PROM/api/v1/query" --data-urlencode 'query=count(mx_dr_held_entries)' | jq -r '.data.result | length')" -ge 1 ]]; do
  t=$((t+3)); (( t > 120 )) && fail "Prometheus has not scraped MXTL's gauges"; sleep 3; done
UIDS=$(curl -s -u admin:admin "$GRAFANA/api/search?type=dash-db&tag=mxip" | jq -r '[.[].uid] | sort | join(",")')
[[ "$UIDS" == "mxip-attention,mxip-cpr-dr,mxip-dispatch,mxip-reconciliation" ]] || fail "dashboards provisioned: '$UIDS'"
TYPES=$(curl -s -u admin:admin "$GRAFANA/api/datasources" | jq -r '[.[].type] | unique | join(",")')
[[ "$TYPES" == prometheus ]] || fail "datasources: '$TYPES' (expected prometheus only)"
n=0
while IFS= read -r q; do
  r=$(curl -s "$PROM/api/v1/query" --data-urlencode "query=$q" | jq -r .status)
  [[ "$r" == success ]] || fail "dashboard query refused by Prometheus: $q"
  n=$((n+1))
done < <(jq -r '.panels[].targets[].expr' "$ROOT"/deploy/helm/mxip/dashboards/*.json)
for m in mx_unknown_oldest_age_seconds mx_dispatch_gate_waiting mx_dr_site_mode mx_cpr_held_steps; do
  [[ "$(curl -s "$PROM/api/v1/query" --data-urlencode "query=count($m)" | jq -r '.data.result | length')" -ge 1 ]] || fail "$m not in Prometheus"
done
echo "  4 dashboards (uids $UIDS), datasource prometheus only, $n panel queries valid, gauges scraped"
echo
echo "ops access cases PASS"
