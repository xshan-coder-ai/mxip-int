#!/usr/bin/env bash
# Runs Northgate Bank (banks/northgate) as a separate product next to the local lab, and connects MXIP to it: only over
# HTTPS, with the bank's own certificate checked. Needs scripts/e2e/run.sh first. Before this, MXIP uses the bank simulator.
#   scripts/e2e/northgate.sh               start the bank, connect MXIP, print the address and the staff password
#   scripts/e2e/northgate.sh --new-secret  hand MXIP the secret that the staff page has just shown (asks for it)
#   scripts/e2e/northgate.sh --check       ... and play every situation (CI; needs scripts/e2e/orbit-pay.sh first)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_DIR="$ROOT/deploy/compose"; E2E="$COMPOSE_DIR/.e2e"; OUT="$E2E/northgate"
STAFF="${NORTHGATE_STAFF_PORT:-8097}"; PARTNER="${NORTHGATE_PARTNER_PORT:-8447}"
HOST=host.docker.internal                                # what MXIP's containers call this computer; also in the certificate
MI_SECURITY=/home/wso2carbon/wso2mi-4.6.0/repository/resources/security
[[ -f "$E2E/docker-compose.e2e.yml" ]] || { echo "start MXIP first: make mxip" >&2; exit 1; }

hand_over() {  # the id and secret, as the file MI reads again on every use; replaced in one step
  mkdir -p "$OUT/client"; printf 'client_id=mxip-middleware\nclient_secret=%s\n' "$1" > "$OUT/client/.new"
  chmod 755 "$OUT/client"; chmod 644 "$OUT/client/.new"; mv "$OUT/client/.new" "$OUT/client/NGB.properties"    # lab only: MI is another user
}
if [[ "${1:-}" == --new-secret ]]; then
  read -rsp "The new secret, from the bank's page: " SECRET; echo
  [[ "$SECRET" =~ ^[A-Za-z0-9-]{24,}$ ]] || { echo "that is not a secret of this bank" >&2; exit 1; }
  hand_over "$SECRET"; echo "MXIP has it. Waiting payments go out by themselves."; exit 0
fi

mkdir -p "$OUT/certs"; chmod 755 "$OUT" "$OUT/certs"
secret() { [[ -s "$OUT/$1" ]] || (umask 077; openssl rand -hex "$2" > "$OUT/$1"); cat "$OUT/$1"; }
FIRST=$(secret first-secret 24); PASSWORD=$(secret password 12)
[[ -s "$OUT/client/NGB.properties" ]] || hand_over "$FIRST"

cert() {  # file name, host name in the certificate
  MSYS_NO_PATHCONV=1 openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=Northgate Bank (lab)" \
    -addext "subjectAltName=$2" -keyout "$OUT/certs/$1.key" -out "$OUT/certs/$1.pem" 2>/dev/null
  chmod 644 "$OUT/certs/$1.key" "$OUT/certs/$1.pem"       # lab only: the bank is another user
}
[[ -s "$OUT/certs/bank.pem" ]] && openssl x509 -checkend 86400 -noout -in "$OUT/certs/bank.pem" >/dev/null || cert bank "DNS:$HOST,DNS:localhost"

(umask 077; cat > "$OUT/app.env" <<ENV
PARTNER_ID=mxip-middleware
PARTNER_SECRET=$FIRST
STAFF_PASSWORD=$PASSWORD
PUBLIC_URL=http://localhost:$STAFF
TLS_CERT=/certs/bank.pem
TLS_KEY=/certs/bank.key
DEMO_CONTROLS=on
ENV
)
STACK=(docker compose -f "$ROOT/banks/northgate/compose.yml")
if [[ "$(docker info -f '{{.OperatingSystem}}')" != *"Docker Desktop"* ]]; then     # reachable from MXIP's containers, not from the network
  BRIDGE=$(docker network inspect bridge -f '{{(index .IPAM.Config 0).Gateway}}')
  printf 'services:\n  app:\n    ports: [ "%s:%s:8443" ]\n' "$BRIDGE" "$PARTNER" > "$OUT/ports.yml"; STACK+=(-f "$OUT/ports.yml")
