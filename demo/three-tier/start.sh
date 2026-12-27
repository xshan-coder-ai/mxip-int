#!/usr/bin/env bash
# Starts the three-tier demo, one tier after another, and tells you when it is ready.
#   ./start.sh                 everything
#   ./start.sh bank            one part only: bank | middle | client | stage (useful in front of an audience)
# Needs: Docker with Compose v2 (about 6 GB of memory for it). The first run also builds the platform's images from this
# repository, which needs Java 21 and Maven (make build).
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$(cd ../.. && pwd)"
ENV_FILE="$PWD/.run/demo.env"
say() { printf '\n%s\n' "$*"; }
up()  { docker compose --env-file "$ENV_FILE" -f "$1/docker-compose.yml" up -d --wait --wait-timeout "${2:-120}" "${@:3}"; }

prepare() {
  mkdir -p .run/partner
  if [[ ! -s "$ENV_FILE" ]]; then     # the key that seals results; new for every installation, never committed
    (umask 077; echo "DEMO_WEBHOOK_KEY=$(openssl rand -hex 32)" > "$ENV_FILE")
  fi
  grep -q '^DEMO_CLIENT_OWNER_PW=' "$ENV_FILE" || echo "DEMO_CLIENT_OWNER_PW=Own-$(openssl rand -hex 12)-1" >> "$ENV_FILE"
  for n in mxdemo-front mxdemo-core mxdemo-bank; do docker network inspect "$n" >/dev/null 2>&1 || docker network create "$n" >/dev/null; done
}

start_bank()   { say "Tier 3: the bank"; up 3-bank-tier; }
start_middle() {
  say "Tier 2: WSO2 and services (3 to 6 minutes the first time)"
  if ! docker image inspect mxip/mi:dev mxip/mxtl-ledger:dev mxip/webhook-signer:dev >/dev/null 2>&1; then
    command -v mvn >/dev/null || { echo "Java 21 and Maven are needed once, to build the platform's images. Install them and run this again." >&2; exit 1; }
    make -C "$ROOT" build
  fi
  docker compose --env-file "$ENV_FILE" -f 2-middle-tier/docker-compose.yml build -q step-viewer
  docker compose --env-file "$ENV_FILE" -f 2-middle-tier/docker-compose.yml up -d || {
    echo "The middle tier did not start. The front gate's setup said:" >&2; docker logs --tail 30 mxdemo-middle-gateway-setup-1 >&2; exit 1; }
  [[ "$(docker wait mxdemo-middle-gateway-setup-1)" == 0 && -s .run/partner/client-credentials.json ]] || {
    echo "The front gate could not be set up:" >&2; docker logs --tail 30 mxdemo-middle-gateway-setup-1 >&2; exit 1; }
  echo "  ready: the front gate has registered the client app"
  wait_for "the ledger can be read" 120 curl -sf http://localhost:8702/api/health
  # MI answers 401 to a call without the gate's signature: that is MI running, and refusing strangers
  wait_for "the integrator is running" 300 docker compose --env-file "$ENV_FILE" -f 2-middle-tier/docker-compose.yml exec -T step-viewer \
    python3 -c "import urllib.request,urllib.error,sys
try: urllib.request.urlopen('http://mi:8290/payments/v1/01ARZ3NDEKTSV4RRFFQ69G5FAV',timeout=5)
except urllib.error.HTTPError as e: sys.exit(e.code!=401)"
}
start_client() { say "Tier 1: the client app"; up 1-client-app; }
start_stage()  { say "The presenter's screen"; up stage; }

wait_for() {   # what, seconds, command...
  local what="$1" limit="$2" t=0; shift 2
  until "$@" >/dev/null 2>&1; do
    if (( t >= limit )); then
      echo "Gave up after ${limit}s waiting until $what. Look at: docker compose -p mxdemo-middle logs --tail 60" >&2; exit 1
    fi
    sleep 5; t=$((t+5))
  done
  echo "  ready: $what (${t}s)"
}

prepare
case "${1:-all}" in
  bank|middle|client|stage) "start_$1"; exit 0 ;;
  all) start_bank; start_middle; start_client; start_stage ;;
  *) echo "usage: $0 [bank|middle|client|stage]" >&2; exit 2 ;;
esac

cat <<'TXT'

The demo is ready.
  Presenter's screen   http://localhost:8700    start here
  1  Client app        http://localhost:8701
  2  WSO2 and services http://localhost:8702    (API Manager itself: https://localhost:9443/publisher, admin / admin)
  3  Bank              http://localhost:8703
Stop it with ./stop.sh
TXT
