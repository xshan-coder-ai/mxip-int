#!/usr/bin/env bash
# M4 "APIM on Kubernetes": kind cluster with the official wso2/helm-apim Pattern 3 charts (ACP, TM, Universal
# Gateway) on PostgreSQL, the mxip chart (MXTL, MI, signer), zone NetworkPolicies, the Payments API imported
# with its REAL scopes and mutual-SSL settings, k6 smoke with a scoped, certificate-bound partner token, and
# negative tests (no client cert -> 401, token without scope -> 403, Z1 cannot reach the ledger).
#
# Prereqs: docker, kind, kubectl, helm, curl, jq, openssl, python3 + PyYAML, apictl; images built:
#   mxip/mxtl-ledger:dev mxip/mxtl-migrations:dev mxip/mi:dev mxip/webhook-signer:dev
# Everything secret here is generated per run or a GA-image default, and labelled dev-only.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
K8S="$ROOT/tests/k8s"
OUT="${OUT:-$ROOT/.k8s-e2e}"; rm -rf "$OUT"; mkdir -p "$OUT/certs"
CLUSTER="${CLUSTER:-mxip}"
HELM_APIM_REF="${HELM_APIM_REF:-gateway-4.7.0-5}"     # tags control-plane-/traffic-manager-/gateway-4.7.0-5 share one commit line
ACP_BASE="${ACP_BASE:-wso2/wso2am-acp:4.7.0}"
PG_JAR_VERSION="${PG_JAR_VERSION:-42.7.8}"
log() { printf '\n== %s  [%s]\n' "$*" "$(date +%T)"; }
Z1=mx-z1-dmz; Z2=mx-z2-int; Z3=mx-z3-core; ZP=mx-partners; ZO=mx-ops
PF_PIDS=()
cleanup() { for p in "${PF_PIDS[@]:-}"; do kill "$p" 2>/dev/null || true; done; }
trap cleanup EXIT

diagnose() {
  log "DIAGNOSTICS"
  kubectl get pods -A -o wide || true
  kubectl get events -A --sort-by=.lastTimestamp | tail -60 || true
  for ns in $Z1 $Z2 $Z3; do
    for p in $(kubectl -n "$ns" get pods -o name 2>/dev/null); do
      echo "--- $ns $p"; kubectl -n "$ns" logs "$p" --all-containers --tail=120 2>&1 | grep -viE 'DEBUG' | tail -60 || true
    done
  done
}
trap 'rc=$?; [[ $rc -ne 0 ]] && diagnose; cleanup; exit $rc' EXIT

# ---------------------------------------------------------------------------------------------------------
log "0. Cluster"
if ! kind get clusters 2>/dev/null | grep -qx "$CLUSTER"; then
  kind create cluster --name "$CLUSTER" --config "$K8S/kind-config.yaml" --wait 120s
fi
kubectl cluster-info >/dev/null

log "1. Images: ACP = GA + PostgreSQL driver; locally built images imported into the kind node"
# Public images (TM, gateway, postgres, rabbitmq, python, nginx, curl) are pulled by the node itself.
docker image inspect "$ACP_BASE" >/dev/null 2>&1 || docker pull -q "$ACP_BASE" >/dev/null
ACP_HOME="$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$ACP_BASE" | sed -n 's/^WSO2_SERVER_HOME=//p')"
[[ -n "$ACP_HOME" ]] || { echo "WSO2_SERVER_HOME not set in $ACP_BASE" >&2; exit 1; }
JAR="$ROOT/integration/build/lib/postgresql-$PG_JAR_VERSION.jar"
[[ -f "$JAR" ]] || { mkdir -p "$(dirname "$JAR")"; curl -sSfL -o "$JAR" \
  "https://repo1.maven.org/maven2/org/postgresql/postgresql/$PG_JAR_VERSION/postgresql-$PG_JAR_VERSION.jar"; }
mkdir -p "$OUT/acp-image"; cp "$JAR" "$OUT/acp-image/postgresql.jar"
docker build -q -t mxip/wso2am-acp:4.7.0-pg -f "$K8S/apim-acp.Dockerfile" \
  --build-arg BASE="$ACP_BASE" --build-arg APIM_HOME="$ACP_HOME" "$OUT/acp-image" >/dev/null
# Not `kind load docker-image`: it imports --all-platforms, which fails for images whose other-platform
# content is absent locally (containerd image store). Import the host platform only.
kload() {
  local i; for i in "$@"; do
    docker save "$i" | docker exec -i "$CLUSTER-control-plane" ctr --namespace=k8s.io images import --digests --snapshotter=overlayfs - >/dev/null \
      || { echo "image import failed: $i" >&2; return 1; }
    echo "imported $i"
  done
}
kload mxip/wso2am-acp:4.7.0-pg mxip/mxtl-ledger:dev mxip/mxtl-migrations:dev mxip/mi:dev mxip/webhook-signer:dev mxip/mx-ops:dev

log "2. Namespaces, NetworkPolicies first (everything below starts under default-deny)"
kubectl apply -f "$K8S/namespaces.yaml"
kubectl apply -f "$ROOT/deploy/k8s/network-policies/"
kubectl apply -f "$K8S/network-policies-lab.yaml"
# the deploy-dev preflight (kind: no pull secret, no ESO, no apictl env yet)
NAMESPACES="$Z1 $Z2 $Z3 $ZO" PULL_SECRET="" SECRET_STORE="" "$ROOT/scripts/ci/dev-preflight.sh"

log "3. Secrets (dev-only, generated per run) and config"
ENC_KEY="$(openssl rand -hex 32)"; APIM_DB_PW="$(openssl rand -hex 12)"
for ns in $Z1 $Z2 $Z3; do
  kubectl -n "$ns" create secret generic apim-secrets --dry-run=client -o yaml \
    --from-literal=adminPassword=admin \
    --from-literal=apimDBPassword="$APIM_DB_PW" --from-literal=sharedDBPassword="$APIM_DB_PW" \
    --from-literal=encryptionKey="$ENC_KEY" | kubectl apply --server-side --force-conflicts -f -
done
# Keystores: the GA image's own (alias wso2carbon); the gateway signs the backend JWT with it.
docker run --rm --user 0 --entrypoint sh -v "$OUT:/out" "$ACP_BASE" -c \
  "cp $ACP_HOME/repository/resources/security/wso2carbon.jks $ACP_HOME/repository/resources/security/client-truststore.jks /out/ \
   && \"\${JAVA_HOME:-/opt/java/openjdk}/bin/keytool\" -exportcert -rfc -alias wso2carbon -storepass wso2carbon \
      -keystore $ACP_HOME/repository/resources/security/wso2carbon.jks > /out/gateway-jwt.pem; chmod a+r /out/*.jks /out/*.pem"
grep -q 'BEGIN CERTIFICATE' "$OUT/gateway-jwt.pem"
# Lab CA and MI's 8253 server certificate; the APIM truststore gets the CA (gateway -> MI hostname-verified HTTPS).
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=mxip-lab-ca" -addext "basicConstraints=critical,CA:TRUE" \
  -addext "keyUsage=critical,keyCertSign,cRLSign" -keyout "$OUT/certs/lab-ca.key" -out "$OUT/certs/lab-ca.pem" 2>/dev/null
openssl req -newkey rsa:2048 -nodes -subj "/CN=mi.mx-z2-int.svc" -keyout "$OUT/certs/mi.key" -out "$OUT/certs/mi.csr" 2>/dev/null
printf 'subjectAltName=DNS:mi.mx-z2-int.svc,DNS:mi.mx-z2-int.svc.cluster.local,DNS:mi\nextendedKeyUsage=serverAuth\nkeyUsage=critical,digitalSignature,keyEncipherment\n' > "$OUT/certs/mi.ext"
openssl x509 -req -in "$OUT/certs/mi.csr" -CA "$OUT/certs/lab-ca.pem" -CAkey "$OUT/certs/lab-ca.key" -CAcreateserial -days 2 \
  -extfile "$OUT/certs/mi.ext" -out "$OUT/certs/mi.crt" 2>/dev/null
