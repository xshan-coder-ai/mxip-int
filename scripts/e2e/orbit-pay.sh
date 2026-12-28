#!/usr/bin/env bash
# Runs the hosted client app (clients/orbit-pay) next to the local lab, as a separate product: its own compose project,
# its own settings, and only the lab's public ports in between. Needs scripts/e2e/run.sh first.
#   scripts/e2e/orbit-pay.sh           register it and start it, then open the address it prints
#   scripts/e2e/orbit-pay.sh --check   ... and play every situation (CI)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
E2E="$ROOT/deploy/compose/.e2e"; OUT="$E2E/orbit-pay"
PORT="${ORBIT_PORT:-8096}"
[[ -f "$E2E/docker-compose.e2e.yml" ]] || { echo "start the lab first: scripts/e2e/run.sh" >&2; exit 1; }
mkdir -p "$OUT/certs"

# How a container reaches a port of this computer: Docker's bridge address on Linux, a fixed name on Docker Desktop.
if [[ "$(docker info -f '{{.OperatingSystem}}')" == *"Docker Desktop"* ]]; then BACK=host.docker.internal
else BACK=$(docker network inspect bridge -f '{{(index .IPAM.Config 0).Gateway}}'); fi

WEBHOOK_URL="http://$BACK:$PORT/orbit-pay/webhooks" OUT="$OUT" "$ROOT/scripts/partners/register-orbit-pay.sh" --apply-local

[[ -s "$OUT/password" ]] || (umask 077; openssl rand -hex 12 > "$OUT/password")
KEY=$(sed -n 's/.*WEBHOOK_KEYS_DEFAULT: "\([0-9a-f]*\)".*/\1/p' "$ROOT/deploy/compose/docker-compose.yml")
[[ -n "$KEY" ]] || { echo "no lab webhook key in docker-compose.yml" >&2; exit 1; }
(umask 077; { cat "$OUT/client.env"; cat <<ENV
GATEWAY_URL=https://host.docker.internal:8243
TOKEN_URL=https://host.docker.internal:9443/oauth2/token
CA_CERT=/certs/mxip.pem
TLS_NAME=localhost
WEBHOOK_KEYS=$KEY
APP_PASSWORD=$(cat "$OUT/password")
PUBLIC_URL=http://localhost:$PORT
WEBHOOK_RECEIPTS=on
ENV
} > "$OUT/app.env")
cp "$ROOT/deploy/compose/mi/gateway-jwt.pem" "$OUT/certs/mxip.pem"; chmod 755 "$OUT/certs"; chmod 644 "$OUT/certs/mxip.pem"

FILES=(-f "$ROOT/clients/orbit-pay/compose.yml")
if [[ "$BACK" != host.docker.internal ]]; then          # reachable from the lab's containers, not from the network
  printf 'services:\n  app:\n    ports: [ "%s:%s:8080" ]\n' "$BACK" "$PORT" > "$OUT/ports.yml"; FILES+=(-f "$OUT/ports.yml")
fi
export ORBIT_ENV="$OUT/app.env" ORBIT_CERTS="$OUT/certs" ORBIT_PORT="$PORT"
docker compose "${FILES[@]}" up -d --build --wait --wait-timeout 120 || { docker compose "${FILES[@]}" logs --tail 50; exit 1; }

if [[ "${1:-}" == --check ]]; then
  ORBIT_URL="http://localhost:$PORT" APP_PASSWORD="$(cat "$OUT/password")" python3 "$ROOT/clients/orbit-pay/check_live.py" \
    || { docker compose "${FILES[@]}" logs --tail 80; exit 1; }
else
  echo "Open http://localhost:$PORT. Password: $(cat "$OUT/password")"
  echo "Stop it with: docker compose -p orbit-pay down (add -v to delete its payments)"
fi
