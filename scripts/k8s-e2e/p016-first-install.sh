#!/usr/bin/env bash
# P-016 (M37): a FIRST install of the mxip chart with ExternalSecrets on gets the migration Job's Secret mxtl-owner
# from the chart itself (the mxtl-owner ExternalSecret is a pre-install/pre-upgrade hook with weight -5, the Job 0),
# not from a Secret made by hand. Before P-016 the ExternalSecret was a normal resource, which Helm creates only after
# the pre-install hooks: the Job waited for a Secret that could not exist yet and the install failed on its timeout.
#   F1 fresh install in a throwaway namespace: no mxtl-owner beforehand; the Job migrates a stub ledger database
#      with the password ESO wrote; the Secret has no owner (creationPolicy Orphan)
#   F2 upgrade: the hook ExternalSecret is recreated (before-hook-creation), the Secret survives unchanged, the Job runs
# ESO runs with its Fake provider (no Vault). Needs a kind cluster with mxip/mxtl-migrations:dev and mxip/mxtl-ledger:dev
# imported (scripts/k8s-e2e/run.sh step 1), kubectl, helm, jq, openssl. Called by run.sh (step 4b); runs alone too.
# Leaves nothing behind: the namespace, the store and ESO are removed at the end.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
NS="${P016_NS:-mx-p016}"
REL=p016
ESO_NS=external-secrets
ESO_VERSION="${ESO_CHART_VERSION:-}"        # empty: the chart repository's latest (must serve external-secrets.io/v1)
PW="p016-owner-$(openssl rand -hex 8)"      # dev-only, per run
log() { printf '\n== %s  [%s]\n' "$*" "$(date +%T)"; }
fail() {
  echo "P-016 CHECK FAILED: $*" >&2
  kubectl -n "$NS" get pods,jobs,externalsecrets,secrets -o wide 2>&1 || true
  kubectl -n "$NS" describe pods -l app=mxtl-migrate 2>&1 | tail -40 || true
  kubectl -n "$NS" logs -l app=mxtl-migrate --tail=60 2>&1 || true
  kubectl -n "$NS" get externalsecret mxtl-owner -o yaml 2>&1 | tail -30 || true
  exit 1
}
chart() {  # install|upgrade
  helm "$1" "$REL" "$ROOT/deploy/helm/mxip" -n "$NS" -f "$ROOT/tests/k8s/values-mxip.kind.yaml" \
    --set global.externalSecrets=true --set mxtl.enabled=true --set mxtl.replicas=0 \
    --set mxtl.externalSecret.storeRef=p016-fake \
    --set mxtl.externalSecret.ownerPath=mxip/p016/owner --set mxtl.externalSecret.appPath=mxip/p016/app \
    --set mxtl.db.url="jdbc:postgresql://p016-pg.$NS.svc:5432/mxtl" --timeout 5m
}
psql_stub() { kubectl -n "$NS" exec p016-pg -- psql -h 127.0.0.1 -U mxtl_owner -d mxtl -Atc "$1"; }

log "P-016.0 External Secrets Operator with the Fake provider"
helm repo add external-secrets https://charts.external-secrets.io >/dev/null 2>&1 || true
helm repo update external-secrets >/dev/null
helm upgrade --install external-secrets external-secrets/external-secrets -n "$ESO_NS" --create-namespace \
  ${ESO_VERSION:+--version "$ESO_VERSION"} --set installCRDs=true --wait --timeout 5m >/dev/null
kubectl wait --for=condition=Established crd/externalsecrets.external-secrets.io crd/clustersecretstores.external-secrets.io --timeout=120s >/dev/null
kubectl get crd externalsecrets.external-secrets.io -o json | jq -e '[.spec.versions[] | select(.served) | .name] | index("v1")' >/dev/null \
  || fail "this ESO does not serve external-secrets.io/v1, the chart's API: set ESO_CHART_VERSION"
store() {
  kubectl apply -f - <<YAML
apiVersion: external-secrets.io/v1
kind: ClusterSecretStore
metadata: { name: p016-fake }
spec:
  provider:
    fake:
      data:
        - { key: mxip/p016/owner, value: '{"db_owner_password":"$PW"}' }
        - { key: mxip/p016/app, value: '{"db_password":"p016-app","rabbit_password":"p016-rabbit"}' }
YAML
}
for i in $(seq 1 20); do store >/dev/null 2>&1 && break; sleep 3; done   # ESO's admission webhook needs a moment
store >/dev/null

