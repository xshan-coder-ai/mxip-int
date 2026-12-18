#!/usr/bin/env bash
# Deploys a tested main commit to Dev (M30). One script for both routes:
#   - by hand, from any machine whose kube context and network already reach Dev (no GitHub runner needed);
#   - from the ci.yml deploy-dev job on the self-hosted mx-dev runner (digests passed in by the images job).
# Steps: resolve and (with cosign) verify the signed image digests -> preflight -> Helm (Z3, Z2, mx-ops) ->
# API import -> fresh partner token -> k6 smoke -> post-deploy checks. Secrets come from the environment or files,
# never from arguments, and are never printed.
#
# Images (one of):
#   SHA=<full main commit>          digests are resolved from ghcr.io/<repo>/<name>:<SHA> (needs docker buildx)
#   LEDGER_DIGEST, MIGRATIONS_DIGEST, MI_DIGEST, MXOPS_DIGEST, SIGNER_DIGEST   (sha256:...) set by CI
# Dev settings:
#   VALUES          default deploy/environments/values-dev.yaml
#   APIM_URL        Dev APIM control plane (apictl env "dev");  APIM_USER, APIM_PASSWORD
#   TOKEN_URL, API_URL                     partner token endpoint and partner API base URL
#   PARTNER_CLIENT_ID, PARTNER_CLIENT_SECRET, PARTNER_CERT_FILE, PARTNER_KEY_FILE
# Switches:
#   DRY_RUN=1       resolve digests and print the Helm and apictl commands; change nothing
#   SKIP=<list>     skip steps by name: verify preflight helm api token smoke postdeploy
#   REPO            default xshan-coder-ai/mxip-int
set -euo pipefail
cd "$(dirname "$0")/.."
REPO="${REPO:-xshan-coder-ai/mxip-int}"; REG="ghcr.io/$REPO"
VALUES="${VALUES:-deploy/environments/values-dev.yaml}"
SKIP=" ${SKIP:-} "; DRY="${DRY_RUN:-0}"
skip() { [[ "$SKIP" == *" $1 "* ]]; }
step() { printf '\n== %s  [%s]\n' "$*" "$(date -u +%H:%M:%S)"; }
run() { if [[ "$DRY" == 1 ]]; then printf '  + %s\n' "$*"; else "$@"; fi; }
die() { echo "dev-deploy: $*" >&2; exit 1; }