openssl pkcs12 -export -in "$OUT/certs/mi.crt" -inkey "$OUT/certs/mi.key" -certfile "$OUT/certs/lab-ca.pem" -name mi-listener \
  -passout pass:dev-mi-tls -out "$OUT/certs/mi-listener.p12"
find "$OUT/certs" -user "$(id -u)" -type f -exec chmod a+r {} +
# Gateway TLS key (lab-CA signed; server cert on 8243 and client cert towards MI's mTLS listener).
openssl req -newkey rsa:2048 -nodes -subj "/CN=apim-gw-wso2am-universal-gw-service.mx-z1-dmz.svc" -keyout "$OUT/certs/gw.key" -out "$OUT/certs/gw.csr" 2>/dev/null
printf 'subjectAltName=DNS:apim-gw-wso2am-universal-gw-service.mx-z1-dmz.svc,DNS:localhost\nextendedKeyUsage=serverAuth,clientAuth\nkeyUsage=critical,digitalSignature,keyEncipherment\n' > "$OUT/certs/gw.ext"
openssl x509 -req -in "$OUT/certs/gw.csr" -CA "$OUT/certs/lab-ca.pem" -CAkey "$OUT/certs/lab-ca.key" -CAcreateserial -days 2 \
  -extfile "$OUT/certs/gw.ext" -out "$OUT/certs/gw.crt" 2>/dev/null
openssl pkcs12 -export -in "$OUT/certs/gw.crt" -inkey "$OUT/certs/gw.key" -certfile "$OUT/certs/lab-ca.pem" -name gateway-tls \
  -passout pass:dev-gw-tls -out "$OUT/certs/gw.p12"
find "$OUT/certs" -user "$(id -u)" -type f -exec chmod a+r {} +
docker run --rm --user 0 --entrypoint sh -v "$OUT:/out" "$ACP_BASE" -c '
  KT="${JAVA_HOME:-/opt/java/openjdk}/bin/keytool"
  "$KT" -importkeystore -noprompt -srckeystore /out/certs/gw.p12 -srcstoretype PKCS12 -srcstorepass dev-gw-tls \
    -destkeystore /out/gateway-tls.jks -deststoretype JKS -deststorepass dev-gw-tls -destkeypass dev-gw-tls -alias gateway-tls
  "$KT" -importcert -noprompt -alias mxip-lab-ca -file /out/certs/lab-ca.pem -storetype PKCS12 \
    -keystore /out/certs/mi-listener-trust.p12 -storepass dev-mi-tls
  chmod a+r /out/gateway-tls.jks /out/certs/mi-listener-trust.p12'
kubectl -n $Z2 create secret generic mi-listener-tls --from-file=mi-listener.p12="$OUT/certs/mi-listener.p12" \
  --from-file=mi-listener-trust.p12="$OUT/certs/mi-listener-trust.p12" --dry-run=client -o yaml \
  | kubectl apply --server-side --force-conflicts -f -
docker run --rm --user 0 --entrypoint sh -v "$OUT:/out" "$ACP_BASE" -c \
  "\"\${JAVA_HOME:-/opt/java/openjdk}/bin/keytool\" -importcert -noprompt -alias mxip-lab-ca -file /out/certs/lab-ca.pem \
     -keystore /out/client-truststore.jks -storepass wso2carbon && chmod a+r /out/client-truststore.jks"
for ns in $Z2 $Z3; do
  kubectl -n "$ns" create secret generic apim-keystore-secret --dry-run=client -o yaml \
    --from-file=wso2carbon.jks="$OUT/wso2carbon.jks" --from-file=client-truststore.jks="$OUT/client-truststore.jks" | kubectl apply --server-side --force-conflicts -f -
done
kubectl -n $Z1 create secret generic apim-keystore-secret --dry-run=client -o yaml \
  --from-file=wso2carbon.jks="$OUT/wso2carbon.jks" --from-file=client-truststore.jks="$OUT/client-truststore.jks" \
  --from-file=gateway-tls.jks="$OUT/gateway-tls.jks" | kubectl apply --server-side --force-conflicts -f -
kubectl -n $Z2 create secret generic mi-gateway-jwt-cert --from-file=tls.crt="$OUT/gateway-jwt.pem" --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -
kubectl -n $Z3 create secret generic mxtl-owner --from-literal=db_owner_password=dev-owner-pw --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -
kubectl -n $Z3 create secret generic mxtl-app --from-literal=db_password=dev-app-pw --from-literal=rabbit_password=dev-relay-pw --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -
WEBHOOK_KEY="$(openssl rand -hex 32)"
kubectl -n $Z3 create secret generic webhook-keys --from-literal=WEBHOOK_KEYS_DEFAULT="$WEBHOOK_KEY" --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -
kubectl -n $ZP create secret generic orbitpay-webhook-key --from-literal=key="$WEBHOOK_KEY" --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -
kubectl -n $Z2 create secret generic mi-secrets --from-literal=rabbit_password=dev-mi-pw --from-literal=keystore_password=wso2carbon \
  --from-literal=truststore_password=wso2carbon --from-literal=coord_db_password=unused --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -
kubectl -n $Z2 create configmap mi-toml --from-file=deployment.toml="$K8S/mi-deployment.toml" --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -
# CPR WS-Security (M16): dev-only signing key and certificate, per run (production: Vault via ESO).
mkdir -p "$OUT/cpr-wssec"
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=mx-cpr-signing-k8s" \
  -keyout "$OUT/cpr-wssec/signing-key.pem" -out "$OUT/cpr-wssec/signing-cert.pem" 2>/dev/null
kubectl -n $Z2 create secret generic mi-cpr-wssec --from-file=signing-key.pem="$OUT/cpr-wssec/signing-key.pem" \
  --from-file=signing-cert.pem="$OUT/cpr-wssec/signing-cert.pem" --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -
# NGB settlement SFTP (M5/M6): dev-only client key for MI, NGB's host key pinned in MI's known_hosts.
mkdir -p "$OUT/sftp"
ssh-keygen -q -t ed25519 -N '' -C mx-settlement-k8s -f "$OUT/sftp/id_ed25519"
ssh-keygen -q -t ed25519 -N '' -C ngb-sftp-k8s -f "$OUT/sftp/ssh_host_ed25519_key"
printf 'ngb-sftp.mx-partners.svc %s\n' "$(cut -d' ' -f1,2 "$OUT/sftp/ssh_host_ed25519_key.pub")" > "$OUT/sftp/known_hosts"
kubectl -n $ZP create secret generic ngb-sftp-keys --from-file=id_ed25519.pub="$OUT/sftp/id_ed25519.pub" \
  --from-file=ssh_host_ed25519_key="$OUT/sftp/ssh_host_ed25519_key" --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -
kubectl -n $Z2 create secret generic mi-ngb-sftp-key --from-file=id_ed25519="$OUT/sftp/id_ed25519" --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -
kubectl -n $Z2 create configmap mi-ngb-known-hosts --from-file=known_hosts="$OUT/sftp/known_hosts" --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -

# Edge server cert and the partner (Orbit Pay) client cert; the partner cert is self-signed and is its own CA.
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=api.mx.example" -addext "subjectAltName=DNS:localhost,DNS:api.mx.example" \
  -keyout "$OUT/certs/edge.key" -out "$OUT/certs/edge.crt" 2>/dev/null
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=orbit-pay-client/O=Orbit Pay" \
  -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,digitalSignature,keyCertSign" \
  -addext "extendedKeyUsage=clientAuth" -keyout "$OUT/certs/orbit-pay-client.key" -out "$OUT/certs/orbit-pay-client.pem" 2>/dev/null
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=intruder" -addext "extendedKeyUsage=clientAuth" \
  -keyout "$OUT/certs/intruder.key" -out "$OUT/certs/intruder.pem" 2>/dev/null