log "P-016.1 throwaway namespace $NS with a stub ledger database (owner role + mxtl_app, as deploy/compose)"
kubectl create namespace "$NS" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl -n "$NS" create configmap p016-pg-init --from-file=01-init.sql="$ROOT/deploy/compose/postgres/init.sql" \
  --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl -n "$NS" apply -f - >/dev/null <<YAML
apiVersion: v1
kind: Pod
metadata: { name: p016-pg, labels: { app: p016-pg } }
spec:
  containers:
    - name: postgres
      image: postgres:18-alpine
      env:
        - { name: POSTGRES_DB, value: mxtl }
        - { name: POSTGRES_USER, value: mxtl_owner }
        - { name: POSTGRES_PASSWORD, value: "$PW" }
      # TCP, not the socket: during initdb the server listens on the socket only and then restarts
      readinessProbe: { exec: { command: [pg_isready, -h, 127.0.0.1, -U, mxtl_owner, -d, mxtl] }, periodSeconds: 2 }
      volumeMounts: [ { name: init, mountPath: /docker-entrypoint-initdb.d } ]
  volumes: [ { name: init, configMap: { name: p016-pg-init } } ]
---
apiVersion: v1
kind: Service
metadata: { name: p016-pg }
spec: { selector: { app: p016-pg }, ports: [ { port: 5432 } ] }
YAML
kubectl -n "$NS" wait --for=condition=Ready pod/p016-pg --timeout=180s >/dev/null || fail "stub database not ready"
if kubectl -n "$NS" get secret mxtl-owner >/dev/null 2>&1; then fail "mxtl-owner exists before the install: the check would prove nothing"; fi

log "P-016.F1 first install: the chart's hook ExternalSecret must create mxtl-owner before the migration Job needs it"
chart install || fail "first install failed (before P-016 this timed out waiting for mxtl-owner)"
[[ "$(helm status "$REL" -n "$NS" -o json | jq -r .info.status)" == deployed ]] || fail "release not deployed"
kubectl -n "$NS" get externalsecret mxtl-owner -o json \
  | jq -e '.metadata.annotations["helm.sh/hook"] | contains("pre-install")' >/dev/null || fail "mxtl-owner ExternalSecret is not a hook"
SEC=$(kubectl -n "$NS" get secret mxtl-owner -o json)
[[ "$(jq -r '.data.db_owner_password' <<<"$SEC" | base64 -d)" == "$PW" ]] || fail "mxtl-owner does not hold the store's password"
jq -e '(.metadata.ownerReferences // []) | length == 0' <<<"$SEC" >/dev/null || fail "mxtl-owner is owned (creationPolicy must be Orphan)"
SEC_UID=$(jq -r .metadata.uid <<<"$SEC")
WANT=$(find "$ROOT/services/mxtl-ledger/src/main/resources/db/migration" -name 'V*__*.sql' | wc -l | tr -d ' ')
GOT=$(psql_stub "SELECT count(*) FROM flyway_schema_history WHERE success AND version IS NOT NULL")
[[ "$GOT" == "$WANT" ]] || fail "migration Job applied $GOT of $WANT migrations"
echo "  fresh install deployed; mxtl-owner written by ESO (no owner); $GOT/$WANT migrations applied as mxtl_owner"

log "P-016.F2 upgrade: hook recreated, Secret kept, Job runs again"
ES_UID=$(kubectl -n "$NS" get externalsecret mxtl-owner -o jsonpath='{.metadata.uid}')
chart upgrade || fail "upgrade failed"
[[ "$(kubectl -n "$NS" get externalsecret mxtl-owner -o jsonpath='{.metadata.uid}')" != "$ES_UID" ]] \
  || fail "the hook ExternalSecret was not recreated (before-hook-creation)"
[[ "$(kubectl -n "$NS" get secret mxtl-owner -o jsonpath='{.metadata.uid}')" == "$SEC_UID" ]] \
  || fail "mxtl-owner was replaced during the upgrade (an owned Secret is garbage-collected with its ExternalSecret)"
[[ "$(helm status "$REL" -n "$NS" -o json | jq -r '.info.status + " " + (.version|tostring)')" == "deployed 2" ]] || fail "upgrade not deployed"
echo "  upgrade deployed; ExternalSecret recreated, Secret $SEC_UID kept"

log "P-016 cleanup"
helm uninstall "$REL" -n "$NS" >/dev/null || true
kubectl delete namespace "$NS" --wait=false >/dev/null || true
kubectl delete clustersecretstore p016-fake >/dev/null || true
helm uninstall external-secrets -n "$ESO_NS" >/dev/null || true
echo "P-016 first-install check PASSED"
