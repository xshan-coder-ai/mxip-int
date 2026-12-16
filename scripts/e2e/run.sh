#!/usr/bin/env bash
# End-to-end M1 check on one Docker host (CI runner or a laptop):
#   1. enable APIM's backend JWT (base64url) in a copy of the image's own deployment.toml
#   2. export the gateway signing cert (primary keystore, alias wso2carbon) for MI's JWT handler
#   3. start deploy/compose (APIM, MI, MXTL, PostgreSQL, RabbitMQ, NGB mock, collector)
#   4. import a LOCAL variant of the Payments API with apictl, publish it
#   5. create a DevPortal app, subscribe, get a client-credentials token
#   6. run tests/k6/payments-smoke.js through the gateway
# Prereqs: docker (compose v2), curl, jq, python3 + PyYAML, apictl on PATH, images built (make build).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_DIR="$ROOT/deploy/compose"
OUT="$COMPOSE_DIR/.e2e"; mkdir -p "$OUT"
APIM_IMAGE="${APIM_IMAGE:-wso2/wso2am:4.7.0}"
APIM="https://localhost:9443"
GW="https://localhost:8243"
ADMIN="admin:admin"                      # GA image default; local only
log() { printf '\n== %s\n' "$*"; }

log "1. APIM config: backend JWT on"
docker pull -q "$APIM_IMAGE" >/dev/null
APIM_HOME="$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$APIM_IMAGE" | sed -n 's/^WSO2_SERVER_HOME=//p')"
APIM_HOME="${APIM_HOME:-/home/wso2carbon/wso2am-4.7.0}"
docker run --rm --entrypoint cat "$APIM_IMAGE" "$APIM_HOME/repository/conf/deployment.toml" > "$OUT/apim-deployment.toml"
if grep -qE '^\s*\[apim\.jwt\]' "$OUT/apim-deployment.toml"; then
  echo "ERROR: image toml already has an active [apim.jwt]; edit it instead of appending" >&2; exit 1
fi
# The shipped toml has [apim.jwt] commented out (product-apim v4.7.0), so appending the table is valid TOML.
# RFC 9457 problem bodies: APIM must build/format application/problem+json as JSON (response schema validation).
printf '\n[[custom_message_formatters]]\ncontent_type = "application/problem+json"\nclass = "org.apache.synapse.commons.json.JsonStreamFormatter"\n\n[[custom_message_builders]]\ncontent_type = "application/problem+json"\nclass = "org.apache.synapse.commons.json.JsonStreamBuilder"\n' >> "$OUT/apim-deployment.toml"
printf '\n[apim.jwt]\nenable = true\nencoding = "base64url"\nclaim_dialect = "http://wso2.org/claims"\nheader = "X-JWT-Assertion"\nsigning_algorithm = "SHA256withRSA"\n' >> "$OUT/apim-deployment.toml"

log "2. Export gateway JWT signing cert for MI"
docker run --rm --entrypoint sh "$APIM_IMAGE" -c \
  "\"\${JAVA_HOME:-/opt/java/openjdk}/bin/keytool\" -exportcert -rfc -alias wso2carbon -storepass wso2carbon \
   -keystore $APIM_HOME/repository/resources/security/wso2carbon.jks" > "$COMPOSE_DIR/mi/gateway-jwt.pem"
grep -q 'BEGIN CERTIFICATE' "$COMPOSE_DIR/mi/gateway-jwt.pem"

# Lab NGB holiday (M10): the first Sunday-Thursday at least 9 days back (NGB time), so the lost-window cases see a
# past-due weekday that must never open a LOST_WINDOW break. Oracle O18 reads the same file.
NGB_HOLIDAY=$(TZ=Etc/GMT-3 date -d "-9 days" +%F)
while [[ "$(date -d "$NGB_HOLIDAY" +%u)" == 5 || "$(date -d "$NGB_HOLIDAY" +%u)" == 6 ]]; do NGB_HOLIDAY=$(date -d "$NGB_HOLIDAY +1 day" +%F); done
echo "$NGB_HOLIDAY" > "$OUT/ngb-holidays"

cat > "$OUT/docker-compose.e2e.yml" <<YAML
services:
  apim:
    volumes:
      - ./.e2e/apim-deployment.toml:${APIM_HOME}/repository/conf/deployment.toml:ro
  mxtl:
    environment:
      MXTL_APPROVALS_PUBLIC_KEY_FILE: /run/mx-approvals/issuer.pub.pem
      MXTL_LOST_WINDOW_HOLIDAYS: "${NGB_HOLIDAY}"
      MXTL_DR_FINALITY_WINDOW: 1d
    volumes:
      - ./.e2e/approvals/issuer.pub.pem:/run/mx-approvals/issuer.pub.pem:ro
