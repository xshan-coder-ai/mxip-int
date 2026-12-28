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
- A new check on a table in use takes two migrations: one adds it `NOT VALID`, the next holds only `VALIDATE CONSTRAINT`
  (V15 and V16). In one migration the table would stay locked for the whole scan.
  The first also sets `SET LOCAL lock_timeout = '1s'`: a waiting `ALTER TABLE` holds up every payment behind it.
- A new partner-facing error needs a problem type, a row in ARCHITECTURE §4.1 and a stored/not-stored decision.

## Kubernetes e2e (M4)

`scripts/k8s-e2e/run.sh` creates a kind cluster (`tests/k8s/kind-config.yaml`), applies the zone
NetworkPolicies first, installs the official APIM Pattern 3 charts with `deploy/helm/apim/values-*.yaml` plus
the `tests/k8s/values-*.kind.yaml` overlays, the mxip chart, and the Z1 edge, then imports the Payments API
(params env `k8s`), creates the `orbitpay` partner (role `mx-partner`), and runs the probes, negative tests and
k6. Needs docker, kind, kubectl, helm, apictl, jq, openssl, PyYAML, about 7 GB RAM, and the images from
`docker compose build mxtl mi webhook-signer` plus `mxip/mxtl-migrations:dev` and `mxip/mx-ops:dev` (CI builds them
with `docker build -t mxip/mxtl-migrations:dev -f services/mxtl-ledger/Dockerfile.migrations services/mxtl-ledger` and
`docker build -t mxip/mx-ops:dev tools/mx-ops`). Output and dev-only certs go to `.k8s-e2e/`.

Step 4b runs `scripts/k8s-e2e/p016-first-install.sh` (P-016, M37): it installs the External Secrets Operator with its
Fake provider (chart from `https://charts.external-secrets.io`; `ESO_CHART_VERSION` pins it, empty means latest) and
does a fresh install of the mxip chart with `global.externalSecrets=true` in a throwaway namespace `mx-p016` against a
stub ledger database, with no `mxtl-owner` Secret made by hand; then an upgrade. It removes the namespace, the store
and ESO when it is done, and can run alone against an existing kind cluster that has the images imported.

## Nightly soak (M17)

`.github/workflows/nightly-soak.yml` runs nightly (21:17 UTC) and on `workflow_dispatch` (inputs `payments`,
default 1000; `fee_sagas`, default payments/50; `fault_rounds`, default payments/200; `vus`, default 10). It starts
the compose stack with `scripts/e2e/run.sh`, then `scripts/e2e/soak.sh`: the payments through the gateway with k6
(`tests/k6/payments-smoke.js`, accept/replay/key-reuse/missing-key invariants, every payment COMPLETED), the fee
sagas (quote, pay, REGISTERED, one QuoteFee each), and rounds of `fault-cases.sh` (A–D), minting a fresh partner
token per phase; since M18 also an open-model phase (`payments-open.js`, inputs `open_rate`, `open_duration`) and a
second job, `finality`, with a 90 s finality window running `finality-cases.sh` (NOT_FOUND → FAILED, oracle O31).
Since M19 also a stepped ramp and a spike (`payments-ramp.js`; inputs `ramp_target`, `spike_rate`, `ngb_latency`)
with per-step rates, p95 and the knee in the summary, and NGB's in-flight maximum checked against `NGB_L`. Since M27 a
step "Outbox order stress" (`order-stress.sh`, inputs `order_stress`, `order_latency`) drives the gate's line with concurrent
outcomes and re-drives and fails on any out-of-order outbox pair (O24). Since M23 each step and spike
phase also gets accept p95 by hop (`hop_sampler.py` → `hop_report.py`: MXTL HTTP, accept transaction, pool acquire,
MI, APIM + MI estimate, GC, runner CPU, busiest containers); a latency rise that MX's hops do not show is reported as
`latency_rise` (runner stall), not a knee. The oracle O1–O32 runs last. `scripts/e2e/soak_summary.py` writes the job summary and
`soak-out/summary.md`; the `soak-summary` artifact (30 days) holds `summary.json`, the k6 summary, the oracle output
and each fault round's log. Locally: `scripts/e2e/run.sh && PAYMENTS=200 scripts/e2e/soak.sh`.