kubectl -n $Z1 create secret tls mx-edge-tls --cert="$OUT/certs/edge.crt" --key="$OUT/certs/edge.key" --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -
kubectl -n $Z1 create secret generic mx-partner-ca --from-file=ca.pem="$OUT/certs/orbit-pay-client.pem" --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -
find "$OUT/certs" -user "$(id -u)" -type f -exec chmod a+r {} +

# Data stores and partner mocks
kubectl -n $Z3 create configmap pg-ledger-init --from-file=01-init.sql="$ROOT/deploy/compose/postgres/init.sql" --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -
docker run --rm --user 0 --entrypoint sh -v "$OUT:/out" "$ACP_BASE" -c \
  "cp $ACP_HOME/dbscripts/apimgt/postgresql.sql /out/apimgt-postgresql.sql && cp $ACP_HOME/dbscripts/postgresql.sql /out/shared-postgresql.sql && chmod a+r /out/*.sql"
SZ=$(( $(stat -c %s "$OUT/apimgt-postgresql.sql") + $(stat -c %s "$OUT/shared-postgresql.sql") ))
(( SZ < 1000000 )) || { echo "APIM dbscripts ($SZ bytes) exceed the ConfigMap limit" >&2; exit 1; }
kubectl -n $Z3 create configmap apim-dbscripts --from-file="$OUT/apimgt-postgresql.sql" --from-file="$OUT/shared-postgresql.sql" --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -
cat > "$OUT/01-apim.sh" <<'SH'
#!/bin/sh
set -e
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres -c 'CREATE DATABASE apim_db' -c 'CREATE DATABASE shared_db'
psql -v ON_ERROR_STOP=1 -q -U "$POSTGRES_USER" -d apim_db -f /apim-dbscripts/apimgt-postgresql.sql
psql -v ON_ERROR_STOP=1 -q -U "$POSTGRES_USER" -d shared_db -f /apim-dbscripts/shared-postgresql.sql
SH
kubectl -n $Z3 create configmap pg-apim-init --from-file=01-apim.sh="$OUT/01-apim.sh" --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -
printf 'load_definitions = /etc/rabbitmq/definitions.json\nloopback_users = none\ndefault_vhost = mx\nlisteners.tcp.default = 5671\n' > "$OUT/rabbitmq.conf"
kubectl -n $Z3 create configmap rabbitmq-conf --from-file=rabbitmq.conf="$OUT/rabbitmq.conf" \
  --from-file=definitions.json="$ROOT/deploy/compose/rabbitmq/definitions.json" --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -
# Dev-only Erlang cookie, generated per run (M35: deterministic, in place before the broker and its probe start).
kubectl -n $Z3 create secret generic rabbitmq-erlang-cookie --from-literal=value="$(openssl rand -hex 24)" \
  --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -
kubectl -n $ZP create configmap partner-mocks --from-file="$ROOT/mocks/ngb/ngb_mock.py" --from-file="$ROOT/mocks/orbitpay/orbitpay_mock.py" --from-file="$ROOT/mocks/cpr/cpr_mock.py" --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -
kubectl apply -f "$K8S/manifests/data.yaml" -f "$K8S/manifests/partners.yaml"
kubectl -n $Z3 rollout status deploy/pg-ledger deploy/pg-apim deploy/rabbitmq --timeout=300s
COOKIE=$(kubectl -n $Z3 exec deploy/rabbitmq -c rabbitmq -- stat -c '%U %a' /var/lib/rabbitmq/.erlang.cookie)
[[ "$COOKIE" == "rabbitmq 400" ]] || { echo "Erlang cookie is '$COOKIE', want 'rabbitmq 400'"; exit 1; }
echo "RabbitMQ Erlang cookie: $COOKIE (from the per-run Secret)"
kubectl -n $ZP rollout status deploy/ngb-mock deploy/orbitpay-mock deploy/cpr-mock --timeout=180s

# Operations IdP stand-in (P-015, M26): dev-only issuer key per run; MXTL holds only the public key.
mkdir -p "$OUT/approvals"
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$OUT/approvals/issuer.key.pem" 2>/dev/null
openssl pkey -in "$OUT/approvals/issuer.key.pem" -pubout -out "$OUT/approvals/issuer.pub.pem"
kubectl -n $Z3 create secret generic mx-approvals --from-file=issuer.pub.pem="$OUT/approvals/issuer.pub.pem" \
  --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -

log "4. mxip chart: MXTL + signer (Z3), MI (Z2)"
helm upgrade --install mxip-core "$ROOT/deploy/helm/mxip" -n $Z3 -f "$K8S/values-mxip.kind.yaml" \
  --set mxtl.enabled=true --set webhookSigner.enabled=true --set mxtl.approvals.publicKeySecret=mx-approvals --wait --timeout 8m
MI_UID=$(docker run --rm --entrypoint id mxip/mi:dev -u)   # the image's wso2carbon uid (runAsNonRoot needs it numeric)
MI_GID=$(docker run --rm --entrypoint id mxip/mi:dev -g)
docker run --rm --entrypoint sh mxip/mi:dev -c 'id; ls -ld "$WSO2_SERVER_HOME" "$WSO2_SERVER_HOME/conf"'
echo "MI image uid:gid $MI_UID:$MI_GID"
helm upgrade --install mxip-int "$ROOT/deploy/helm/mxip" -n $Z2 -f "$K8S/values-mxip.kind.yaml" \
  --set mi.enabled=true --set mi.runAsUser="$MI_UID" --set mi.runAsGroup="$MI_GID" --wait --timeout 8m
echo "--- MI rendered HTTPS listener (keystore/truststore/client auth)"
kubectl -n $Z2 exec deploy/mi -- sh -c 'grep -n "transportReceiver name=\"https\"" -A30 "$WSO2_SERVER_HOME/conf/axis2/axis2.xml" | grep -E "Location|Type>|SSLVerifyClient|transportReceiver"' || true

log "4b. P-016: first install with ExternalSecrets on creates mxtl-owner itself (throwaway namespace, ESO Fake provider)"
"$ROOT/scripts/k8s-e2e/p016-first-install.sh"

log "5. APIM Pattern 3 (official charts, $HELM_APIM_REF)"
HAPIM="$OUT/helm-apim"
for c in control-plane traffic-manager gateway; do
  git clone -q --depth 1 --branch "${c}-4.7.0-5" https://github.com/wso2/helm-apim "$HAPIM-$c"
done
V="$ROOT/deploy/helm/apim"
helm upgrade --install apim-acp "$HAPIM-control-plane/distributed/control-plane" -n $Z3 \
  -f "$V/values-acp.yaml" -f "$K8S/values-acp.kind.yaml" --wait --timeout 20m
helm upgrade --install apim-tm "$HAPIM-traffic-manager/distributed/traffic-manager" -n $Z2 \
  -f "$V/values-tm.yaml" -f "$K8S/values-tm.kind.yaml" --wait --timeout 15m
helm upgrade --install apim-gw "$HAPIM-gateway/distributed/gateway" -n $Z1 \
  -f "$V/values-gw.yaml" -f "$K8S/values-gw.kind.yaml" --wait --timeout 15m
kubectl apply -f "$K8S/manifests/edge.yaml"
kubectl -n $Z1 rollout status deploy/mx-edge --timeout=120s

