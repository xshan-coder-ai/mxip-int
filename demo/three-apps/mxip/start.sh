#!/usr/bin/env bash
# Starts MXIP, the middleware on WSO2, and nothing else. 3 to 6 minutes the first time, about 2 minutes later on.
# The first start also builds the platform's images from this repository, which needs Java 21 and Maven (make build).
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$(cd ../../.. && pwd)"
for n in psp-to-mxip mxip-core mxip-to-bank; do docker network inspect "$n" >/dev/null 2>&1 || docker network create "$n" >/dev/null; done
if [[ ! -s .run/mxip.env ]]; then        # made anew for every installation, never committed
  mkdir -p .run
  (umask 077; printf 'MXIP_WEBHOOK_KEY=%s\nMXIP_CLIENT_OWNER_PW=Own-%s-1\n' "$(openssl rand -hex 32)" "$(openssl rand -hex 12)" > .run/mxip.env)
fi
if ! docker image inspect mxip/mi:dev mxip/mxtl-ledger:dev mxip/webhook-signer:dev >/dev/null 2>&1; then
  command -v mvn >/dev/null || { echo "Java 21 and Maven are needed once, to build the platform's images. Install them and run this again." >&2; exit 1; }
  make -C "$ROOT" build
fi
C=(docker compose --env-file .run/mxip.env)
"${C[@]}" build -q console
"${C[@]}" up -d || { echo "MXIP did not start. The gateway's set-up said:" >&2; "${C[@]}" logs --tail 30 gateway-setup >&2; exit 1; }
ready() {   # what, seconds, command...
  local what="$1" limit="$2" t=0; shift 2
  until "$@" >/dev/null 2>&1; do
    (( t < limit )) || { echo "Gave up after ${limit} s waiting until $what. Look at: docker compose -p mxip logs --tail 60" >&2; exit 1; }
    sleep 5; t=$((t+5))
  done
  echo "  ready: $what (${t} s)"
}
ready "MXIP's desk and records answer" 420 curl -sf http://localhost:8702/api/health
# MI answers 401 to a call without the gateway's signature: that is MI running, and refusing strangers
ready "the integrator is running" 300 "${C[@]}" exec -T console python3 -c "import urllib.request,urllib.error,sys
try: urllib.request.urlopen('http://mi:8290/payments/v1/01ARZ3NDEKTSV4RRFFQ69G5FAV',timeout=5)
except urllib.error.HTTPError as e: sys.exit(e.code!=401)"
echo "MXIP is running. WSO2 API Manager itself: https://localhost:9443/publisher (admin / admin)"
