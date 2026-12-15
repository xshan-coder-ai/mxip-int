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

## Nightly soak (M17)

`.github/workflows/nightly-soak.yml` runs nightly (21:17 UTC) and on `workflow_dispatch` (inputs `payments`,
default 1000; `fee_sagas`, default payments/50; `fault_rounds`, default payments/200; `vus`, default 10). It starts
the compose stack with `scripts/e2e/run.sh`, then `scripts/e2e/soak.sh`: the payments through the gateway with k6
(`tests/k6/payments-smoke.js`, accept/replay/key-reuse/missing-key invariants, every payment COMPLETED), the fee
sagas (quote, pay, REGISTERED, one QuoteFee each), and rounds of `fault-cases.sh` (A–D), minting a fresh partner
token per phase; since M18 also an open-model phase (`payments-open.js`, inputs `open_rate`, `open_duration`) and a
second job, `finality`, with a 90 s finality window running `finality-cases.sh` (NOT_FOUND → FAILED, oracle O31).
Since M19 also a stepped ramp and a spike (`payments-ramp.js`; inputs `ramp_target`, `spike_rate`, `ngb_latency`)
with per-step rates, p95 and the knee in the summary, and NGB's in-flight maximum checked against `NGB_L`. The oracle O1–O30 runs last. `scripts/e2e/soak_summary.py` writes the job summary and
`soak-out/summary.md`; the `soak-summary` artifact (30 days) holds `summary.json`, the k6 summary, the oracle output
and each fault round's log. Locally: `scripts/e2e/run.sh && PAYMENTS=200 scripts/e2e/soak.sh`.

## Release checklist

Work through it for every release to an environment beyond the lab; record the answers in the release ticket.

**1. Build and provenance**
- [ ] `ci` green on the release commit (all 7 jobs) and the last `nightly-soak` green on it or on a later commit
      without code changes (oracle O1–O30 PASS, no failed k6 checks).
- [ ] Images by digest, never by tag: `ghcr.io/<repo>/mxtl-ledger`, `ghcr.io/<repo>/mxtl-migrations`,
      `ghcr.io/<repo>/mi` from the `images` job of that commit; cosign signatures verified
      (`cosign verify --certificate-identity-regexp '.*/xshan-coder-ai/mxip-int/.*' --certificate-oidc-issuer
      https://token.actions.githubusercontent.com <image>@<digest>`); SBOM and provenance attached; Trivy shows no
      fixable HIGH/CRITICAL.
- [ ] The webhook-signer image built and scanned the same way (compose builds it; pin its digest in the values).
- [ ] Chart `deploy/helm/mxip` version and appVersion bumped (now 0.1.0 / 0.1.0); `helm lint` and the rendered
      manifests pass kubeconform; image digests set in the environment's values file, not on the command line.
- [ ] WSO2 images pinned to the subscription update level agreed for the release (MI 4.6.0, APIM 4.7.0; U27+ for
      the File connector, Q-001); the CApp built from the same commit.

**2. Database (Flyway, owner role, migrations Job before the app)**
- [ ] Back up / snapshot the ledger database; note the restore point.
- [ ] Apply in order, nothing skipped or edited: V1 ledger core, V2 app sequence grants, V3 webhook delivery, V4 fee
      saga and reconciliation, V5 reversals and poll slot, V6 break workflow, V7 corrections and approvals, V8
      operator identity and lost windows, V9 DR lost-window register, V10 DR site and runbook, V11 partner decimal
      profiles and outbox order, V12 CPR windows and webhook ops, V13 CPR window changes and probe.
- [ ] `flyway info` shows V1–V13 Success and the app role (`mxtl_app`) has only the grants the migrations give it.
- [ ] V11 seeds partner decimal profiles from current behaviour: review them for every onboarded partner.

**3. Secrets (Vault, synced by ESO into each namespace; never in images, Git or values)**
- [ ] `mxip/mxtl/app` (db_password, rabbit_password) and `mxip/mxtl/owner` (db_owner_password, migrations only).
- [ ] `mxip/webhook-keys` (WEBHOOK_KEYS_<PARTNER>, newest first) for every partner with webhooks.
- [ ] `mxip/mi` (rabbit_password, keystore_password, truststore_password, coord_db_password).
- [ ] `mxip/cpr-wssec` (signing-key.pem PKCS#8, signing-cert.pem = the certificate CPR registered) and
      `mi.cprWsSec.keySecret` set; without it every CPR call fails closed.
- [ ] The approvals issuer public key (`approvals.publicKeySecret`, key issuer.pub.pem); without it every approval
      is refused.
- [ ] The NGB settlement SFTP key (`ngbSftp.keySecret`) and NGB's host key in `ngbSftp.knownHostsConfigMap`.
- [ ] The CPR test permit (`MXTL_SAGA_CPRTESTPERMIT`) agreed with CPR (Q-065 (3)); empty means release at window end.
- [ ] Gateway JWT signing certificate exported to MI's truststore; partner client certificates registered (listener
      SSL-profile reload, F14).

**4. Configuration that must not keep its lab value**
- [ ] Recon tolerance, NGB holiday calendar (`MXTL_LOST_WINDOW_HOLIDAYS`), DR finality window, quote validity and resolution
      bound, CPR drain margin (15 min), overrun grace (30 min), not-before minimum (60 s): production values, not the
      compose overrides.
- [ ] `deploy/k8s/network-policies` applied unchanged (default deny); only the documented egress values opened.
- [ ] Alert rules (`deploy/observability/alerts.yml`) loaded; `CprWindowOverrun` and `SettlementPullPoolBusy` routed
      to the on-call page.

**5. Approvals still open (do not release past these without a decision)**
- [ ] P-005: External Secrets Operator amends D-CH29-1 (secret delivery) — needs approval.
- [ ] P-013: CPR WS-Security signed by the JDK XML Signature extension instead of Rampart `enableSec` — needs
      confirmation.
- [ ] Open partner/agency questions that gate features: Q-051 reversal mechanism, Q-058 SFTP and private link,
      Q-065/Q-066 CPR (test permit, windows, inquiry), Q-001 File connector update level.

**6. Release and verification**
- [ ] Order: migrations Job → MXTL → MI CApp → APIM API revision (apictl, D-026 order for contract changes).
- [ ] Smoke: a payment through the gateway reaches COMPLETED; a fee quote returns; `/actuator/health/readiness` up;
      no `mx_cpr_window_overrun`, no DLQ growth.
- [ ] Rollback plan written: previous image digests and chart version; migrations are forward-only, so a rollback
      keeps the schema (each V is additive) and redeploys the previous app.