log "6. Port-forwards: ACP (admin plane, like the mx-ops runner) and the partner edge"
kubectl -n $Z3 port-forward svc/apim-acp-wso2am-acp-service 9443:9443 >"$OUT/pf-acp.log" 2>&1 & PF_PIDS+=($!)
kubectl -n $Z1 port-forward svc/mx-edge 8443:8443 >"$OUT/pf-edge.log" 2>&1 & PF_PIDS+=($!)
APIM="https://localhost:9443"; EDGE="https://localhost:8443"
for _ in $(seq 1 60); do curl -sk -o /dev/null "$APIM/services/Version" && curl -sk -o /dev/null "$EDGE/" && break; sleep 2; done
curl -skf "$APIM/services/Version" >/dev/null

log "7. Partner role and user, burst policy (admin)"
soap() {  # action, body
  curl -sk -u admin:admin -H 'Content-Type: text/xml' -H "SOAPAction: urn:$1" \
    "$APIM/services/RemoteUserStoreManagerService" -d "<soapenv:Envelope xmlns:soapenv=\"http://schemas.xmlsoap.org/soap/envelope/\" xmlns:ser=\"http://service.ws.um.carbon.wso2.org\"><soapenv:Body>$2</soapenv:Body></soapenv:Envelope>"
}
PARTNER_PW="Op-$(openssl rand -hex 8)-dev"     # dev-only, per run
soap isExistingRole '<ser:isExistingRole><ser:roleName>mx-partner</ser:roleName></ser:isExistingRole>' | grep -q '>true<' \
  || soap addRole '<ser:addRole><ser:roleName>mx-partner</ser:roleName></ser:addRole>' > "$OUT/soap-role.xml"
soap addUser "<ser:addUser><ser:userName>orbitpay</ser:userName><ser:credential>$PARTNER_PW</ser:credential><ser:roleList>mx-partner</ser:roleList><ser:roleList>Internal/subscriber</ser:roleList><ser:requirePasswordChange>false</ser:requirePasswordChange></ser:addUser>" > "$OUT/soap-user.xml"
soap getRoleListOfUser '<ser:getRoleListOfUser><ser:userName>orbitpay</ser:userName></ser:getRoleListOfUser>' | tee "$OUT/soap-roles.xml" | grep -q 'mx-partner' \
  || { echo "partner user/role not created:"; cat "$OUT"/soap-*.xml; exit 1; }

DCR=$(curl -sk -u admin:admin -H 'Content-Type: application/json' -X POST "$APIM/client-registration/v0.17/register" \
  -d '{"callbackUrl":"https://localhost","clientName":"mxip_k8s_e2e","owner":"admin","grantType":"client_credentials password refresh_token","saasApp":true}')
CID=$(jq -r .clientId <<<"$DCR"); CSEC=$(jq -r .clientSecret <<<"$DCR")
utoken() { curl -sk -u "$CID:$CSEC" --data-urlencode grant_type=password --data-urlencode "username=$1" --data-urlencode "password=$2" \
  --data-urlencode "scope=$3" "$APIM/oauth2/token" | jq -r .access_token; }
ADMIN_TOKEN=$(utoken admin admin "apim:tier_view apim:tier_manage apim:admin")
[[ -n "$ADMIN_TOKEN" && "$ADMIN_TOKEN" != null ]] || { echo "no admin token" >&2; exit 1; }
ADM="$APIM/api/am/admin/v4"
if ! curl -sk -H "Authorization: Bearer $ADMIN_TOKEN" "$ADM/throttling/policies/advanced" | jq -e '.list[] | select(.policyName=="MxPartnerBurst")' >/dev/null; then
  curl -sk -o "$OUT/policy.json" -w 'advanced policy: HTTP %{http_code}\n' -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' \
    -X POST "$ADM/throttling/policies/advanced" \
    -d '{"policyName":"MxPartnerBurst","displayName":"MxPartnerBurst","description":"Per-API burst ceiling (CH-19)","defaultLimit":{"type":"REQUESTCOUNTLIMIT","requestCount":{"timeUnit":"min","unitTime":1,"requestCount":6000}}}'
  jq -e '.policyId' "$OUT/policy.json" >/dev/null || { cat "$OUT/policy.json"; exit 1; }
fi

# Deploy step: gateways validate Resident-KM JWTs with the KM signing certificate (see the script header).
for run in 1 2; do
  APIM_URL="$APIM" APIM_ADMIN_USER=admin APIM_ADMIN_PASSWORD=admin KM_VALIDATION=pem KM_CERT_FILE="$OUT/gateway-jwt.pem" \
    CURL_INSECURE=1 "$ROOT/deploy/helm/apim/configure-resident-km.sh" | tee "$OUT/km-step-$run.txt"
done
grep -q '(changed)\|(unchanged)' "$OUT/km-step-1.txt" && grep -q '(unchanged)' "$OUT/km-step-2.txt" \
  || { echo "KM deploy step is not idempotent"; exit 1; }

log "8. Import the Payments API: real scopes (payments:write/read -> mx-partner), mutualssl_mandatory, Gold cert"
WORK="$OUT/payments-api"; cp -r "$ROOT/apim/payments-api" "$WORK"
# APIM 4.7 writes Client-certificates/{PRODUCTION,SANDBOX}/client_certificates.json into the project and
# fails if the SANDBOX folder is missing when only PRODUCTION certs are given: ship both folders.
for kt in PRODUCTION SANDBOX; do mkdir -p "$WORK/Client-certificates/$kt" && : > "$WORK/Client-certificates/$kt/.keep"; done
# apictl ships client certificates only with a params DIRECTORY; APIM 4.7 reads them from
# certificates/<keyType>/<path> (APIControllerUtil.handleClientCertificates).
PARAMS_DIR="$OUT/deploy-params"; mkdir -p "$PARAMS_DIR/certificates/PRODUCTION"
cp "$OUT/certs/orbit-pay-client.pem" "$PARAMS_DIR/certificates/PRODUCTION/orbit-pay-client.pem"
python3 - "$ROOT/apim/payments-api/Params/api_params.yaml" "$PARAMS_DIR/params.yaml" <<'PY'
import sys, yaml
src, dst = sys.argv[1:3]
d = yaml.safe_load(open(src))
yaml.safe_dump({"environments": [e for e in d["environments"] if e["name"] == "k8s"]}, open(dst, "w"), sort_keys=False)
PY
apictl add env k8s --apim "$APIM" >/dev/null 2>&1 || true
apictl login k8s -u admin -p admin -k
# Import with --update so a retry after a partial first attempt (API created, revision failed: APIM 400 900350
# "Can not create API Revision" while its registry warms up) updates instead of hitting 409 "already exists".
source "$ROOT/scripts/ci/apictl-retry.sh"   # apim_import / apim_publish with retries (M35, shared with dev-deploy)
apim_import "$WORK" k8s "$PARAMS_DIR"
apim_publish PaymentsAPI v1 k8s
apictl get apis -e k8s -k | tee "$OUT/apis.txt" | grep -q 'PaymentsAPI.*PUBLISHED'
PUB_TOKEN=$(utoken admin admin "apim:api_view apim:client_certificates_view")
PUB="$APIM/api/am/publisher/v4"
PUB_API_ID=$(curl -sk -H "Authorization: Bearer $PUB_TOKEN" "$PUB/apis?query=name:PaymentsAPI" | jq -r '.list[0].id')
curl -sk -H "Authorization: Bearer $PUB_TOKEN" "$PUB/apis/$PUB_API_ID" > "$OUT/api-published.json"
jq -e '.securityScheme | index("mutualssl_mandatory")' "$OUT/api-published.json" >/dev/null || { jq .securityScheme "$OUT/api-published.json"; exit 1; }
jq -e '[.scopes[].scope.name] | sort == ["payments:read","payments:write"]' "$OUT/api-published.json" >/dev/null || { jq .scopes "$OUT/api-published.json"; exit 1; }
curl -sk -H "Authorization: Bearer $PUB_TOKEN" "$PUB/apis/$PUB_API_ID/client-certs/PRODUCTION" | tee "$OUT/client-certs.json" | jq -e '.count >= 1' >/dev/null \
  || curl -sk -H "Authorization: Bearer $PUB_TOKEN" "$PUB/apis/$PUB_API_ID/client-certificates" | tee "$OUT/client-certs.json" | jq -e '.count >= 1' >/dev/null \
  || { echo "client certificate not registered:"; cat "$OUT/client-certs.json"; exit 1; }
