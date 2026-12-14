# APIM 4.7.0 Pattern 3 on Kubernetes (official charts)

Charts: [wso2/helm-apim](https://github.com/wso2/helm-apim) `distributed/` at tags `control-plane-4.7.0-5`,
`traffic-manager-4.7.0-5`, `gateway-4.7.0-5` (chart names `wso2am-acp`, `wso2am-tm`, `wso2am-universal-gw`).

| Component | Release | Namespace (zone) | Values |
|---|---|---|---|
| API Control Plane (Publisher, DevPortal, Key Manager) | `apim-acp` | `mx-z3-core` (Z3) | `values-acp.yaml` |
| Traffic Manager | `apim-tm` | `mx-z2-int` (Z2) | `values-tm.yaml` |
| Universal Gateway | `apim-gw` | `mx-z1-dmz` (Z1) | `values-gw.yaml` |

```bash
git clone --depth 1 --branch control-plane-4.7.0-5 https://github.com/wso2/helm-apim /tmp/helm-apim
helm upgrade --install apim-acp /tmp/helm-apim/distributed/control-plane   -n mx-z3-core -f values-acp.yaml
helm upgrade --install apim-tm  /tmp/helm-apim/distributed/traffic-manager -n mx-z2-int  -f values-tm.yaml
helm upgrade --install apim-gw  /tmp/helm-apim/distributed/gateway         -n mx-z1-dmz  -f values-gw.yaml
```

Prerequisites per namespace (not created by the charts):
- `apim-secrets`: `adminPassword`, `apimDBPassword`, `sharedDBPassword`, `encryptionKey` (256-bit hex, the
  **same** in all three namespaces; CH-21). In production synced from Vault by ESO.
- `apim-keystore-secret`: `wso2carbon.jks`, `client-truststore.jks` (+ `jksExistingSecret` password keys).
- Images with the PostgreSQL JDBC driver in `repository/components/lib` (the GA images carry none);
  production images come from WSO2's subscription registry (WSO2 Updates).
- PostgreSQL `apim_db` / `shared_db` initialised from the image's `dbscripts/apimgt/postgresql.sql` and
  `dbscripts/postgresql.sql`.

Partner mTLS: TLS terminates at the Z1 edge, which verifies the partner certificate and **always overwrites**
`x-wso2-client-certificate` (URL-encoded PEM). The gateway reads it (`[apimgt.mutual_ssl]`) with
`enable_client_validation = false`, which is safe only because NetworkPolicy lets nothing but the edge reach the
gateway's 8243 (deploy/k8s/network-policies/z1-dmz.yaml). The API requires `mutualssl_mandatory` and the
certificate registered for it.

`tests/k8s/` holds the kind overlays CI uses (`k8s-e2e` job).

Certificate-bound tokens: the edge also forwards the partner certificate on `/oauth2/token`, as the bare
one-line DER Base64 (the Key Manager does not URL-decode; the gateway header stays URL-encoded PEM); the ACP's resident
Key Manager (`[oauth.mutualtls] client_certificate_header`) writes `cnf.x5t#S256` into the JWT and the gateway
(`[apim.oauth_config] enable_certificate_bound_access_token`) rejects a token presented with another certificate.

Gateway -> MI mTLS: the gateway's TLS keystore (`keystores.tls`, `gateway-tls.jks` in `apim-keystore-secret`) is
signed by the MX internal CA; MI's 8253 listener requires it (`listener.verify_client = "require"`, listener
truststore = that CA). The primary keystore (backend-JWT signing) is separate.

Deploy step after the control plane is up (idempotent; run on every deploy): `configure-resident-km.sh` sets how
gateways validate Resident Key Manager JWTs, an internal JWKS URL (`KM_VALIDATION=jwks KM_JWKS_URL=...`) or the
KM signing certificate (`KM_VALIDATION=pem KM_CERT_FILE=...`). Without it, gateways use a JWKS URL built from the
control plane's public hostname.
