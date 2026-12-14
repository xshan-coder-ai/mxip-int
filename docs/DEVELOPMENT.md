# Development

## Prerequisites

JDK 21, Maven 3.9, Docker (Testcontainers and the local stack), Node 20+ (Spectral), k6, Helm 3, `apictl` 4.7.x, WSO2 Integrator: MI for VS Code.

## First-time setup

1. **Pinned WSO2 build versions** (resolved 2026-12-14 from source; change only with D-001):
   - `integration/mi/pom.xml`: `car.plugin.version` 5.4.21 = `LATEST_CAR_PLUGIN_VERSION` in wso2/mi-vscode `packages/mi-migration-core/src/templates.ts`.
   - `integration/mi-extensions/pom.xml`: `synapse.version` 4.1.0-wso2v48 and `axis2.version` 1.6.1-wso2v127 = wso2/micro-integrator tag v4.6.0 root pom.
2. **Gateway JWT cert for local MI:** export the public cert of alias `wso2carbon` from the APIM 4.7.0 image's `wso2carbon.jks` to `deploy/compose/mi/gateway-jwt.pem` (git-ignored).
3. **Enable the backend JWT** in the local APIM (`[apim.jwt] enable = true` in its `deployment.toml`) so the gateway sends `X-JWT-Assertion`.

## Everyday commands

```bash
make test     # ledger unit + Testcontainers IT, extension tests
make lint     # MI architecture lint + OpenAPI contract lint
make build    # CAR, extension jar, JDBC driver, images
make up       # local stack; APIM console https://localhost:9443/publisher
make smoke    # k6 invariants through the gateway (needs a partner token)
scripts/e2e/run.sh   # full M1 check: backend JWT, cert export, apictl import, token, k6 (what CI runs)
```

Import the API locally:

```bash
apictl add env local --apim https://localhost:9443
apictl login local -k
apictl import api -f apim/payments-api -e local --params apim/payments-api/Params/api_params.yaml --update -k
```

## NGB mock behaviours (`mocks/ngb/ngb_mock.py`, stateful)

| Amount ends with | NGB behaviour | Expected MXIP result |
|---|---|---|
| `999` | SOAP fault `ngb:InsufficientFunds` | FAILED (definitive evidence) |
| `777` | Posts, replies after 15 s (MI read timeout 10 s) | UNKNOWN → COMPLETED by inquiry (Case C) |
| anything else | Posts, replies at once | COMPLETED |

`GetTransferStatus` answers from the mock's own postings (POSTED with the original NgbRef, else NOT_FOUND), and a
repeated SubmitTransfer for a posted e2e_id is not posted twice. Network faults come from Toxiproxy on the dispatch
path (`deploy/compose/toxiproxy`, API on :8474); see `scripts/e2e/fault-cases.sh` for Cases A to D.

## Conventions

- Payment state changes only in MXTL, by compare-and-set; never add a state write elsewhere.
- Amounts are strings end to end; never parse them to `double`.
- Logs and spans carry `mx_txn_id`, `e2e_id`, `correlation_id`, never request or response bodies.
- Migrations are expand-only (add, backfill, then remove in a later release).
- A new partner-facing error needs a problem type, a row in ARCHITECTURE §4.1 and a stored/not-stored decision.

## Kubernetes e2e (M4)

`scripts/k8s-e2e/run.sh` creates a kind cluster (`tests/k8s/kind-config.yaml`), applies the zone
NetworkPolicies first, installs the official APIM Pattern 3 charts with `deploy/helm/apim/values-*.yaml` plus
the `tests/k8s/values-*.kind.yaml` overlays, the mxip chart, and the Z1 edge, then imports the Payments API
(params env `k8s`), creates the `orbitpay` partner (role `mx-partner`), and runs the probes, negative tests and
k6. Needs docker, kind, kubectl, helm, apictl, jq, openssl, PyYAML, about 7 GB RAM, and the images from
`docker compose build mxtl mi webhook-signer` plus `mxip/mxtl-migrations:dev`. Output and dev-only certs go to `.k8s-e2e/`.