jq -e '[.operations[] | select(.verb=="POST") | .scopes[]] == ["payments:write"] and [.operations[] | select(.verb=="GET") | .scopes[]] == ["payments:read"]' \
  "$OUT/api-published.json" >/dev/null || { echo "resource scopes wrong:"; jq -c '[.operations[] | {verb, target, scopes}]' "$OUT/api-published.json"; exit 1; }
echo "API $PUB_API_ID: securityScheme=$(jq -c .securityScheme "$OUT/api-published.json") scopes=$(jq -c '[.scopes[].scope.name]' "$OUT/api-published.json")"

log "8b. Import the Permit Fees API (M6): scope permits:read -> mx-partner, mutualssl_mandatory, Gold cert"
FWORK="$OUT/permit-fees-api"; cp -r "$ROOT/apim/permit-fees-api" "$FWORK"
for kt in PRODUCTION SANDBOX; do mkdir -p "$FWORK/Client-certificates/$kt" && : > "$FWORK/Client-certificates/$kt/.keep"; done
FPARAMS="$OUT/deploy-params-fees"; mkdir -p "$FPARAMS/certificates/PRODUCTION"
cp "$OUT/certs/orbit-pay-client.pem" "$FPARAMS/certificates/PRODUCTION/orbit-pay-client.pem"
python3 - "$ROOT/apim/permit-fees-api/Params/api_params.yaml" "$FPARAMS/params.yaml" <<'PY'
import sys, yaml
src, dst = sys.argv[1:3]
d = yaml.safe_load(open(src))
yaml.safe_dump({"environments": [e for e in d["environments"] if e["name"] == "k8s"]}, open(dst, "w"), sort_keys=False)
PY
apim_import "$FWORK" k8s "$FPARAMS"
apim_publish PermitFeesAPI v1 k8s
FEES_PUB_ID=$(curl -sk -H "Authorization: Bearer $PUB_TOKEN" "$PUB/apis?query=name:PermitFeesAPI" | jq -r '.list[0].id')
curl -sk -H "Authorization: Bearer $PUB_TOKEN" "$PUB/apis/$FEES_PUB_ID" > "$OUT/fees-published.json"
jq -e '(.securityScheme | index("mutualssl_mandatory")) and ([.scopes[].scope.name] == ["permits:read"])
       and ([.operations[] | .scopes[]] == ["permits:read"])' "$OUT/fees-published.json" >/dev/null \
  || { echo "PermitFeesAPI security wrong:"; jq -c '{securityScheme, scopes: [.scopes[].scope.name], ops: [.operations[] | {verb, target, scopes}]}' "$OUT/fees-published.json"; exit 1; }
echo "API $FEES_PUB_ID: securityScheme=$(jq -c .securityScheme "$OUT/fees-published.json") scopes=$(jq -c '[.scopes[].scope.name]' "$OUT/fees-published.json")"

log "9. Partner (orbitpay, role mx-partner): DevPortal app, Gold subscription, keys"
P_TOKEN=$(utoken orbitpay "$PARTNER_PW" "apim:subscribe apim:app_manage apim:sub_manage apim:api_view")
[[ -n "$P_TOKEN" && "$P_TOKEN" != null ]] || { echo "no partner DevPortal token" >&2; exit 1; }
DP="$APIM/api/am/devportal/v3"; PAUTH=(-H "Authorization: Bearer $P_TOKEN" -H 'Content-Type: application/json')
API_ID=""; for _ in $(seq 1 30); do
  API_ID=$(curl -sk "${PAUTH[@]}" "$DP/apis?query=name:PaymentsAPI" | jq -r '.list[0].id // empty'); [[ -n "$API_ID" ]] && break; sleep 5
done; [[ -n "$API_ID" ]] || { echo "API not visible to the partner (RESTRICTED to mx-partner)" >&2; exit 1; }
APP_ID=$(curl -sk "${PAUTH[@]}" -X POST "$DP/applications" -d '{"name":"orbit-pay","throttlingPolicy":"Unlimited","description":"Orbit Pay payments","tokenType":"JWT"}' | jq -r .applicationId)
curl -skf "${PAUTH[@]}" -X POST "$DP/subscriptions" -d "{\"applicationId\":\"$APP_ID\",\"apiId\":\"$API_ID\",\"throttlingPolicy\":\"Gold\"}" >/dev/null
FEES_ID=""; for _ in $(seq 1 30); do
  FEES_ID=$(curl -sk "${PAUTH[@]}" "$DP/apis?query=name:PermitFeesAPI" | jq -r '.list[0].id // empty'); [[ -n "$FEES_ID" ]] && break; sleep 5
done; [[ -n "$FEES_ID" ]] || { echo "PermitFeesAPI not visible to the partner" >&2; exit 1; }
curl -skf "${PAUTH[@]}" -X POST "$DP/subscriptions" -d "{\"applicationId\":\"$APP_ID\",\"apiId\":\"$FEES_ID\",\"throttlingPolicy\":\"Gold\"}" >/dev/null
KEYS=$(curl -sk "${PAUTH[@]}" -X POST "$DP/applications/$APP_ID/generate-keys" \
  -d '{"keyType":"PRODUCTION","keyManager":"Resident Key Manager","grantTypesToBeSupported":["client_credentials"],"callbackUrl":"","validityTime":3600}')
CK=$(jq -r .consumerKey <<<"$KEYS"); CS=$(jq -r .consumerSecret <<<"$KEYS")
[[ -n "$CK" && "$CK" != null ]] || { echo "no keys: $KEYS" >&2; exit 1; }

log "10. Tokens through the edge with the partner certificate (cnf-bound)"
CERT=(--cert "$OUT/certs/orbit-pay-client.pem" --key "$OUT/certs/orbit-pay-client.key")
ptoken() { curl -sk "${CERT[@]}" -u "$CK:$CS" -d grant_type=client_credentials ${1:+--data-urlencode "scope=$1"} "$EDGE/oauth2/token"; }
claims() { python3 -c 'import sys,json,base64;p=sys.argv[1].split(".")[1];print(json.dumps(json.loads(base64.urlsafe_b64decode(p+"="*(-len(p)%4)))))' "$1"; }
# the same script deploy-dev uses (client credentials through the edge, partner mTLS, secret never on a command line)
TOKEN=$(TOKEN_URL="$EDGE/oauth2/token" PARTNER_CLIENT_ID="$CK" PARTNER_CLIENT_SECRET="$CS" INSECURE=1 \
  PARTNER_CERT_FILE="$OUT/certs/orbit-pay-client.pem" PARTNER_KEY_FILE="$OUT/certs/orbit-pay-client.key" \
  "$ROOT/scripts/ci/partner-token.sh") || TOKEN=""
NOSCOPE=$(ptoken "" | jq -r .access_token)
[[ -n "$TOKEN" && "$TOKEN" != null && -n "$NOSCOPE" && "$NOSCOPE" != null ]] || { echo "partner token failed: $(ptoken 'payments:write')" >&2; exit 1; }
claims "$TOKEN" | tee "$OUT/token-claims.json" | jq '{scope, cnf, client_id: .client_id, sub}'
THUMB=$(openssl x509 -in "$OUT/certs/orbit-pay-client.pem" -outform DER | openssl dgst -sha256 -binary | base64 | tr '+/' '-_' | tr -d '=')
jq -e '.scope | split(" ") | (index("payments:write") and index("payments:read") and index("permits:read"))' "$OUT/token-claims.json" >/dev/null \
  || { echo "token lacks payments/permits scopes"; exit 1; }