YAML

log "2a. Dev-only approval issuer keypair (CH-47 TM47-03/04): scripts sign approver tokens, MXTL gets the public key"
rm -rf "$OUT/approvals"; mkdir -p "$OUT/approvals"
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$OUT/approvals/issuer.key.pem" 2>/dev/null
openssl pkey -in "$OUT/approvals/issuer.key.pem" -pubout -out "$OUT/approvals/issuer.pub.pem"
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$OUT/approvals/foreign.key.pem" 2>/dev/null
chmod 644 "$OUT/approvals/issuer.pub.pem"   # dev-only, generated per run; production key comes from Vault via ESO

log "2b. Dev-only SFTP keys for the settlement pull (CH-40 D-CH40-1): client key, pinned host key"
# CPR WS-Security (CH-41 §5.1, U-100; M16): MX's signing key and the certificate CPR registered. Dev-only, generated
# per run; production mounts them from Vault via ESO (mi.cprWsSec.keySecret).
rm -rf "$OUT/cpr-wssec"; mkdir -p "$OUT/cpr-wssec"
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=mx-cpr-signing-dev" \
  -keyout "$OUT/cpr-wssec/signing-key.pem" -out "$OUT/cpr-wssec/signing-cert.pem" 2>/dev/null
chmod 644 "$OUT/cpr-wssec/signing-key.pem"   # dev-only: MI runs as another uid
rm -rf "$OUT/sftp" "$OUT/ssh"; mkdir -p "$OUT/sftp" "$OUT/ssh"
ssh-keygen -q -t ed25519 -N '' -C mx-settlement-e2e -f "$OUT/sftp/id_ed25519"
ssh-keygen -q -t ed25519 -N '' -C ngb-sftp-e2e -f "$OUT/sftp/ssh_host_ed25519_key"
chmod 644 "$OUT/sftp/id_ed25519"          # dev-only: MI runs as another uid; production mounts it from the secret store
printf 'sftp %s\n' "$(cut -d' ' -f1,2 "$OUT/sftp/ssh_host_ed25519_key.pub")" > "$OUT/ssh/known_hosts"
chmod 755 "$OUT/ssh"; chmod 644 "$OUT/ssh/known_hosts"

log "3. Start the stack"
cd "$COMPOSE_DIR"
docker compose -f docker-compose.yml -f .e2e/docker-compose.e2e.yml up -d \
  postgres rabbitmq mxtl-migrate mxtl ngb-mock webhook-signer orbitpay-mock cpr-mock sftp toxiproxy mi apim otel-collector jaeger
wait_for() {  # name, command, timeout seconds
  local t=0; until eval "$2" >/dev/null 2>&1; do
    t=$((t+5)); if (( t > $3 )); then echo "TIMEOUT waiting for $1" >&2; docker compose ps; docker compose logs --tail 200 "$4" >&2; exit 1; fi; sleep 5
  done; echo "$1 ready (${t}s)"
}
wait_for mxtl "curl -sf http://localhost:8080/actuator/health/readiness" 300 mxtl
# Every versioned migration applied by the Flyway 12 image, nothing failed (M24; Boot 4.2 manages Flyway 12.11).
EXPECTED=$(ls "$ROOT/services/mxtl-ledger/src/main/resources/db/migration" | grep -c '^V[0-9]*__.*\.sql$')
APPLIED=$(docker compose exec -T postgres psql -U mxtl_owner -d mxtl -At -c \
  "SELECT count(*) FILTER (WHERE success) || ' ' || count(*) FILTER (WHERE NOT success) || ' ' || max(version::int) FROM flyway_schema_history WHERE version IS NOT NULL")
