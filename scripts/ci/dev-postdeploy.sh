#!/usr/bin/env bash
# Post-deploy health for a cluster environment (deploy-dev; kind k8s-e2e runs the probe part):
#   1. every ExternalSecret in the zone namespaces is Ready, and the approvals key Secret (APPROVALS_SECRET, default
#      mx-approvals) holds issuer.pub.pem: without it every four-eyes action and operations read is refused
#   2. the mx-ops-probe CronJob, run now as a Job, finds MXTL's operations port open and its MI port closed
#   CHECK_EXTERNAL_SECRETS=0 skips 1 (clusters without ESO); OPS_NS (mx-ops), CRONJOB (mx-ops-probe).
# Prints no secret value.
set -euo pipefail
OPS_NS="${OPS_NS:-mx-ops}"; CRONJOB="${CRONJOB:-mx-ops-probe}"; APPROVALS_SECRET="${APPROVALS_SECRET:-mx-approvals}"
fails=0
ok() { printf '  ok    %s\n' "$*"; }
bad() { printf '  FAIL  %s\n' "$*"; fails=$((fails+1)); }

echo "== post-deploy checks"
if [[ "${CHECK_EXTERNAL_SECRETS:-1}" == 1 ]]; then
  for ns in mx-z3-core mx-z2-int; do
    while read -r name ready reason; do
      [[ -z "$name" ]] && continue
      [[ "$ready" == True ]] && ok "ExternalSecret $ns/$name Ready" || bad "ExternalSecret $ns/$name not Ready (${reason:-no status})"
    done < <(kubectl -n "$ns" get externalsecret -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.status.conditions[?(@.type=="Ready")].status}{" "}{.status.conditions[?(@.type=="Ready")].reason}{"\n"}{end}' 2>/dev/null)
  done
  kubectl -n mx-z3-core get externalsecret "$APPROVALS_SECRET" >/dev/null 2>&1 \
    || bad "ExternalSecret mx-z3-core/$APPROVALS_SECRET missing (mxtl.approvals.externalSecret.path unset?)"
  k=$(kubectl -n mx-z3-core get secret "$APPROVALS_SECRET" -o jsonpath='{.data.issuer\.pub\.pem}' 2>/dev/null || true)
  if [[ -n "$k" ]] && base64 -d <<<"$k" 2>/dev/null | grep -q 'BEGIN PUBLIC KEY'; then
    ok "Secret $APPROVALS_SECRET holds a public key (issuer.pub.pem)"
  else
    bad "Secret mx-z3-core/$APPROVALS_SECRET has no issuer.pub.pem public key (Vault mxip/approvals)"
  fi
fi
job="$CRONJOB-check-$(date +%s)"
if kubectl -n "$OPS_NS" get cronjob "$CRONJOB" >/dev/null 2>&1; then
  kubectl -n "$OPS_NS" create job "$job" --from="cronjob/$CRONJOB" >/dev/null
  if kubectl -n "$OPS_NS" wait --for=condition=complete "job/$job" --timeout=180s >/dev/null 2>&1; then
    out=$(kubectl -n "$OPS_NS" logs "job/$job" 2>&1 | tail -1)
    ok "CronJob $CRONJOB: $out"
  else
    bad "CronJob $CRONJOB failed: $(kubectl -n "$OPS_NS" logs "job/$job" 2>&1 | tail -2 | tr '\n' ' ')"
  fi
  kubectl -n "$OPS_NS" delete job "$job" --wait=false >/dev/null 2>&1 || true
else
  bad "CronJob $OPS_NS/$CRONJOB not installed (helm release mxip-ops with opsTools.cronJob.enabled=true)"
fi
(( fails == 0 )) || { echo "post-deploy: $fails problem(s)"; exit 1; }
echo "post-deploy PASS"