jq -e --arg t "$THUMB" '.cnf["x5t#S256"] == $t' "$OUT/token-claims.json" >/dev/null \
  || { echo "token is NOT bound to the partner certificate (cnf.x5t#S256 != $THUMB)"; exit 1; }
claims "$NOSCOPE" | jq -e '(.scope // "") | split(" ") | index("payments:write") | not' >/dev/null || { echo "unscoped token carries payments:write"; exit 1; }
echo "scoped token bound to x5t#S256=$THUMB"
sleep 15   # subscription + keys reach the gateway via the event hub

log "11. Probes"
BODY='{"op_payment_ref":"K8S-PROBE-1","amount":"1000","currency":"IQD","creditor":{"ngb_account":"NGB0012345678"},"purpose":"TRANSFER"}'
call() {  # expected-status, description, curl args...
  local exp=$1 desc=$2; shift 2
  local code; code=$(curl -sk -o "$OUT/last.body" -w '%{http_code}' "$@" || true)
  printf '%-62s HTTP %s (expect %s)  %s\n' "$desc" "$code" "$exp" "$(head -c 300 "$OUT/last.body" | tr '\n' ' ')"
  [[ "$code" == "$exp" ]]
}
FAILED=0
# The gateway loads newly registered client certificates on its listener-profile reload (interval 60 s).
for i in $(seq 1 24); do
  call 202 "POST with cert + scoped bound token (attempt $i)" "${CERT[@]}" -X POST "$EDGE/payments/v1/" -H "Authorization: Bearer $TOKEN" \
    -H 'Content-Type: application/json' -H "Idempotency-Key: $(cat /proc/sys/kernel/random/uuid)" -d "$BODY" && { FAILED=0; break; } || FAILED=1
  grep -qE '"9009(00|01)"' "$OUT/last.body" || break   # wait out the cert reload / KM config event only
  sleep 10
done
PROBE_ID=$(jq -r .mx_txn_id "$OUT/last.body" 2>/dev/null || true)
sleep 3
call 200 "GET the probe payment" "${CERT[@]}" "$EDGE/payments/v1/$PROBE_ID" -H "Authorization: Bearer $TOKEN" || FAILED=1
(( FAILED == 0 )) || { echo "positive probes failed"; exit 1; }

log "12. Negative tests"
NEG=0
call 401 "NEG-1 no client certificate (valid scoped token)" -X POST "$EDGE/payments/v1/" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -H "Idempotency-Key: $(cat /proc/sys/kernel/random/uuid)" -d "${BODY/PROBE-1/NEG-1}" || NEG=1
call 401 "NEG-1b forged x-wso2-client-certificate header, no TLS cert" -X POST "$EDGE/payments/v1/" -H "Authorization: Bearer $TOKEN" \
  -H "x-wso2-client-certificate: $(python3 -c 'import sys,urllib.parse;print(urllib.parse.quote(open(sys.argv[1]).read()))' "$OUT/certs/orbit-pay-client.pem")" \
  -H 'Content-Type: application/json' -H "Idempotency-Key: $(cat /proc/sys/kernel/random/uuid)" -d "${BODY/PROBE-1/NEG-1B}" || NEG=1
call 403 "NEG-2 token without payments:write (cert present)" "${CERT[@]}" -X POST "$EDGE/payments/v1/" -H "Authorization: Bearer $NOSCOPE" \
  -H 'Content-Type: application/json' -H "Idempotency-Key: $(cat /proc/sys/kernel/random/uuid)" -d "${BODY/PROBE-1/NEG-2}" || NEG=1
call 403 "NEG-2c GET with a token without payments:read" "${CERT[@]}" "$EDGE/payments/v1/$PROBE_ID" -H "Authorization: Bearer $NOSCOPE" || NEG=1
# Edge rejects a certificate outside the partner CA bundle before APIM (nginx answers 400).
call 400 "NEG-2b certificate not issued by a partner CA" --cert "$OUT/certs/intruder.pem" --key "$OUT/certs/intruder.key" \
  -X POST "$EDGE/payments/v1/" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d "$BODY" || NEG=1

MXTL_IP=$(kubectl -n $Z3 get svc mxtl -o jsonpath='{.spec.clusterIP}')
MI_IP=$(kubectl -n $Z2 get svc mi -o jsonpath='{.spec.clusterIP}')
# Long-lived probe pods + kubectl exec (kubectl run -i drops output intermittently).
probe_pod() {  # namespace name labels
  kubectl -n "$1" run "$2" --image=curlimages/curl:8.17.0 --restart=Never --labels="$3" --command -- sleep 900 >/dev/null
}
probe_pod $Z2 probe-ctrl app=mi
probe_pod $Z1 probe-gw product=apim
probe_pod $Z1 probe-edge app=mx-edge
probe_pod $Z1 probe-any app=probe
kubectl -n $Z2 wait --for=condition=Ready pod/probe-ctrl --timeout=120s >/dev/null
kubectl -n $Z1 wait --for=condition=Ready pod/probe-gw pod/probe-edge pod/probe-any --timeout=120s >/dev/null
reach() {  # namespace pod -> HTTP code or "blocked"
  local c; c=$(kubectl -n "$1" exec "$2" -- curl -s -o /dev/null -w '%{http_code}' --connect-timeout 5 --max-time 8 \
    "http://$MXTL_IP:8080/actuator/health/readiness" 2>/dev/null || true)
  [[ -z "$c" || "$c" == 000 ]] && echo blocked || echo "$c"
}
R_CTRL=$(reach $Z2 probe-ctrl); R_GW=$(reach $Z1 probe-gw); R_EDGE=$(reach $Z1 probe-edge); R_ANY=$(reach $Z1 probe-any)
printf '%-62s %s (expect 200)\n' "CTRL  Z2 pod labelled app=mi -> ledger :8080" "$R_CTRL"
printf '%-62s %s (expect blocked)\n' "NEG-3 Z1 pod with the gateway's labels -> ledger :8080" "$R_GW"
printf '%-62s %s (expect blocked)\n' "NEG-3b Z1 pod with the edge's labels -> ledger :8080" "$R_EDGE"
printf '%-62s %s (expect blocked)\n' "NEG-3c Z1 unlabelled pod -> ledger :8080" "$R_ANY"
[[ "$R_CTRL" == 200 ]] || { echo "positive control failed: policy test is inconclusive"; NEG=1; }
for r in "$R_GW" "$R_EDGE" "$R_ANY"; do [[ "$r" == blocked ]] || NEG=1; done

# NEG-4: the gateway-labelled Z1 pod is admitted to MI :8253 by policy but has no gateway client certificate:
# MI must refuse the TLS session (curl exit 35/56), not answer HTTP. Exit 28 would mean the policy blocked it.
kubectl -n $Z1 exec probe-gw -- sh -c "curl -skv -o /dev/null --connect-timeout 5 --max-time 8 https://$MI_IP:8253/payments/v1/x 2>&1 \
  | grep -E 'SSL connection|subject:|issuer:|CERT|alert|< HTTP|curl: \(' | head -12" || true
