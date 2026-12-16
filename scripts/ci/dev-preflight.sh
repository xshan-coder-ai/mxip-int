#!/usr/bin/env bash
# Pre-deploy checks for a cluster environment (deploy-dev; usable for QA/prod by hand). Fails fast, before Helm, with
# a message naming what the environment lacks. Reads nothing secret and prints no secret value.
#   NAMESPACES        default "mx-z1-dmz mx-z2-int mx-z3-core mx-ops mx-observability"
#   PULL_SECRET       default mx-registry (must exist in mx-z3-core, mx-z2-int, mx-ops); empty skips
#   SECRET_STORE      default vault-mxip (ClusterSecretStore, Ready); empty skips
#   APIM_URL          control plane URL for apictl env "dev" (APIM_ENV, default dev); empty skips
set -euo pipefail
NAMESPACES="${NAMESPACES:-mx-z1-dmz mx-z2-int mx-z3-core mx-ops mx-observability}"
PULL_SECRET="${PULL_SECRET-mx-registry}"
SECRET_STORE="${SECRET_STORE-vault-mxip}"
APIM_ENV="${APIM_ENV:-dev}"
fails=0
ok() { printf '  ok    %s\n' "$*"; }
bad() { printf '  FAIL  %s\n' "$*"; fails=$((fails+1)); }

echo "== preflight: $(kubectl config current-context 2>/dev/null || echo 'no kube context')"
kubectl version --request-timeout=10s >/dev/null 2>&1 && ok "cluster API reachable" || bad "cluster API not reachable (kubeconfig on the runner?)"
for ns in $NAMESPACES; do
  kubectl get namespace "$ns" >/dev/null 2>&1 && ok "namespace $ns" || bad "namespace $ns missing (handbook B.2)"
done
kubectl -n mx-z3-core get networkpolicy default-deny >/dev/null 2>&1 && ok "zone NetworkPolicies applied" \
  || bad "NetworkPolicies not applied (kubectl apply -f deploy/k8s/network-policies/)"
if [[ -n "$PULL_SECRET" ]]; then
  for ns in mx-z3-core mx-z2-int mx-ops; do
    t=$(kubectl -n "$ns" get secret "$PULL_SECRET" -o jsonpath='{.type}' 2>/dev/null || true)
    [[ "$t" == kubernetes.io/dockerconfigjson ]] && ok "pull secret $PULL_SECRET in $ns" \
      || bad "pull secret $PULL_SECRET in $ns missing or not dockerconfigjson (GHCR read token, from Vault)"
  done
fi
if [[ -n "$SECRET_STORE" ]]; then
  r=$(kubectl get clustersecretstore "$SECRET_STORE" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null || true)
  [[ "$r" == True ]] && ok "ClusterSecretStore $SECRET_STORE Ready" \
    || bad "ClusterSecretStore $SECRET_STORE not Ready ('${r:-absent}'): ESO installed and Vault reachable?"
fi
if [[ -n "${APIM_URL:-}" ]]; then
  apictl add env "$APIM_ENV" --apim "$APIM_URL" >/dev/null 2>&1 || true            # idempotent: exists is fine
  apictl get envs 2>/dev/null | grep -qw -- "$APIM_ENV" && ok "apictl env $APIM_ENV -> $APIM_URL" || bad "apictl env $APIM_ENV not configured"
fi
(( fails == 0 )) || { echo "preflight: $fails problem(s); nothing deployed"; exit 1; }
echo "preflight PASS"