## Dispatch path alerts (M22)

MXTL exposes the dispatch path on `/actuator/prometheus` (`DispatchPathMetrics`; gauges re-read from the ledger
every 10 s, `mxtl.metrics.dispatch-refresh-ms`). Rules are in `deploy/observability/alerts.yml` (group
`mxip-dispatch`), unit-tested by `tests/alerts/dispatch-path.test.yml` in CI. Since M37 every rule in
`alerts.yml` has a promtool test (`tests/alerts/*.test.yml`; the settlement and error-rate alerts in
`settlement-and-errors.test.yml`).

| Alert (severity) | Fires on | First checks | Action |
|---|---|---|---|
| `DispatchGateSaturated` (ticket) | `mx_dispatch_saturated_total` over 1 refusal/s for 10 min | NGB latency vs `MXTL_DISPATCH_MAXINFLIGHT` (P-014: capacity ≈ L / latency); `mx_dispatch_in_flight` pinned at L | Ask NGB about latency; raise L only within NGB's agreed concurrency. Refusals are not attempts: nothing to repair. |
| `DispatchGateLineLong` (ticket) | `mx_dispatch_gate_waiting` over 100 for 5 min | Same as above; accepts vs completions | Sustained overload: capacity planning with NGB. |
| `DispatchGateLineStalled` (page) | `mx_dispatch_gate_waiting_oldest_age_seconds` over 120 s for 2 min | `mx_dispatch_gate_pumped_total` flat? outcome calls failing (MXTL 5xx, MI logs `ReportOutcomeSeq`); quick re-drive logs | Fix the outcome path; the quick pass refills free slots every 10 s. |
| `LostTriggersRedriven` (ticket) | any `mx_redrive_quick_total{kind}` increase in 15 min | Was MXTL restarted or unreachable? MI claim / webhook-ack errors | Informational after a known restart; otherwise find why MI dropped triggers. |
| `DispatchClaimsStale` (ticket) | `mx_dispatch_submitting_stale` > 0 for 3 min | MI ↔ NGB timeouts; MI → MXTL outcome calls | They go UNKNOWN at the 2 min deadline and inquiry resolves them; never re-submit by hand. |
| `DispatchDeadlineSweepStalled` (page) | `mx_dispatch_submitting_oldest_age_seconds` over 240 s for 2 min | MXTL maintenance job (60 s, advisory lock 0x4D58_0002) running? DB locks | Restart the stuck replica; never move SUBMITTING rows by SQL. |
| `ReceivedNotClaimed2m` (page) | `mx_dispatch_received_oldest_age_seconds` (not flagged, not DR-held) over 120 s for 1 min | Outbox backlog (`OutboxBacklog`), RabbitMQ `ngb-dispatch` consumers, MI claim errors, gate line | M21 recovers lost triggers in under a minute: a payment older than 2 min means relay, broker or MI is down. `ReceivedNotDispatched` (all RECEIVED, 5 min) stays the backstop. |

## Operator access and dashboards (M25, P-015)

- **Operations listener:** MXTL port 8081 serves only the operations GETs and the four-eyes actions; MI's paths answer
  404 there. In a cluster only the `mx-ops` namespace reaches it (`deploy/k8s/network-policies/z3-core.yaml`); 8080 stays
  MI + observability. Compose maps 8081 to the host.
- **Read token:** ops GETs (`/v1/recon/breaks`, `/v1/dr/lost-window`, `/v1/dr/site`, `/v1/cpr/windows`, `/v1/sagas…`,
  `/v1/settlement-files`) need `X-MX-Operator: <token>` with `use=read`, role `ops-viewer`, at most 15 min, from the
  operations IdP (`mx-ops-idp`, same issuer key as approvals). Reusable until it expires; 401 without, 403 without the
  role, 503 when MXTL has no issuer key. Lab: `source scripts/e2e/approval.sh; curl -H "$(RH)" localhost:8081/v1/dr/site`.
