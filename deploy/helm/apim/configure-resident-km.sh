#!/usr/bin/env bash
# Deploy step (Pattern 3): how gateways validate Resident Key Manager JWTs.
#
# APIM builds the Resident KM's JWKS URL from the control plane's PUBLIC hostname
# (kubernetes.ingress.controlPlane.hostname), which in-cluster gateways may not resolve. Run this after the
# control plane is up, on every deploy (it is idempotent: it changes nothing when the setting already matches).
#
#   APIM_URL=https://apim-acp-wso2am-acp-service.mx-z3-core.svc:9443 \
#   APIM_ADMIN_USER=admin APIM_ADMIN_PASSWORD=... \
#   KM_VALIDATION=jwks KM_JWKS_URL=https://<internal-acp-host>:9443/oauth2/jwks \
#     deploy/helm/apim/configure-resident-km.sh
#
#   KM_VALIDATION=pem KM_CERT_FILE=/path/to/km-signing.pem ...   # validate with the KM signing certificate
#
# Env: APIM_URL, APIM_ADMIN_USER, APIM_ADMIN_PASSWORD (from Vault in pipelines), KM_VALIDATION (jwks|pem),
#      KM_JWKS_URL (jwks) or KM_CERT_FILE (pem), CURL_INSECURE=1 to skip TLS verification (labs only).
# Exit 0: setting in place (changed or already right). Exit 1: anything else.
set -euo pipefail
: "${APIM_URL:?}" "${APIM_ADMIN_USER:?}" "${APIM_ADMIN_PASSWORD:?}" "${KM_VALIDATION:?jwks|pem}"
K=(); [[ "${CURL_INSECURE:-0}" == 1 ]] && K=(-k)
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT

case "$KM_VALIDATION" in
  jwks) : "${KM_JWKS_URL:?}"; TYPE=JWKS; VALUE="$KM_JWKS_URL" ;;
  # The KM event listener URL-decodes the PEM value before parsing it, so it is stored URL-encoded.
  pem)  : "${KM_CERT_FILE:?}"; grep -q 'BEGIN CERTIFICATE' "$KM_CERT_FILE"; TYPE=PEM
        VALUE="$(jq -rRs @uri < "$KM_CERT_FILE")" ;;
  *) echo "KM_VALIDATION must be jwks or pem" >&2; exit 1 ;;
esac

# Admin token: a DCR client owned by the admin user (DCR returns the existing client for the same name).
DCR=$(curl -sS "${K[@]}" -u "$APIM_ADMIN_USER:$APIM_ADMIN_PASSWORD" -H 'Content-Type: application/json' \
  -X POST "$APIM_URL/client-registration/v0.17/register" \
  -d "{\"callbackUrl\":\"https://localhost\",\"clientName\":\"mxip_km_config\",\"owner\":\"$APIM_ADMIN_USER\",\"grantType\":\"password\",\"saasApp\":true}")
CID=$(jq -r '.clientId // empty' <<<"$DCR"); CSEC=$(jq -r '.clientSecret // empty' <<<"$DCR")
[[ -n "$CID" ]] || { echo "DCR failed: $DCR" >&2; exit 1; }
TOKEN=$(curl -sS "${K[@]}" -u "$CID:$CSEC" --data-urlencode grant_type=password \
  --data-urlencode "username=$APIM_ADMIN_USER" --data-urlencode "password=$APIM_ADMIN_PASSWORD" \
  --data-urlencode "scope=apim:admin apim:keymanagers_manage" "$APIM_URL/oauth2/token" | jq -r '.access_token // empty')
[[ -n "$TOKEN" ]] || { echo "no admin token" >&2; exit 1; }
ADM="$APIM_URL/api/am/admin/v4"; AUTH=(-H "Authorization: Bearer $TOKEN")

KM_ID=$(curl -sS "${K[@]}" "${AUTH[@]}" "$ADM/key-managers" | jq -r '.list[] | select(.name=="Resident Key Manager") | .id')
[[ -n "$KM_ID" ]] || { echo "Resident Key Manager not found" >&2; exit 1; }
curl -sS "${K[@]}" "${AUTH[@]}" "$ADM/key-managers/$KM_ID" > "$tmp/km.json"

if jq -e --arg t "$TYPE" --arg v "$VALUE" '.certificates.type == $t and .certificates.value == $v' "$tmp/km.json" >/dev/null; then
  echo "Resident Key Manager: $TYPE validation already configured (unchanged)"; exit 0
fi
jq --arg t "$TYPE" --arg v "$VALUE" '.certificates = {type: $t, value: $v}' "$tmp/km.json" > "$tmp/put.json"
code=$(curl -sS "${K[@]}" -o "$tmp/out.json" -w '%{http_code}' "${AUTH[@]}" -H 'Content-Type: application/json' \
  -X PUT "$ADM/key-managers/$KM_ID" --data-binary @"$tmp/put.json")
if [[ "$code" == 200 ]] && jq -e --arg t "$TYPE" '.certificates.type == $t' "$tmp/out.json" >/dev/null; then
  echo "Resident Key Manager: $TYPE validation configured (changed)"
else
  echo "update failed: HTTP $code $(head -c 600 "$tmp/out.json")" >&2; exit 1
fi