# --- 0. tools on this machine -------------------------------------------------------------------------------------
need=(jq curl kubectl helm); skip api || need+=(apictl); skip smoke || need+=(k6); [[ -n "${SHA:-}" ]] && need+=(docker)
missing=(); for t in "${need[@]}"; do command -v "$t" >/dev/null 2>&1 || missing+=("$t"); done
[[ ${#missing[@]} -eq 0 || "$DRY" == 1 ]] || die "missing tools: ${missing[*]} (handbook A.1/B.1 list versions)"

# --- 1. images: digests of the images CI built, scanned and signed -------------------------------------------------
declare -A D=([mxtl-ledger]="${LEDGER_DIGEST:-}" [mxtl-migrations]="${MIGRATIONS_DIGEST:-}" [mi]="${MI_DIGEST:-}"
              [mx-ops]="${MXOPS_DIGEST:-}" [webhook-signer]="${SIGNER_DIGEST:-}")
step "images"
for n in "${!D[@]}"; do
  if [[ -z "${D[$n]}" ]]; then
    [[ -n "${SHA:-}" ]] || die "set SHA=<main commit> or every *_DIGEST"
    D[$n]=$(docker buildx imagetools inspect "$REG/$n:$SHA" --format '{{json .Manifest}}' | jq -r .digest) \
      || die "cannot resolve $REG/$n:$SHA (logged in to ghcr.io? did the images job pass for that commit?)"
  fi
  [[ "${D[$n]}" =~ ^sha256:[0-9a-f]{64}$ ]] || die "bad digest for $n: ${D[$n]}"
  echo "  $n@${D[$n]}"
done
if ! skip verify; then
  if command -v cosign >/dev/null 2>&1; then
    for n in "${!D[@]}"; do
      cosign verify "$REG/$n@${D[$n]}" \
        --certificate-identity-regexp "^https://github.com/$REPO/\.github/workflows/ci\.yml@refs/heads/main$" \
        --certificate-oidc-issuer https://token.actions.githubusercontent.com >/dev/null \
        || die "signature check failed for $n (only images signed by ci.yml on main are deployed)"
      echo "  signed  $n"
    done
  else
    echo "  WARN cosign not installed: signatures not checked (install cosign, or SKIP=verify to silence)"
  fi
fi

# --- 2. preflight --------------------------------------------------------------------------------------------------
if ! skip preflight; then step "preflight"; run env APIM_URL="${APIM_URL:-}" scripts/ci/dev-preflight.sh; fi

# --- 3. Helm: Z3 then Z2, then mx-ops, images by digest ------------------------------------------------------------
if ! skip helm; then
  step "helm ($VALUES)"
  # One argument list per release, used for the render check AND the upgrade, so what is checked is what is deployed.
  CORE=(mxip-core deploy/helm/mxip -n mx-z3-core -f "$VALUES"
        --set mxtl.enabled=true --set webhookSigner.enabled=true
        --set "mxtl.image.digest=${D[mxtl-ledger]}" --set "mxtl.migrationsImage.digest=${D[mxtl-migrations]}"
        --set "webhookSigner.image.digest=${D[webhook-signer]}")
  INT=(mxip-int deploy/helm/mxip -n mx-z2-int -f "$VALUES" --set mi.enabled=true --set "mi.image.digest=${D[mi]}")
  OPS=(mxip-ops deploy/helm/mxip -n mx-ops -f "$VALUES"
       --set opsTools.enabled=true --set opsTools.cronJob.enabled=true --set "opsTools.image.digest=${D[mx-ops]}")
  # Render check (M37), dry run included: the same releases rendered offline (no cluster needed), then the chart rules
  # P-016 (mxtl-owner ExternalSecret is a lower-weight hook than the migration Job, Orphan) and the PDB allowing a drain.
  command -v helm >/dev/null 2>&1 && command -v python3 >/dev/null 2>&1 && python3 -c 'import yaml' 2>/dev/null \
    || die "the render check needs helm, python3 and PyYAML on this machine (also with DRY_RUN=1)"
  R="$(mktemp -d)"; trap 'rm -rf "$R"' EXIT
  helm template "${CORE[@]}" > "$R/core.yaml" || die "chart does not render for mxip-core with $VALUES"
  helm template "${INT[@]}" > "$R/int.yaml" || die "chart does not render for mxip-int with $VALUES"
  helm template "${OPS[@]}" > "$R/ops.yaml" || die "chart does not render for mxip-ops with $VALUES"
  python3 tests/ci/check_chart_render.py "$R/core.yaml" --show || die "render check failed for mxip-core (see above)"
  run helm upgrade --install "${CORE[@]}" --atomic --timeout 10m
  run helm upgrade --install "${INT[@]}" --atomic --timeout 10m
  run helm upgrade --install "${OPS[@]}" --atomic --timeout 5m
fi

# --- 4. API import ------------------------------------------------------------------------------------------------
if ! skip api; then
  step "API import (apictl env dev)"
  if [[ "$DRY" == 1 ]]; then
    echo "  + apictl login dev -k --username \$APIM_USER --password-stdin"
    echo "  + apictl import api -f apim/payments-api -e dev --params apim/payments-api/Params/api_params.yaml --update --rotate-revision -k  (5 tries)"
    echo "  + apictl change-status api -a Publish -n PaymentsAPI -v v1 -e dev -k  (until published)"
  else
    : "${APIM_USER:?APIM_USER is required}" "${APIM_PASSWORD:?APIM_PASSWORD is required}"
    printf '%s' "$APIM_PASSWORD" | apictl login dev -k --username "$APIM_USER" --password-stdin
    # Same retries as k8s-e2e (M35): the revision race and the Publisher's asynchronous indexing.
    source scripts/ci/apictl-retry.sh
    apim_import apim/payments-api dev apim/payments-api/Params/api_params.yaml || die "API import failed"
    apim_publish PaymentsAPI v1 dev || die "API publish failed"
  fi
fi

# --- 5. token and 6. smoke ----------------------------------------------------------------------------------------
if ! skip token; then
  step "partner token"
  if [[ "$DRY" == 1 ]]; then echo "  + scripts/ci/partner-token.sh  (TOKEN_URL=${TOKEN_URL:-unset})"
  else
    TOKEN=$(scripts/ci/partner-token.sh); export TOKEN
    echo "  token minted (${#TOKEN} characters, not printed)"
  fi
fi
if ! skip smoke; then
  step "smoke (k6, partner mTLS)"
  run k6 run tests/k6/payments-smoke.js -e "BASE_URL=${API_URL:-}" \
    -e "CLIENT_CERT=${PARTNER_CERT_FILE:-}" -e "CLIENT_KEY=${PARTNER_KEY_FILE:-}"   # TOKEN from the environment
fi
unset TOKEN || true

# --- 7. post-deploy -----------------------------------------------------------------------------------------------
if ! skip postdeploy; then step "post-deploy"; run scripts/ci/dev-postdeploy.sh; fi
step "dev-deploy $([[ "$DRY" == 1 ]] && echo 'DRY RUN done (nothing changed)' || echo PASS)"