read -r OK BAD TOP <<<"$APPLIED"
[[ "$OK" == "$EXPECTED" && "$BAD" == 0 && "$TOP" == "$EXPECTED" ]] || { echo "migrations: $APPLIED (expected $EXPECTED ok, 0 failed)" >&2; docker compose logs mxtl-migrate >&2; exit 1; }
FW=$(docker compose logs mxtl-migrate 2>/dev/null | grep -oE 'Flyway (OSS|Community)?[^0-9]*[0-9]+\.[0-9]+\.[0-9]+' | head -1)
echo "migrations: V1-V$TOP applied, none failed (${FW:-Flyway version not logged})"
[[ -z "$FW" || "$FW" =~ \ 12\. ]] || { echo "expected Flyway 12.x, got: $FW" >&2; exit 1; }
wait_for cpr-mock "curl -sf http://localhost:8091/__admin/health" 180 cpr-mock   # installs its WS-Security libraries first
# MI answers 401 from the backend-JWT handler once the CApp is deployed.
wait_for mi "[ \"\$(curl -s -o /dev/null -w '%{http_code}' http://localhost:8290/payments/v1/01ARZ3NDEKTSV4RRFFQ69G5FAV)\" = 401 ]" 300 mi
wait_for apim "curl -skf $APIM/services/Version" 600 apim

log "4. Import local variants of the Payments and Permit Fees APIs"
apictl add env e2e --apim "$APIM" >/dev/null 2>&1 || true
apictl login e2e -u admin -p admin -k
import_local() {  # project-dir api-name
  local src="$ROOT/apim/$1" variant="$OUT/$1" out=""
  rm -rf "$variant"; cp -r "$src" "$variant"
  python3 - "$variant/api.yaml" "$variant/Definitions/swagger.yaml" <<'PY'
import sys, yaml
p = sys.argv[1]; d = yaml.safe_load(open(p))
a = d["data"]
# Local differences only: no partner client certs, no partner role, plain HTTP to MI inside compose.
a["securityScheme"] = ["oauth2", "oauth_basic_auth_api_key_mandatory"]
a["visibility"] = "PUBLIC"; a.pop("visibleRoles", None)
a["policies"] = ["Unlimited"]; a.pop("apiThrottlingPolicy", None)
for op in a["operations"]: op["scopes"] = []
a["scopes"] = []
yaml.safe_dump(d, open(p, "w"), sort_keys=False)
# The OpenAPI definition also carries scopes (global and per operation, e.g. GET payments:read);
# APIM enforces them from there, so strip them in the local variant as well.
o = sys.argv[2]; spec = yaml.safe_load(open(o))
spec.pop("security", None)
for path in spec.get("paths", {}).values():
    for op in path.values():
        if isinstance(op, dict): op.pop("security", None)
yaml.safe_dump(spec, open(o, "w"), sort_keys=False)
PY
  apictl import api -f "$variant" -e e2e --params "$src/Params/api_params.yaml" --update --rotate-revision -k \
    || apictl import api -f "$variant" -e e2e --params "$src/Params/api_params.yaml" -k
  # The Publisher indexes a fresh import asynchronously: retry until it can be found and published.
  for _ in $(seq 1 24); do
    out=$(apictl change-status api -a Publish -n "$2" -v v1 -e e2e -k 2>&1) && break
    grep -qiE 'already|PUBLISHED|not allowed|invalid' <<<"$out" && break
    sleep 5
  done
  echo "$2: $(echo "$out" | tail -1)"   # already PUBLISHED is fine
}
import_local payments-api PaymentsAPI
import_local permit-fees-api PermitFeesAPI

log "5. DevPortal app, subscription, token"
DCR=$(curl -sk -u "$ADMIN" -H 'Content-Type: application/json' -X POST "$APIM/client-registration/v0.17/register" \
  -d '{"callbackUrl":"https://localhost","clientName":"mxip_e2e","owner":"admin","grantType":"client_credentials password refresh_token","saasApp":true}')
CID=$(jq -r .clientId <<<"$DCR"); CSEC=$(jq -r .clientSecret <<<"$DCR")
ADMIN_TOKEN=$(curl -sk -u "$CID:$CSEC" -d 'grant_type=password&username=admin&password=admin&scope=apim:subscribe apim:app_manage apim:sub_manage apim:api_view' \
  "$APIM/oauth2/token" | jq -r .access_token)
