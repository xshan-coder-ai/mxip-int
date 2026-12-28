#!/usr/bin/env bash
# MXIP side: registers Orbit Pay's hosted client app. Run it where the API Manager admin address can be reached.
#   1. an application of its own in the Developer Portal, subscribed to the Payments and Permit Fees APIs
#   2. its client id and secret, written to $OUT/client.env (mode 600): hand them over safely, then delete the file
#   3. its webhook address for the ledger, written to $OUT/webhook-targets.yaml
#   4. with --apply-local: restarts the local lab's ledger with that address (scripts/e2e/run.sh must have run)
# Safe to run again: what exists is reused.
#
#   WEBHOOK_URL=https://pay.example/orbit-pay/webhooks scripts/partners/register-orbit-pay.sh [--apply-local]
#
# Settings: APIM (admin address), APIM_CA (certificate to trust), APIM_USER and APIM_PASSWORD (application owner), PLAN.
# The defaults are the local lab's. Outside the lab the owner needs the role mx-partner, and the client also needs a
# certificate registered on both APIs (apim/*/Params, mutualSslCerts).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_DIR="$ROOT/deploy/compose"
APIM="${APIM:-https://localhost:9443}"
APIM_CA="${APIM_CA:-$COMPOSE_DIR/mi/gateway-jwt.pem}"      # the lab gateway serves this same certificate
APIM_USER="${APIM_USER:-admin}"; APIM_PASSWORD="${APIM_PASSWORD:-admin}"
PLAN="${PLAN:-Unlimited}"
NAME="${NAME:-orbit-pay-client}"
OUT="${OUT:-$COMPOSE_DIR/.e2e/orbit-pay}"
: "${WEBHOOK_URL:?set WEBHOOK_URL to the address MXIP sends webhooks to}"
[[ "$WEBHOOK_URL" =~ ^https?://[A-Za-z0-9.-]+(:[0-9]+)?/orbit-pay/webhooks$ ]] || { echo "WEBHOOK_URL must be http(s)://host[:port]/orbit-pay/webhooks" >&2; exit 2; }
APPLY=0; [[ "${1:-}" == --apply-local ]] && APPLY=1
[[ $APPLY == 1 || "$WEBHOOK_URL" == https://* ]] || { echo "outside the local lab the webhook address must begin with https://" >&2; exit 2; }
umask 077; mkdir -p "$OUT"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT

# Secrets go to curl in files, never as arguments, so they do not show in the process list.
api() {  # auth-config method path [json] -> body on stdout, status in $T/status
  local args=(-sS --cacert "$APIM_CA" -K "$1" -X "$2" -o "$T/body" -w '%{http_code}' --max-time 60)
  if [[ -n "${4:-}" ]]; then printf '%s' "$4" > "$T/json"; args+=(-H 'Content-Type: application/json' --data-binary "@$T/json"); fi
  curl "${args[@]}" "$APIM$3" > "$T/status"; cat "$T/body"
}
ok() { local s; s=$(cat "$T/status"); [[ " $1 " == *" $s "* ]] || { echo "$2: HTTP $s: $(head -c 300 "$T/body")" >&2; exit 1; }; }
esc() { sed 's/\\/\\\\/g; s/"/\\"/g' <<<"$1"; }
basic() { printf 'user = "%s"\n' "$(esc "$1:$2")"; }

echo "1. sign in to API Manager"
basic "$APIM_USER" "$APIM_PASSWORD" > "$T/owner"
DCR=$(api "$T/owner" POST /client-registration/v0.17/register "$(jq -nc --arg o "$APIM_USER" \
  '{callbackUrl:"https://localhost",clientName:"mxip_partner_setup",owner:$o,grantType:"password",saasApp:true}')"); ok "200 201" "client registration"
basic "$(jq -r .clientId <<<"$DCR")" "$(jq -r .clientSecret <<<"$DCR")" > "$T/setup"
jq -nr --arg u "$APIM_USER" --arg p "$APIM_PASSWORD" \
  '"grant_type=password&username=\($u|@uri)&password=\($p|@uri)&scope=apim:subscribe%20apim:app_manage%20apim:sub_manage%20apim:api_view"' > "$T/form"
curl -sS --cacert "$APIM_CA" -K "$T/setup" --data-binary "@$T/form" "$APIM/oauth2/token" > "$T/token"
ACCESS=$(jq -r '.access_token // empty' "$T/token"); [[ -n "$ACCESS" ]] || { echo "sign-in failed: $(jq -c '{error,error_description}' "$T/token")" >&2; exit 1; }
printf 'header = "Authorization: Bearer %s"\n' "$ACCESS" > "$T/auth"
DP=/api/am/devportal/v3

echo "2. application $NAME"
api "$T/auth" POST "$DP/applications" "$(jq -nc --arg n "$NAME" '{name:$n,throttlingPolicy:"Unlimited",description:"Orbit Pay client app, hosted on its own"}')" > "$T/app"
ok "200 201 409" "create the application"
if [[ "$(cat "$T/status")" == 409 ]]; then
  api "$T/auth" GET "$DP/applications?query=$NAME&limit=100" > "$T/apps"; ok 200 "find the application"
  APP=$(jq -r --arg n "$NAME" '[.list[] | select(.name == $n)][0].applicationId // empty' "$T/apps")
else APP=$(jq -r .applicationId "$T/app"); fi
[[ "$APP" =~ ^[0-9a-f-]{36}$ ]] || { echo "no application id" >&2; exit 1; }

echo "3. subscriptions"
for API in PaymentsAPI PermitFeesAPI; do
  ID=""; for _ in $(seq 1 30); do
    api "$T/auth" GET "$DP/apis?query=name:$API" > "$T/apis"; ok 200 "find $API"
    ID=$(jq -r --arg n "$API" '[.list[] | select(.name == $n)][0].id // empty' "$T/apis"); [[ -n "$ID" ]] && break; sleep 4
  done; [[ -n "$ID" ]] || { echo "$API is not visible in the Developer Portal" >&2; exit 1; }
  api "$T/auth" POST "$DP/subscriptions" "$(jq -nc --arg a "$APP" --arg i "$ID" --arg p "$PLAN" '{applicationId:$a,apiId:$i,throttlingPolicy:$p}')" > /dev/null
  ok "200 201 409" "subscribe to $API"
done

echo "4. client id and secret"
api "$T/auth" GET "$DP/applications/$APP/keys" > "$T/keys"; ok 200 "read the keys"
if [[ "$(jq '[.list[] | select(.keyType == "PRODUCTION")] | length' "$T/keys")" == 0 ]]; then
  api "$T/auth" POST "$DP/applications/$APP/generate-keys" '{"keyType":"PRODUCTION","keyManager":"Resident Key Manager","grantTypesToBeSupported":["client_credentials"],"callbackUrl":"","validityTime":3600}' > "$T/key"
  ok "200 201" "make the keys"
else jq '[.list[] | select(.keyType == "PRODUCTION")][0]' "$T/keys" > "$T/key"; fi
CK=$(jq -r '.consumerKey // empty' "$T/key"); CS=$(jq -r '.consumerSecret // empty' "$T/key")
[[ -n "$CK" && -n "$CS" ]] || { echo "API Manager no longer shows the secret: make a new one in the Developer Portal (application $NAME)" >&2; exit 1; }
basic "$CK" "$CS" > "$T/client"
curl -sS --cacert "$APIM_CA" -K "$T/client" -d grant_type=client_credentials "$APIM/oauth2/token" | jq -e '.access_token' > /dev/null \
  || { echo "the client id and secret do not work" >&2; exit 1; }
printf 'CLIENT_ID=%s\nCLIENT_SECRET=%s\n' "$CK" "$CS" > "$OUT/client.env"

echo "5. webhook address for the ledger"
# MXTL knows a client by its application id (claim applicationUUId in the gateway's note to MI).
cat > "$OUT/webhook-targets.yaml" <<YAML
mxtl:
  webhooks:
    targets:
      "[$APP]": "$WEBHOOK_URL"
YAML
chmod 644 "$OUT/webhook-targets.yaml"; printf '%s' "$APP" > "$OUT/application-id"

if [[ $APPLY == 1 ]]; then
  echo "6. restart the lab's ledger with it"
  chmod 755 "$OUT"
  cat > "$OUT/mxtl.yml" <<YAML
services:
  mxtl:
    environment:
      SPRING_CONFIG_ADDITIONAL_LOCATION: optional:file:/config/decimal-profiles.yaml,file:/partners/webhook-targets.yaml
    volumes:
      - $OUT/webhook-targets.yaml:/partners/webhook-targets.yaml:ro
YAML
  cd "$COMPOSE_DIR"
  docker compose -f docker-compose.yml -f .e2e/docker-compose.e2e.yml -f "$OUT/mxtl.yml" up -d --no-deps --wait --wait-timeout 300 mxtl
else
  echo "6. add this to the environment's Helm values, then upgrade:"
  printf '     mxtl:\n       webhookTargets:\n         "%s": %s\n' "$APP" "$WEBHOOK_URL"
fi
echo "Orbit Pay is registered. Its id and secret: $OUT/client.env"