set +e; kubectl -n $Z1 exec probe-gw -- curl -sk -o /dev/null --connect-timeout 5 --max-time 8 "https://$MI_IP:8253/payments/v1/x"; R_MTLS=$?; set -e
printf '%-62s curl exit %s (expect 35 or 56: handshake refused)\n' "NEG-4 Z1 pod, gateway labels, no client cert -> MI :8253" "$R_MTLS"
[[ "$R_MTLS" == 35 || "$R_MTLS" == 56 ]] || NEG=1
# NEG-4b / CTRL-4: same pod, now WITH a client certificate: one from a foreign CA (must be refused) and the
# gateway's own (TLS must complete; MI's backend-JWT handler then answers 401 because no JWT was sent).
# Copy through exec stdin, verified by size: a truncated copy made curl fail locally (exit 58) once.
for f in intruder.pem intruder.key gw.crt gw.key; do
  want=$(wc -c < "$OUT/certs/$f"); got=0
  for _ in 1 2 3; do
    kubectl -n $Z1 exec -i probe-gw -- sh -c "cat > /tmp/$f" < "$OUT/certs/$f" || true
    got=$(kubectl -n $Z1 exec probe-gw -- sh -c "wc -c < /tmp/$f" 2>/dev/null | tr -d ' \r' || echo 0)
    [[ "$got" == "$want" ]] && break; sleep 1
  done
  [[ "$got" == "$want" ]] || { echo "copy of $f into probe-gw failed ($got of $want bytes)"; NEG=1; }
done
set +e
kubectl -n $Z1 exec probe-gw -- curl -sk -o /dev/null --connect-timeout 5 --max-time 8 --cert /tmp/intruder.pem --key /tmp/intruder.key "https://$MI_IP:8253/payments/v1/x"; R_FOREIGN=$?
R_GWCERT=$(kubectl -n $Z1 exec probe-gw -- curl -sk -o /dev/null -w '%{http_code}' --connect-timeout 5 --max-time 8 --cert /tmp/gw.crt --key /tmp/gw.key "https://$MI_IP:8253/payments/v1/x")
set -e
printf '%-62s curl exit %s (expect 35 or 56)\n' "NEG-4b foreign-CA client cert -> MI :8253" "$R_FOREIGN"
printf '%-62s HTTP %s (expect 401: TLS ok, no backend JWT)\n' "CTRL-4 gateway client cert -> MI :8253" "$R_GWCERT"
[[ "$R_FOREIGN" == 35 || "$R_FOREIGN" == 56 ]] || NEG=1
[[ "$R_GWCERT" == 401 ]] || NEG=1
kubectl -n $Z1 delete pod probe-gw probe-edge probe-any --wait=false >/dev/null; kubectl -n $Z2 delete pod probe-ctrl --wait=false >/dev/null
(( NEG == 0 )) || { echo "negative tests failed"; exit 1; }

log "12b. mx-ops tooling (P-015, M26): reaches MXTL's operations listener 8081, never MI's 8080"
# A read token from the IdP stand-in, delivered as a Secret file (never an argument); the chart's Job and CronJob.
APPROVAL_DIR="$OUT/approvals" source "$ROOT/scripts/e2e/approval.sh"
kubectl -n $ZO create secret generic mx-ops-tokens --from-literal=read="$(APPROVAL_DIR="$OUT/approvals" read_jwt ops.k8s 900)" \
  --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts -f -
ops_release() {  # job-name args-json
  helm upgrade --install mxip-ops "$ROOT/deploy/helm/mxip" -n $ZO -f "$K8S/values-mxip.kind.yaml" \
    --set opsTools.enabled=true --set opsTools.image.tag=dev --set opsTools.cronJob.enabled=true \
    --set opsTools.job.enabled=true --set opsTools.job.name="$1" --set-json "opsTools.job.args=$2" >/dev/null
}
ops_wait() {  # job condition(complete|failed)
  kubectl -n $ZO wait --for=condition="$2" "job/$1" --timeout=180s >/dev/null \
    || { { kubectl -n $ZO describe job "$1" | tail -20; kubectl -n $ZO logs "job/$1" --tail=20 || true; echo "mx-ops job $1 not $2"; } >&2; exit 1; }
  kubectl -n $ZO logs "job/$1" 2>&1 | tail -3
}
OPS_FAIL=0
ops_release mx-ops-read '["get","/v1/dr/site"]'
OUT_READ=$(ops_wait mx-ops-read complete)
printf '%-62s %s\n' "OPS-1 mx-ops Job: GET /v1/dr/site on 8081 (read token file)" "$(tr '\n' ' ' <<<"$OUT_READ" | head -c 160)"
grep -q '"mode"' <<<"$OUT_READ" && grep -q 'HTTP 200' <<<"$OUT_READ" || OPS_FAIL=1
kubectl -n $ZO create job mx-ops-probe-now --from=cronjob/mx-ops-probe >/dev/null
OUT_PROBE=$(ops_wait mx-ops-probe-now complete)
printf '%-62s %s (expect ops open, ledger blocked)\n' "OPS-2 mx-ops CronJob probe: mxtl:8081 vs mxtl:8080" "$OUT_PROBE"
grep -q '"ops": "open"' <<<"$OUT_PROBE" && grep -q '"ledger": "blocked"' <<<"$OUT_PROBE" || OPS_FAIL=1
# the deploy-dev post-deploy check, probe part (kind has no ESO): runs the CronJob as a Job and reads its verdict
CHECK_EXTERNAL_SECRETS=0 OPS_NS=$ZO "$ROOT/scripts/ci/dev-postdeploy.sh" || OPS_FAIL=1
ops_release mx-ops-outcome '["act","/v1/transactions/01ARZ3NDEKTSV4RRFFQ69G5FAV/outcome"]'
OUT_MI=$(ops_wait mx-ops-outcome failed)
printf '%-62s %s (expect HTTP 404)\n' "OPS-3 mx-ops Job: POST an outcome (MI path) via 8081" "$(tr '\n' ' ' <<<"$OUT_MI" | head -c 160)"
grep -q 'HTTP 404' <<<"$OUT_MI" || OPS_FAIL=1
helm -n $ZO uninstall mxip-ops >/dev/null
(( OPS_FAIL == 0 )) || { echo "mx-ops cases failed"; exit 1; }

log "13. k6 smoke through the edge (partner mTLS + bound token)"
# kubectl port-forward exits when its pod connection drops (seen once after the negative tests): re-open it.
if ! (exec 3<>/dev/tcp/127.0.0.1/8443) 2>/dev/null; then
  echo "edge port-forward is down ($(tail -2 "$OUT/pf-edge.log" | tr '\n' ' ')); restarting"
  kubectl -n $Z1 port-forward svc/mx-edge 8443:8443 >"$OUT/pf-edge.log" 2>&1 & PF_PIDS+=($!)
  for _ in $(seq 1 20); do (exec 3<>/dev/tcp/127.0.0.1/8443) 2>/dev/null && break; sleep 1; done
fi
docker run --rm --network host -v "$ROOT/tests/k6:/scripts:ro" -v "$OUT/certs:/certs:ro" grafana/k6:latest run /scripts/payments-smoke.js \
  -e BASE_URL="$EDGE/payments/v1" -e TOKEN="$TOKEN" -e INSECURE=1 \
  -e CLIENT_CERT=/certs/orbit-pay-client.pem -e CLIENT_KEY=/certs/orbit-pay-client.key