DP="$APIM/api/am/devportal/v3"; AUTH=(-H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json')
API_ID=""; for _ in $(seq 1 30); do
  API_ID=$(curl -sk "${AUTH[@]}" "$DP/apis?query=name:PaymentsAPI" | jq -r '.list[0].id // empty'); [[ -n "$API_ID" ]] && break; sleep 5
done; [[ -n "$API_ID" ]] || { echo "API not visible in DevPortal" >&2; exit 1; }
APP_ID=$(curl -sk "${AUTH[@]}" -X POST "$DP/applications" -d '{"name":"orbit-pay-e2e","throttlingPolicy":"Unlimited","description":"e2e"}' | jq -r .applicationId)
curl -skf "${AUTH[@]}" -X POST "$DP/subscriptions" -d "{\"applicationId\":\"$APP_ID\",\"apiId\":\"$API_ID\",\"throttlingPolicy\":\"Unlimited\"}" >/dev/null
FEES_ID=""; for _ in $(seq 1 30); do
  FEES_ID=$(curl -sk "${AUTH[@]}" "$DP/apis?query=name:PermitFeesAPI" | jq -r '.list[0].id // empty'); [[ -n "$FEES_ID" ]] && break; sleep 5
done; [[ -n "$FEES_ID" ]] || { echo "PermitFeesAPI not visible in DevPortal" >&2; exit 1; }
curl -skf "${AUTH[@]}" -X POST "$DP/subscriptions" -d "{\"applicationId\":\"$APP_ID\",\"apiId\":\"$FEES_ID\",\"throttlingPolicy\":\"Unlimited\"}" >/dev/null
KEYS=$(curl -sk "${AUTH[@]}" -X POST "$DP/applications/$APP_ID/generate-keys" \
  -d '{"keyType":"PRODUCTION","keyManager":"Resident Key Manager","grantTypesToBeSupported":["client_credentials"],"callbackUrl":"","validityTime":3600}')
CK=$(jq -r .consumerKey <<<"$KEYS"); CS=$(jq -r .consumerSecret <<<"$KEYS")
TOKEN=$(curl -sk -u "$CK:$CS" -d 'grant_type=client_credentials' "$APIM/oauth2/token" | jq -r .access_token)
[[ -n "$TOKEN" && "$TOKEN" != null ]] || { echo "no partner token: $KEYS" >&2; exit 1; }
printf '%s' "$TOKEN" > "$OUT/partner-token"   # reused by scripts/e2e/fault-cases.sh
printf '%s:%s' "$CK" "$CS" > "$OUT/partner-client"; chmod 600 "$OUT/partner-client"   # dev-only, per run: soak re-mints tokens
sleep 10   # gateway picks up the subscription via events

log "6a. Layer probes (status + body, so failures are diagnosable from the job log)"
BODY='{"op_payment_ref":"PROBE-REF-1","amount":"1000","currency":"IQD","creditor":{"ngb_account":"NGB0012345678"},"purpose":"TRANSFER"}'
probe() { echo "--- $1"; shift; curl -sk -o /tmp/probe.body -w 'HTTP %{http_code}\n' "$@" || true; head -c 600 /tmp/probe.body; echo; }
probe "ledger direct (expect 202)" -X POST http://localhost:8080/v1/accept -H 'Content-Type: application/json' \
  -H 'X-MX-Client-Id: probe-client' -H "Idempotency-Key: $(cat /proc/sys/kernel/random/uuid)" -d "$BODY"
probe "MI direct, no JWT (expect 401, empty body)" -X POST http://localhost:8290/payments/v1/ -H 'Content-Type: application/json' \
  -H "Idempotency-Key: $(cat /proc/sys/kernel/random/uuid)" -d "$BODY"
probe "gateway POST (expect 202)" -X POST "$GW/payments/v1/" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -H "Idempotency-Key: $(cat /proc/sys/kernel/random/uuid)" -d "${BODY/PROBE-REF-1/PROBE-REF-2}"
PROBE_ID=$(jq -r .mx_txn_id /tmp/probe.body 2>/dev/null || true)
sleep 3
probe "gateway GET of the probe payment (expect 200)" "$GW/payments/v1/$PROBE_ID" -H "Authorization: Bearer $TOKEN"
probe "gateway POST without trailing slash" -X POST "$GW/payments/v1" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -H "Idempotency-Key: $(cat /proc/sys/kernel/random/uuid)" -d "${BODY/PROBE-REF-1/PROBE-REF-3}"

log "6. k6 smoke through the gateway"
if ! docker run --rm --network host -v "$ROOT/tests/k6:/scripts:ro" grafana/k6:latest run /scripts/payments-smoke.js \
  -e BASE_URL="$GW/payments/v1" -e TOKEN="$TOKEN" -e INSECURE=1; then
  log "k6 failed: filtered logs"
  for svc in apim mi mxtl; do
    echo "--- $svc"; docker compose logs --no-color --tail 400 "$svc" | grep -iE 'error|exception|warn|denied|unauthor|invalid|event = payments|event=payments|dispatch-' | grep -v non-existent | tail -40
  done
  exit 1
fi