- **Dashboards:** `deploy/helm/mxip/dashboards/*.json` (generated by `scripts/gen_dashboards.py`; CI fails if stale):
  *needs attention*, *dispatch path*, *reconciliation*, *CPR and DR*. Prometheus queries only, aggregates only. Cluster:
  `helm upgrade --install mxip-obs deploy/helm/mxip -n mx-observability --set dashboards.enabled=true` (ConfigMap
  labelled for Grafana's sidecar, `dashboards.label`). Compose: `docker compose up -d prometheus grafana`, then
  http://localhost:3000 (folder MXIP).
- **Ledger gauges** (`LedgerOpsMetrics`, every 15 s) replace the retired SQL exporter: oldest UNKNOWN / RECEIVED /
  unpublished outbox row / PENDING webhook, payments by state, undeliverable webhooks, open and overdue breaks, DR site
  mode, held DR register entries.

## Operations CLI: mxops (M26)

`tools/mx-ops` (image `ghcr.io/<repo>/mx-ops`, signed like the others) wraps the four-eyes API on MXTL's operations
listener. It runs in the `mx-ops` namespace, whose NetworkPolicy (`deploy/k8s/network-policies/ops.yaml`) allows egress
only to DNS, `mxtl:8081` and the APIM control plane (apictl).

| Command | What it does |
|---|---|
| `mxops get /v1/recon/breaks?status=OPEN` | operations read; sends the read token |
| `mxops act /v1/recon/breaks/42/acknowledge [body.json\|-]` | four-eyes action; sends the operator token and the approver token(s) that are set; body `{}` by default |
| `mxops probe` | exit 0 only when `mxtl:8081` answers and `mxtl:8080` does not (NetworkPolicy self-check) |

- **Tokens never go in arguments:** `MXOPS_READ_TOKEN`, `MXOPS_OPERATOR_TOKEN`, `MXOPS_APPROVER_TOKEN`,
  `MXOPS_APPROVER2_TOKEN`, or the same names with `_FILE` (the chart mounts Secret `mx-ops-tokens`, keys `read`,
  `operator`, `approver`, `approver2`). Any token-like argument, or a token pasted into a body, is refused (exit 2).
  Each operator and approver token is single-use and bound to one action and target (P-009): mint them for the action at
  hand; read tokens last at most 15 min.
- **Output:** body on stdout, `HTTP <status>` on stderr; exit 0 on 2xx, 1 otherwise.
- **Helm** (`opsTools`, in `mx-ops`): `helm upgrade --install mxip-ops deploy/helm/mxip -n mx-ops --set opsTools.enabled=true
  --set opsTools.cronJob.enabled=true` (CronJob `mx-ops-probe`, every 15 min). One-shot:
  `--set opsTools.job.enabled=true --set-json 'opsTools.job.args=["get","/v1/dr/site"]'`. The Secret is refreshed by the
  operations IdP (or ESO from it); never put tokens in values.
- **Lab:** `docker build -t mxip/mx-ops:dev tools/mx-ops`, then
  `docker run --rm --network host -e MXOPS_URL=http://localhost:8081 -e MXOPS_READ_TOKEN mxip/mx-ops:dev get /v1/dr/site`
  with `MXOPS_READ_TOKEN=$(source scripts/e2e/approval.sh; read_jwt)` exported first.

## Environments and the dev deploy (M28)

- **Values per environment:** `deploy/environments/values-dev.yaml`, `values-qa.yaml`, `values-prod.yaml` (examples,
  no secrets; `<placeholders>` filled in the environment repository). CI renders all three for every component and
  fails if one breaks or holds a password or private key. Images come from GHCR (`ghcr.io/xshan-coder-ai/mxip-int/...`)
  by digest; `mxtl.migrationsImage` names the Flyway image; `mxtl.approvals.externalSecret.path` makes the chart create
  the approvals key Secret from Vault.
- **Dev deploy by hand** (no GitHub runner needed): from a machine whose kube context reaches Dev, with `kubectl`,
  `helm`, `apictl`, `k6`, `jq`, `curl`, `docker` (and `cosign` to check signatures) and `docker login ghcr.io`:
  export the non-secret settings (`SHA`, `APIM_URL`, `TOKEN_URL`, `API_URL`, `PARTNER_CLIENT_ID`, `PARTNER_CERT_FILE`,
  `PARTNER_KEY_FILE`), read the secrets with `read -rs APIM_PASSWORD; export APIM_PASSWORD` (likewise `APIM_USER`,
  `PARTNER_CLIENT_SECRET`) so they stay out of shell history, then `DRY_RUN=1 scripts/dev-deploy.sh` and
  `scripts/dev-deploy.sh`. Keep the partner key file outside the repository and delete it afterwards.
- **`deploy-dev` job** (self-hosted runner `mx-dev`, GitHub environment `dev`, enabled by the **repository** variable `DEV_DEPLOY_ENABLED=true`, because an environment variable is not visible to the job's `if:`; or run `gh workflow run ci.yml --ref main -f deploy_dev=true`). The runner must be online with both labels `self-hosted` and `mx-dev`:
  installs `mxip-core` (ledger, webhook signer), `mxip-int` (MI) and `mxip-ops` with `values-dev.yaml` and the digests
  the `images` job just built and signed, imports the API, mints a fresh partner token and runs the k6 smoke over
  partner mTLS. It needs:

| Kind | Name | Holds |
|---|---|---|
| Secret | `APIM_DEV_USER`, `APIM_DEV_PASSWORD` | apictl login to the Dev control plane |
| Secret | `DEV_PARTNER_CLIENT_ID`, `DEV_PARTNER_CLIENT_SECRET` | the Dev test partner app's client credentials |
| Secret | `DEV_PARTNER_CERT`, `DEV_PARTNER_KEY` | the test partner's client certificate and key (PEM) |
| Variable | `DEV_API_URL` | e.g. `https://api.dev.mx.example/payments/v1` |
| Variable | `DEV_TOKEN_URL` | e.g. `https://api.dev.mx.example/oauth2/token` (through the edge) |
| Variable | `DEV_APIM_URL` | the Dev control plane for apictl, e.g. `https://apim.dev.mx.example` (preflight adds the `dev` env) |

- **Preflight and post-deploy checks** (M29): `scripts/ci/dev-preflight.sh` runs before Helm and fails with a named
  cause if the cluster is unreachable, a namespace or the zone NetworkPolicies are missing, the `mx-registry` pull
  secret is absent or not a dockerconfigjson in `mx-z3-core`, `mx-z2-int` or `mx-ops`, the `vault-mxip`
  ClusterSecretStore is not Ready, or the apictl `dev` env cannot be configured. `scripts/ci/dev-postdeploy.sh` runs
  after the smoke: every ExternalSecret in Z3 and Z2 Ready, Secret `mx-approvals` holding `issuer.pub.pem`, and the
  `mx-ops-probe` CronJob run as a Job (8081 open, 8080 blocked). Both work by hand for QA and production
  (`NAMESPACES`, `PULL_SECRET`, `SECRET_STORE`, `APIM_URL`, `CHECK_EXTERNAL_SECRETS`).
- **Partner token:** `scripts/ci/partner-token.sh` (client credentials through the edge with the partner's
  certificate; the secret goes to curl on stdin, the token is masked and passed to k6 through the environment). The
  k8s-e2e mints its smoke token with the same script.

## Three layers, each on its own address (P-021, P-022)

| Layer | Start | Address |
|---|---|---|
| Middleware, MXIP | `make mxip` | https://localhost:8243 (API gateway), https://localhost:9443 (token service, admin) |
| Client, Orbit Pay | `make client` | http://localhost:8096 |
| Bank, Northgate | `make bank` | http://localhost:8097 (staff), https://localhost:8447 (MXIP only) |

MXIP first; the other two in any order. `make stop` stops all three and deletes their lab data. Without `make bank`, MXIP uses
the bank simulator, as the e2e cases need. Do not run the one-screen demo (`demo/three-apps`) at the same time: it uses the
same container names. The workflow `three-layers` plays all situations on the three together.

## Orbit Pay client app (`clients/orbit-pay`, P-021)

A separate product that only uses MXIP's public addresses. After `scripts/e2e/run.sh`: `make client`, then open the address it
prints. `scripts/e2e/orbit-pay.sh --check` plays ten situations through it (CI runs this on the live stack).
`scripts/partners/register-orbit-pay.sh` registers it with any MXIP. Hosting, settings and limits:
`clients/orbit-pay/README.md`.

## Demo console (M31, lab only)

A one-page web UI for non-technical demos of the local lab stack. Start the stack (`scripts/e2e/run.sh`), then
`make demo` and open http://localhost:8095. Each button plays one situation through the whole platform and explains
every step in plain words, ending with what the ledger journal recorded:

| Scenario | What the audience sees |
|---|---|
| Send a normal payment | Accepted at once (PENDING), sent to the bank, completed |
| Customer has too little money | Amount ending 999: the bank refuses, no money moves, FAILED |
| The bank answers too late | Amount ending 777: UNKNOWN, inquiry, COMPLETED; the late reply ignored |
| Partner sends it twice | Same request and key twice: one payment, one tracking number |
| Same request key, different amount | 202, then 422 |
| Request without credentials | 401 at the gateway |
| Two people must agree (M32) | A payment completes; the NGB simulator writes a settlement file (next file sequence, only that payment, +1.000 IQD); MXIP opens a FIELD_MISMATCH break. The presenter plays Sara (operator: acknowledges and proposes SETTLED on NGB's letter) and chooses who approves: Sara herself is refused (422, four-eyes), Omar approves (200), payment SETTLED, partner still COMPLETED |

It also shows whether each component answers, open breaks and the DR site mode (read token), and links to Grafana,
the Publisher, RabbitMQ and Jaeger. Standard library only (`tools/demo-console/server.py`, `index.html`); it uses the
per-run dev-only credentials in `deploy/compose/.e2e`, talks only to localhost, listens only on 127.0.0.1, refuses
cross-origin starts, and refuses to start without the lab files. Never point it at Dev, QA or production.
`python3 tools/demo-console/server.py --selftest [scenario ...]` runs scenarios headless (the four-eyes one clicks
Sara, Sara, then Omar, and passes only if Sara's own approval was refused). CI runs the six quick ones right after
`scripts/e2e/run.sh`, `four_eyes` just before the oracle (it takes the next settlement-file sequence, so it runs
after the cases that use fixed ones), and the unit tests in the contracts job. Tokens in the four-eyes scenario are
lab action tokens from the per-run dev key (operator ops.a, approvers ops.a and ops.b), bound to one action on one
break, valid 5 minutes. Running it in a lab also opens TIMING (not yet due) MISSING_IN_FILE breaks for other
completed payments that no settlement file has listed; the open-break count leaves those out.

**Remote demo through a tunnel** (for example ngrok to port 8095): actions (`POST` to start a run, reset, or choose)
are refused (403) from any origin other than `http://localhost:<port>` / `http://127.0.0.1:<port>`. Allow the tunnel's
exact origin with `DEMO_ALLOWED_ORIGINS=https://name.ngrok-free.dev make demo` (comma-separated, `scheme://host[:port]`;
no paths or wildcards; the console refuses to start on a malformed entry). Anyone who has the URL can then run the
lab scenarios, so stop the tunnel after the demo. The console links (Grafana, Publisher, RabbitMQ, Jaeger) point at
localhost, so the page hides them when it is not opened from localhost; a refused or failed action is shown on the
page instead of leaving the story on "Starting…". Step-by-step: `tools/demo-console/REMOTE_DEMO.md`.

### Between audiences: reset and presenter script (M33)

- **Prepare for the next audience** (button; `POST /api/reset`; `--selftest reset`): closes leftover demo breaks
  (FIELD_MISMATCH on payments with `op_payment_ref` `DEMO-...`) through the four-eyes flow from wherever they stopped
  (OPEN/ESCALATED: ops.a acknowledges; BANK_QUERY: bank answer; INVESTIGATING: ops.a proposes SETTLED on NGB's letter;
  PROPOSED: ops.b approves, never the proposer). Completed payments no settlement file has confirmed yet are settled
  with one NGB file at the next sequence that lists them all (the lab's missing tolerance is 0 days, so a payment left
  out of a file would become an OPEN MISSING_IN_FILE break; every demo file lists them for the same reason). It reports each step in
  plain words and lists anything left for a person (other break types, cases it could not close).
- **Presenter script** (`/script`, linked in the header): one printable A4 landscape page generated from the
  scenarios (what to press, what to say, what the audience should notice) plus the before-the-audience checklist.
- CI runs `--selftest reset_waiting` right after the first demo scenarios (payments waiting must exist before and none
  after), and `--selftest reset` after the four-eyes step: it leaves a demo case behind on purpose (the presenter walks
  away after Sara's proposal), then resets and passes only if no demo break and no TIMING break is left.

## Maven Central mirror in CI (M34)

Every Maven job uses `.github/actions/maven-mirror` (Google's public mirror of Maven Central) because
repo.maven.apache.org rate-limits shared CI egress. Change it with the repository variable `MAVEN_MIRROR_URL`
(`none` = Maven Central directly). Locally nothing changes: `MAVEN_MIRROR` is empty unless you export one, e.g.
`MAVEN_MIRROR=https://maven-central.storage-download.googleapis.com/maven2/ make build`.

## Release checklist

Work through it for every release to an environment beyond the lab; record the answers in the release ticket.

**1. Build and provenance**
- [ ] `ci` green on the release commit (all 7 jobs) and the last `nightly-soak` green on it or on a later commit
      without code changes (oracle O1–O32 PASS, no failed k6 checks).
- [ ] Images by digest, never by tag: `ghcr.io/<repo>/mxtl-ledger`, `ghcr.io/<repo>/mxtl-migrations`,
      `ghcr.io/<repo>/mi`, `ghcr.io/<repo>/mx-ops` from the `images` job of that commit, set in
      `deploy/environments/values-<env>.yaml`; cosign signatures verified
      (`cosign verify --certificate-identity-regexp '.*/xshan-coder-ai/mxip-int/.*' --certificate-oidc-issuer
      https://token.actions.githubusercontent.com <image>@<digest>`); SBOM and provenance attached; Trivy shows no
      fixable HIGH/CRITICAL.
- [ ] The webhook-signer image (`ghcr.io/<repo>/webhook-signer`, built, scanned and signed by the `images` job) pinned
      by digest in the values.
- [ ] Chart `deploy/helm/mxip` version and appVersion bumped (now 0.1.0 / 0.1.0); `helm lint` and the rendered
      manifests pass kubeconform; image digests set in the environment's values file, not on the command line.
- [ ] WSO2 images pinned to the subscription update level agreed for the release (MI 4.6.0, APIM 4.7.0; U27+ for
      the File connector, Q-001); the CApp built from the same commit.

**2. Database (Flyway, owner role, migrations Job before the app)**
- [ ] Back up / snapshot the ledger database; note the restore point.
- [ ] Apply in order, nothing skipped or edited: V1 ledger core, V2 app sequence grants, V3 webhook delivery, V4 fee
      saga and reconciliation, V5 reversals and poll slot, V6 break workflow, V7 corrections and approvals, V8
      operator identity and lost windows, V9 DR lost-window register, V10 DR site and runbook, V11 partner decimal
      profiles and outbox order, V12 CPR windows and webhook ops, V13 CPR window changes and probe, V14 dispatch
      trigger index and gate waiting line, V15 zero amounts on refused payments, V16 check of the rows from before V15.
- [ ] One transaction per migration (Flyway's default): never `-group=true` or `FLYWAY_GROUP=true`. V15 stops all use of
      `mx_transaction` for a moment. If a transaction is open on that table, V15 gives up after 1 s, so that payments
      behind it wait no longer than that (the ledger refuses a payment that waits 2 s for a lock). V16 reads the whole table while payments go on; its time grows with the table,
      so allow for it in Helm's `--timeout` (10 min in `scripts/dev-deploy.sh`), which also covers the migrations Job.
- [ ] If V15 fails with SQLSTATE 55P03 (`lock timeout`), nothing has changed and `flyway repair` is not needed. The Job
      tries once more by itself (`backoffLimit: 1`). If that fails too, find the open transaction in `pg_stat_activity`
      (oldest `xact_start`), let it end or have its owner end it, then run the same `helm upgrade` again. Migrations
      before V15 stay applied; Flyway continues at V15.
- [ ] If V16 fails, an old row breaks the amount rule: V15 stays, and new rows are still checked. Find the row, decide with
      the ledger's owner, then run the Job again.
- [ ] `flyway info` shows V1–V16 Success and the app role (`mxtl_app`) has only the grants the migrations give it.
- [ ] V11 seeds partner decimal profiles from current behaviour: review them for every onboarded partner.

**3. Secrets (Vault, synced by ESO into each namespace; never in images, Git or values)**
- [ ] P-005 conditions: etcd encryption at rest enabled for Secrets (`EncryptionConfiguration`, KMS or aescbc/secretbox)
      in every cluster; RBAC: only ESO's service account and the consuming workloads read Secrets in `mx-z1-dmz`,
      `mx-z2-int`, `mx-z3-core`, `mx-ops` (no human `get`/`list`); evidence attached to the release ticket.
- [ ] `mxip/mxtl/app` (db_password, rabbit_password) and `mxip/mxtl/owner` (db_owner_password, migrations only).
- [ ] `mxip/webhook-keys` (WEBHOOK_KEYS_<PARTNER>, newest first) for every partner with webhooks.
- [ ] `mxip/mi` (rabbit_password, keystore_password, truststore_password, coord_db_password).
- [ ] `mxip/cpr-wssec` (signing-key.pem PKCS#8, signing-cert.pem = the certificate CPR registered) and
      `mi.cprWsSec.keySecret` set; without it every CPR call fails closed.
- [ ] The approvals issuer public key (`approvals.publicKeySecret`, key issuer.pub.pem); without it every approval
      and every operations GET (read token, P-015) is refused. The IdP issues `ops-viewer` read tokens (≤ 15 min).
- [ ] The NGB settlement SFTP key (`ngbSftp.keySecret`) and NGB's host key in `ngbSftp.knownHostsConfigMap`.
- [ ] The CPR test permit (`MXTL_SAGA_CPRTESTPERMIT`) agreed with CPR (Q-065 (3)); empty means release at window end.
- [ ] Gateway JWT signing certificate exported to MI's truststore; partner client certificates registered (listener
      SSL-profile reload, F14).

**4. Configuration that must not keep its lab value**
- [ ] Recon tolerance, NGB holiday calendar (`MXTL_LOST_WINDOW_HOLIDAYS`), DR finality window, quote validity and resolution
      bound, CPR drain margin (15 min), overrun grace (30 min), not-before minimum (60 s): production values, not the
      compose overrides.
- [ ] `deploy/k8s/network-policies` applied unchanged (default deny); only the documented egress values opened;
      operations tooling runs in `mx-ops` (`ops.yaml`: egress DNS, `mxtl:8081`, APIM control plane only) and reaches
      MXTL on 8081 only (P-015); the `mx-ops-probe` CronJob is installed and green.
- [ ] Operator dashboards installed in `mx-observability` (`--set dashboards.enabled=true`) and the alerts' runbook
      links checked against them.
- [ ] Alert rules (`deploy/observability/alerts.yml`) loaded; `CprWindowOverrun`, `SettlementPullPoolBusy`,
      `DispatchGateLineStalled`, `DispatchDeadlineSweepStalled` and `ReceivedNotClaimed2m` routed to the on-call page.

**5. Decisions and open questions**
- Platform decisions P-005 (with its conditions, §3), P-007, P-013, P-014 and P-015 are Final (2026-12-16).
- [ ] P-001 (Java 21 + Spring Boot 4 for MXTL) is still Proposed: confirm before release.
- [ ] Open partner/agency questions that gate features: Q-051 reversal mechanism, Q-058 SFTP and private link,
      Q-065/Q-066 CPR (test permit, windows, inquiry), Q-001 File connector update level.

**6. Release and verification**
- [ ] Order: migrations Job → MXTL → MI CApp → APIM API revision (apictl, D-026 order for contract changes).
- [ ] Smoke: a payment through the gateway reaches COMPLETED; a fee quote returns; `/actuator/health/readiness` up;
      no `mx_cpr_window_overrun`, no DLQ growth.
- [ ] Rollback plan written: previous image digests and chart version; migrations are forward-only, so a rollback
      keeps the schema (each V is additive) and redeploys the previous app.