log "14. Webhook delivered to Orbit Pay (signed, through MI)"
kubectl -n $ZP port-forward svc/orbitpay-mock 8090:8080 >"$OUT/pf-op.log" 2>&1 & PF_PIDS+=($!)
for _ in $(seq 1 30); do
  N=$(curl -s http://localhost:8090/__admin/webhooks 2>/dev/null | jq '[.attempts[] | select(.signature_ok and .status==200)] | length' 2>/dev/null || echo 0)
  (( ${N:-0} > 0 )) && break; sleep 2
done
echo "verified webhook deliveries at the partner: ${N:-0}"
(( ${N:-0} > 0 )) || { curl -s http://localhost:8090/__admin/webhooks | head -c 600; echo; exit 1; }

log "15. M6: one fee saga and one reconciliation through the cluster (CPR mock, SFTP; chart egress values)"
kubectl -n $ZP port-forward svc/cpr-mock 18091:8091 >"$OUT/pf-cpr.log" 2>&1 & PF_PIDS+=($!)
kubectl -n $ZP port-forward svc/ngb-mock 18089:8080 >"$OUT/pf-ngb.log" 2>&1 & PF_PIDS+=($!)
if ! (exec 3<>/dev/tcp/127.0.0.1/8443) 2>/dev/null; then
  kubectl -n $Z1 port-forward svc/mx-edge 8443:8443 >"$OUT/pf-edge.log" 2>&1 & PF_PIDS+=($!)
fi
for _ in $(seq 1 30); do curl -s -o /dev/null http://localhost:18091/__admin/calls && curl -s -o /dev/null http://localhost:18089/__admin/requests && break; sleep 1; done
kubectl get networkpolicy -n $Z2 mi-egress-cpr mi-egress-ngb-sftp -o name    # rendered from mi.egress (chart values)
lsql() { kubectl -n $Z3 exec deploy/pg-ledger -- psql -U mxtl_owner -d mxtl -At -c "$1"; }
# Reachability under MI's own policies: a Z2 pod labelled app=mi reads the SSH banner of NGB's SFTP service.
kubectl -n $Z2 run probe-sftp --image=curlimages/curl:8.17.0 --restart=Never --labels=app=mi --command -- sleep 600 >/dev/null
kubectl -n $Z2 wait --for=condition=Ready pod/probe-sftp --timeout=120s >/dev/null
BANNER=$(kubectl -n $Z2 exec probe-sftp -- sh -c 'curl -s --max-time 5 telnet://ngb-sftp.mx-partners.svc:22 </dev/null | head -c 64' 2>/dev/null || true)
printf '%-62s %s (expect SSH-2.0-...)\n' "K0 Z2 app=mi pod -> ngb-sftp:22 banner" "${BANNER:-none}"
kubectl -n $Z2 delete pod probe-sftp --wait=false >/dev/null
M6=0
PERMIT="PMT-K8S-$(date +%s)-OK"
# K1: quote through the edge (partner cert + bound token with permits:read). The gateway loads the newly
# registered certificate on its listener reload (60 s), as in step 11.
for i in $(seq 1 24); do
  QCODE=$(curl -sk -o "$OUT/quote.json" -w '%{http_code}' "${CERT[@]}" "$EDGE/permits/v1/$PERMIT/fee" -H "Authorization: Bearer $TOKEN" || true)
  echo "K1 GET fee (attempt $i): HTTP $QCODE $(head -c 300 "$OUT/quote.json")"
  [[ "$QCODE" == 200 ]] && break
  grep -qE '"9009(00|01)"' "$OUT/quote.json" || break
  sleep 10
done
QID=$(jq -r .quote_id "$OUT/quote.json" 2>/dev/null || true); QAMT=$(jq -r .amount "$OUT/quote.json" 2>/dev/null || true)
[[ "$QCODE" == 200 && "$QID" =~ ^[0-9A-Z]{26}$ ]] || { echo "K1 quote failed"; M6=1; }
if (( M6 == 0 )); then
  FEE_BODY=$(jq -nc --arg a "$QAMT" --arg q "$QID" --arg r "FEE-$PERMIT" \
    '{op_payment_ref:$r, amount:$a, currency:"IQD", creditor:{ngb_account:"NGB0012345678"}, purpose:"PERMIT_FEE", quote_id:$q}')
  call 202 "K1 PERMIT_FEE payment with the quote" "${CERT[@]}" -X POST "$EDGE/payments/v1/" -H "Authorization: Bearer $TOKEN" \
    -H 'Content-Type: application/json' -H "Idempotency-Key: $(cat /proc/sys/kernel/random/uuid)" -d "$FEE_BODY" || M6=1
  FEE_ID=$(jq -r .mx_txn_id "$OUT/last.body" 2>/dev/null || true)
fi
if (( M6 == 0 )); then
  for _ in $(seq 1 40); do
    SAGA_STATE=$(lsql "SELECT state FROM mx_saga WHERE mx_txn_id = '$FEE_ID'")
    [[ "$SAGA_STATE" == REGISTERED ]] && break; sleep 3
  done
  SAGA_ID=$(lsql "SELECT saga_id FROM mx_saga WHERE mx_txn_id = '$FEE_ID'")
  CALLS=$(curl -s http://localhost:18091/__admin/calls | jq --arg s "$SAGA_ID" '[.calls[] | select(.op == "RegisterFeePaid" and .business_ref == $s)] | length')
  printf '%-62s %s, %s CPR call(s) (expect REGISTERED, 1)\n' "K1 saga $SAGA_ID" "$SAGA_STATE" "$CALLS"
  [[ "$SAGA_STATE" == REGISTERED && "$CALLS" == 1 ]] || M6=1
fi
# K2: NGB writes the settlement file; MI pulls it over SFTP (pinned host key, read-only) at the lab cadence.
if (( M6 == 0 )); then
  FILE=$(curl -sf -X POST http://localhost:18089/__admin/settlement-file -H 'Content-Type: application/json' -d '{"file_seq":1}' | jq -r .name)
  for _ in $(seq 1 36); do
    FSTATUS=$(lsql "SELECT status FROM mx_settlement_file WHERE name = '$FILE'")
    [[ "$FSTATUS" == DONE ]] && break; sleep 5
  done
  FEE_STATE=$(lsql "SELECT state FROM mx_transaction WHERE mx_txn_id = '$FEE_ID'")
  OUTCOMES=$(lsql "SELECT string_agg(coalesce(outcome,'NULL') || '=' || n, ' ') FROM (SELECT outcome, count(*) n FROM mx_settlement_record GROUP BY outcome) o")
  printf '%-62s file %s, fee payment %s; records %s (expect DONE, SETTLED)\n' "K2 $FILE" "$FSTATUS" "$FEE_STATE" "$OUTCOMES"
  [[ "$FSTATUS" == DONE && "$FEE_STATE" == SETTLED ]] || M6=1
  call 200 "K2 partner GET of the settled fee payment" "${CERT[@]}" "$EDGE/payments/v1/$FEE_ID" -H "Authorization: Bearer $TOKEN" || M6=1
  [[ "$(jq -r .status "$OUT/last.body")" == COMPLETED ]] || { echo "partner status of a SETTLED payment is not COMPLETED"; M6=1; }
fi
if (( M6 != 0 )); then
  kubectl -n $Z2 logs deploy/mi > "$OUT/mi-full.log" 2>&1 || true
  echo "--- MI: the first SFTP session after key exchange (KEX chatter dropped), up to the first pool error"
  awk '/Connecting to ngb-sftp/{f=1} f' "$OUT/mi-full.log" \
    | grep -vE 'proposal|Check(Ciphers|Kexes|Signatures)|is not available|LibraryArtifactDeployer' \
    | sed '/PoolBusyException/q' | head -80 || true
  echo "--- MI: ERROR lines other than POOL_BUSY"
  grep -nE 'ERROR|WARN' "$OUT/mi-full.log" | grep -viE 'PoolBusy|POOL_BUSY|otel|opentelemetry' | head -25 || true
  echo "--- sftp sidecar (start of log)"; kubectl -n $ZP logs deploy/ngb-mock -c sftp | head -40 || true
  echo "--- sftp sidecar (non-probe lines)"; kubectl -n $ZP logs deploy/ngb-mock -c sftp | grep -v 'Connection closed by 10.244.0.1 port [0-9]* \[preauth\]' | tail -30 || true
  echo "--- sftp sidecar processes and chroot"; kubectl -n $ZP exec deploy/ngb-mock -c sftp -- sh -c 'ps; ls -la /home/mx /home/mx/outbound /home/mx/outbound/mx; grep -iE "chroot|subsystem|forcecommand" /etc/ssh/sshd_config' || true
  echo "--- MXTL settlement files"; lsql "SELECT name, status, reason FROM mx_settlement_file" || true
  echo "M6 k8s cases failed"; exit 1
fi

log "k8s-e2e PASSED"
