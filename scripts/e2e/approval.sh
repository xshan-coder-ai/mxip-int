#!/usr/bin/env bash
# Dev-only approver tokens for the compose cases (CH-47 TM47-03/04, G-02). Sourced by the case scripts.
# The signing key is generated per run by run.sh (.e2e/approvals); production approvers get tokens from the
# operations identity provider and MXTL only ever holds the public key (Vault via ESO).
APPROVAL_DIR="${APPROVAL_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/deploy/compose/.e2e/approvals}"
APPROVAL_ISSUER="${APPROVAL_ISSUER:-mx-ops-idp}"

_b64url() { openssl base64 -A | tr '+/' '-_' | tr -d '='; }

# approval_jwt sub role action target [exp_offset_s=300] [key=issuer] [iat_offset_s=0] [jti]
approval_jwt() {
  local sub="$1" role="$2" act="$3" tgt="$4" expo="${5:-300}" key="${6:-$APPROVAL_DIR/issuer.key.pem}" iato="${7:-0}"
  local jti="${8:-$(openssl rand -hex 16)}" now; now=$(date +%s)
  local h p
  h=$(printf '{"alg":"RS256","typ":"JWT"}' | _b64url)
  p=$(jq -cn --arg iss "$APPROVAL_ISSUER" --arg sub "$sub" --arg role "$role" --arg act "$act" --arg tgt "$tgt" \
        --arg jti "$jti" --argjson iat $((now + iato)) --argjson exp $((now + iato + expo)) \
        '{iss:$iss,aud:"mxtl-approvals",sub:$sub,roles:[$role],act:$act,tgt:$tgt,jti:$jti,iat:$iat,exp:$exp}' | _b64url)
  printf '%s.%s.%s' "$h" "$p" "$(printf '%s.%s' "$h" "$p" | openssl dgst -sha256 -sign "$key" -binary | _b64url)"
}

# approval_args path json: sets APPROVAL_ARGS (curl -H ...) for an approval endpoint, minting a token whose subject
# is the body's "approver" (and "approver2"); other paths, or no approver in the body, get no header.
approval_args() {
  APPROVAL_ARGS=()
  local path="$1" json="$2" act="" tgt="" role="ops-approver" a1 a2
  case "$path" in
    /v1/recon/breaks/*/write-off/approve) act=break.write-off; role=finance-approver ;;
    /v1/recon/breaks/*/approve) act=break.approve ;;
    /v1/recon/breaks/*/reject) act=break.reject ;;
    /v1/transactions/*/reversal-request) act=reversal.request ;;
    /v1/transactions/*/reversal-refusal) act=reversal.refusal ;;
    /v1/transactions/*/reversal-confirmation) act=reversal.confirmation ;;
    /v1/sagas/*/refund-release) act=refund.release; role=finance-approver ;;
    /v1/sagas/*/resolve) act=saga.resolve ;;
    /v1/settlement-files/*/revalidate) act=file.revalidate ;;
    *) return 0 ;;
  esac
  tgt=$(sed -E 's#^/v1/(recon/breaks|transactions|sagas|settlement-files)/([^/]+)/.*#\2#' <<<"$path")
  a1=$(jq -r '.approver // empty' <<<"$json"); a2=$(jq -r '.approver2 // empty' <<<"$json")
  [[ -n "$a1" ]] && APPROVAL_ARGS+=(-H "X-MX-Approval: $(approval_jwt "$a1" "$role" "$act" "$tgt")")
  [[ -n "$a2" ]] && APPROVAL_ARGS+=(-H "X-MX-Approval-2: $(approval_jwt "$a2" "$role" "$act" "$tgt")")
  return 0
}
