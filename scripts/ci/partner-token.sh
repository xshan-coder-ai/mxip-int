#!/usr/bin/env bash
# Mints a fresh partner access token (OAuth2 client credentials) through the partner edge, presenting the partner's
# client certificate (partner mTLS + certificate-bound token). Used by the deploy-dev job and by the k8s-e2e smoke.
# Prints the token on stdout and nothing else; never prints a secret. Inputs from the environment only:
#   TOKEN_URL            e.g. https://api.dev.mx.example/oauth2/token
#   PARTNER_CLIENT_ID, PARTNER_CLIENT_SECRET
#   PARTNER_CERT_FILE, PARTNER_KEY_FILE   PEM files of the partner's client certificate and key
#   SCOPE                default "payments:write payments:read permits:read"
#   INSECURE=1           skip server certificate verification (labs only)
set -euo pipefail
: "${TOKEN_URL:?TOKEN_URL is required}" "${PARTNER_CLIENT_ID:?}" "${PARTNER_CLIENT_SECRET:?}"
: "${PARTNER_CERT_FILE:?}" "${PARTNER_KEY_FILE:?}"
SCOPE="${SCOPE:-payments:write payments:read permits:read}"
K=(); [[ "${INSECURE:-0}" == 1 ]] && K=(-k)
# the client secret goes to curl on stdin (a config line), never on its command line
esc() { sed 's/\\/\\\\/g; s/"/\\"/g' <<<"$1"; }       # curl config quoting: backslash and double quote
resp=$(printf 'user = "%s:%s"\n' "$(esc "$PARTNER_CLIENT_ID")" "$(esc "$PARTNER_CLIENT_SECRET")" \
  | curl -sS "${K[@]}" --fail-with-body --cert "$PARTNER_CERT_FILE" --key "$PARTNER_KEY_FILE" --config - \
      -d grant_type=client_credentials --data-urlencode "scope=$SCOPE" "$TOKEN_URL") \
  || { echo "partner-token: token endpoint refused: $(head -c 300 <<<"${resp:-}" | tr -d '\n')" >&2; exit 1; }
tok=$(jq -r '.access_token // empty' <<<"$resp")
[[ -n "$tok" ]] || { echo "partner-token: no access_token in the answer (error: $(jq -r '.error // "?"' <<<"$resp"))" >&2; exit 1; }
printf '%s' "$tok"
