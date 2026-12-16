#!/usr/bin/env bash
# Dev-only operator and approver tokens for the compose cases (CH-47 TM47-03/04, G-02). Sourced by the case scripts.
# The signing key is generated per run by run.sh (.e2e/approvals); production approvers get tokens from the
# operations identity provider and MXTL only ever holds the public key (Vault via ESO).
APPROVAL_DIR="${APPROVAL_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/deploy/compose/.e2e/approvals}"
APPROVAL_ISSUER="${APPROVAL_ISSUER:-mx-ops-idp}"

_b64url() { openssl base64 -A | tr '+/' '-_' | tr -d '='; }

# approval_jwt sub role action target [exp_offset_s=300] [key=issuer] [iat_offset_s=0] [jti] [use=approval]
approval_jwt() {
  local sub="$1" role="$2" act="$3" tgt="$4" expo="${5:-300}" key="${6:-$APPROVAL_DIR/issuer.key.pem}" iato="${7:-0}"
  local jti="${8:-$(openssl rand -hex 16)}" use="${9:-approval}" now; now=$(date +%s)
  local h p
  h=$(printf '{"alg":"RS256","typ":"JWT"}' | _b64url)
  p=$(jq -cn --arg iss "$APPROVAL_ISSUER" --arg sub "$sub" --arg role "$role" --arg act "$act" --arg tgt "$tgt" \
        --arg jti "$jti" --arg use "$use" --argjson iat $((now + iato)) --argjson exp $((now + iato + expo)) \
        '{iss:$iss,aud:"mxtl-approvals",sub:$sub,roles:[$role],act:$act,tgt:$tgt,jti:$jti,use:$use,iat:$iat,exp:$exp}' | _b64url)
  printf '%s.%s.%s' "$h" "$p" "$(printf '%s.%s' "$h" "$p" | openssl dgst -sha256 -sign "$key" -binary | _b64url)"
}

# operator_jwt sub action target: the operator's own token (M9; use=operator, role ops-operator)
operator_jwt() { approval_jwt "$1" ops-operator "$2" "$3" 300 "$APPROVAL_DIR/issuer.key.pem" 0 "" operator; }

# read_jwt [sub] [exp_offset_s=600] [role=ops-viewer] [use=read]: a read token for the operations GETs (P-015, M25):
# reusable until it expires, not bound to an action or a target.
read_jwt() { approval_jwt "${1:-ops.viewer}" "${3:-ops-viewer}" "" "" "${2:-600}" "$APPROVAL_DIR/issuer.key.pem" 0 "" "${4:-read}"; }
# RH: the header line for a read token (curl -H "$(RH)")
RH() { printf 'X-MX-Operator: %s' "$(read_jwt)"; }

# approval_args path json: sets APPROVAL_ARGS (curl -H ...) for an approval endpoint, minting a token whose subject
# is the body's "approver" (and "approver2"); other paths, or no approver in the body, get no header.
approval_args() {
  APPROVAL_ARGS=()
  local path="$1" json="$2" act="" tgt="" role="ops-approver" a1 a2 opact="" op
  case "$path" in
    /v1/recon/breaks/*/acknowledge) opact=break.acknowledge ;;
    /v1/recon/breaks/*/bank-query) opact=break.bank-query ;;
    /v1/recon/breaks/*/bank-answer) opact=break.bank-answer ;;
    /v1/recon/breaks/*/propose) opact=break.propose ;;
    /v1/recon/breaks/*/write-off) opact=break.write-off-propose ;;
    /v1/transactions/*/reversal-*|/v1/sagas/*/refund-release|/v1/sagas/*/resolve|/v1/settlement-files/*/revalidate) opact=x ;;
    /v1/dr/lost-window|/v1/dr/lost-window/*/present|/v1/dr/lost-window/*/absent|/v1/dr/lost-window/*/recreate) opact=x ;;
    /v1/dr/site/*) opact=x ;;
    /v1/webhooks/*/redeliver|/v1/cpr/windows|/v1/cpr/windows/*/cancel|/v1/cpr/windows/*/shorten) opact=x ;;
  esac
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
    /v1/dr/lost-window) act=dr.register ;;
    /v1/dr/lost-window/*/present) act=dr.present ;;
    /v1/dr/lost-window/*/absent) act=dr.absent ;;
    /v1/dr/lost-window/*/recreate) act=dr.recreate ;;
    /v1/dr/site/declare) act=dr.declare ;;
    /v1/dr/site/epoch) act=dr.epoch ;;
    /v1/dr/site/full-mode) act=dr.full-mode ;;
    /v1/dr/site/resume) act=dr.resume ;;
    /v1/webhooks/*/redeliver) act=webhook.redeliver ;;
    /v1/cpr/windows|/v1/cpr/windows/*/cancel|/v1/cpr/windows/*/shorten) act=cpr.window ;;
    *) [[ -z "$opact" ]] && return 0 ;;
  esac
  tgt=$(sed -E 's#^/v1/(recon/breaks|transactions|sagas|settlement-files|dr/lost-window|webhooks|cpr/windows)/([^/]+)/.*#\2#' <<<"$path")
  [[ "$path" == /v1/cpr/windows ]] && tgt=calendar
  [[ "$path" == /v1/dr/lost-window || "$path" == /v1/dr/site/* ]] && tgt=$(jq -r '.declaration_id' <<<"$json")
  [[ "$opact" == x ]] && opact="$act"
  op=$(jq -r '.operator // .actor // empty' <<<"$json")
  [[ -n "$opact" && -n "$op" ]] && APPROVAL_ARGS+=(-H "X-MX-Operator: $(operator_jwt "$op" "$opact" "$tgt")")
  [[ -z "$act" ]] && return 0
  a1=$(jq -r '.approver // empty' <<<"$json"); a2=$(jq -r '.approver2 // empty' <<<"$json")
  [[ -n "$a1" ]] && APPROVAL_ARGS+=(-H "X-MX-Approval: $(approval_jwt "$a1" "$role" "$act" "$tgt")")
  [[ -n "$a2" ]] && APPROVAL_ARGS+=(-H "X-MX-Approval-2: $(approval_jwt "$a2" "$role" "$act" "$tgt")")
  return 0
}