fi
export NORTHGATE_ENV="$OUT/app.env" NORTHGATE_CERTS="$OUT/certs" NORTHGATE_STAFF_PORT="$STAFF" NORTHGATE_PARTNER_PORT="$PARTNER"
echo "1. the bank"
"${STACK[@]}" up -d --build --wait --wait-timeout 120 || { "${STACK[@]}" logs --tail 50; exit 1; }

echo "2. MXIP trusts the bank's certificate, and signs in there"
trust() {  # certificate files, added to MI's own trust list
  cat "$@" | docker run --rm -i --user 0 --entrypoint sh mxip/mi:dev -c '
    set -e; cp '"$MI_SECURITY"'/client-truststore.jks /tmp/t.jks; chmod 600 /tmp/t.jks; K=$(command -v keytool || echo "$JAVA_HOME/bin/keytool")
    awk "/BEGIN/{n++} {print > (\"/tmp/c\" n \".pem\")}"
    for c in /tmp/c*.pem; do "$K" -importcert -noprompt -alias "$(basename $c)" -file $c -keystore /tmp/t.jks -storepass wso2carbon >&2; done
    cat /tmp/t.jks' > "$OUT/truststore.jks" 2> "$OUT/keytool.log" || { cat "$OUT/keytool.log" >&2; exit 1; }
  chmod 644 "$OUT/truststore.jks"
}
CERTS=("$OUT/certs/bank.pem")
if [[ "${1:-}" == --check ]]; then                        # trusted, but made for another name: MXIP must still refuse it
  cert other-name "DNS:another-bank.example"; cert unknown "DNS:$HOST"; CERTS+=("$OUT/certs/other-name.pem")
fi
trust "${CERTS[@]}"
cat > "$OUT/mi.yml" <<YAML
services:
  mi:
    environment:
      NGB_COREBANK_URL: https://$HOST:$PARTNER/CoreBank/TransferService
      NGB_COREBANK_INQUIRY_URL: https://$HOST:$PARTNER/CoreBank/TransferService
      NGB_TOKEN_URL: https://$HOST:$PARTNER/oauth2/token
      NGB_CLIENT_FILE: /bank-client/NGB.properties
      NGB_TOKEN_SCOPE: transfers:create
    extra_hosts: [ "$HOST:host-gateway" ]
    volumes:
      - ./.e2e/northgate/client:/bank-client:ro
      - ./.e2e/northgate/truststore.jks:$MI_SECURITY/client-truststore.jks:ro
YAML
cd "$COMPOSE_DIR"
docker compose -f docker-compose.yml -f .e2e/docker-compose.e2e.yml -f .e2e/northgate/mi.yml up -d --no-deps --force-recreate mi
for ((t = 0; ; t += 5)); do
  [[ "$(curl -s -o /dev/null -w '%{http_code}' http://localhost:8290/payments/v1/01ARZ3NDEKTSV4RRFFQ69G5FAV)" == 401 ]] && break
  (( t < 300 )) || { echo "MI did not come back" >&2; docker logs --tail 100 mxip-mi-1 >&2; exit 1; }; sleep 5
done

if [[ "${1:-}" == --check ]]; then
  export BANK_URL="http://localhost:$STAFF" BANK_PARTNER_URL="https://localhost:$PARTNER" STAFF_PASSWORD="$PASSWORD" BANK_CA="$OUT/certs/bank.pem"
  export ORBIT_URL="http://localhost:${ORBIT_PORT:-8096}" APP_PASSWORD="$(cat "$E2E/orbit-pay/password")" BANK=northgate
  python3 "$ROOT/clients/orbit-pay/check_live.py"
  HAND_OVER="$ROOT/scripts/e2e/northgate.sh --new-secret" CERTS="$OUT/certs" RESTART_BANK="docker restart northgate-bank-app-1" python3 "$ROOT/banks/northgate/check_live.py"
else
  echo "The bank's staff page: http://localhost:$STAFF   password: $PASSWORD"
  echo "MXIP's entrance to it: https://localhost:$PARTNER (MXIP only)"
fi
