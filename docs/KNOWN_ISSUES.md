# Known issues, unverified items and roadmap

## Verification status (updated 2026-12-14, M1)

Verified by **GitHub Actions on xshan-coder-ai/payx-int** (run 49224164199 and later), not only by source reading.

| Area | Result | Evidence |
|---|---|---|
| MXTL ledger: unit + Testcontainers IT (PostgreSQL 18, RabbitMQ 4) | Pass | `ledger` job: parallel same-key burst creates one payment; byte-identical replays; key reuse 422; per-client scope; duplicate reference; stale claim fenced; timeout → UNKNOWN |
| MI extension (JWT handler) | Pass | `mi` job: compiled against the MI 4.6.0 image's own Synapse/Axis2 jars; 4 tests incl. APIM standard-Base64 tokens |
| MI CAR build | Pass | `mi` job: vscode-car-plugin 5.4.21 |
| Architecture lint | Pass | DB access, script mediators, payload logging, `<filter>` without `<then>`, unpackaged registry keys, context without `{version}` |
| API contract | Pass | Spectral, custom money / idempotency rules |
| Helm, manifests | Pass | `helm lint`, `kubeconform` |
| **End to end** | **Pass, 350/350 k6 checks** | `e2e` job: compose (APIM 4.7.0, MI 4.6.0, MXTL, PostgreSQL, RabbitMQ, NGB mock) → backend JWT on → gateway cert exported → API imported with apictl and published → DevPortal app, subscription, client-credentials token → k6: 202 PENDING, byte-identical replay, key reuse 422, missing key 400, payment reaches COMPLETED with `ngb_ref` |

## Defects found and fixed in M1

Source review (pass 1): Boot 4 RabbitMQ starter; IT Flyway credentials; IT pool size; ledger command URL encoding (`{+…}`); poison messages discarded without an error exchange; version placeholders; MI Dockerfile path.

CI and e2e (pass 2):

| # | Defect | Found by | Fix |
|---|---|---|---|
| 1 | Synapse 4.1.0-wso2v48 / Axis2 1.6.1-wso2v127 not on any public Maven repo | `mi` job | `install-mi-provided-jars.sh` installs them from `wso2/wso2mi:4.6.0` |
| 2 | vscode-car-plugin needs `axiom 1.2.11.wso2v4`, no longer published | `mi` job | Shim from the MI image (plugin uses axiom-impl 1.2.20 directly) |
| 3 | APIM gateway signs backend JWT with **standard** Base64; verifier read base64url only | carbon-apimgt source | Verifier accepts both alphabets; test vector |
| 4 | Ledger image build stage had no Maven | `e2e` | `maven:3.9-eclipse-temurin-21` |
| 5 | `<filter>` with only `<else>` → "Unknown mediator else", whole CApp rolled back | `e2e` (MI log) | `<then/>` added; lint rule |
| 6 | Request schema not packaged (registry resources need `resources/registry/artifact.xml`) | `e2e` (MI log) | `artifact.xml`; lint rule |
| 7 | `context="/payments"` with `version-type="context"`: Synapse substitutes only `{version}`, so every resource saw `/v1/...` → 404 | `e2e` probes | `context="/payments/{version}"`; lint rule |
| 8 | JWT handler 401 echoed the caller's request body | `e2e` probes | 401 with no body + `WWW-Authenticate` |
| 9 | `application/problem+json` rendered as XML by MI | `e2e` | Custom JSON formatter/builder in both TOMLs |
| 10 | MXTL OTLP export 404 (`OTEL_EXPORTER_OTLP_ENDPOINT` held a `/v1/traces` URL) | `e2e` logs | Base URL in env; per-signal URLs in Spring config; collector metrics pipeline |
| 11 | Explicit sequence grants for the least-privilege app role | review during e2e | `V2__app_sequence_grants.sql` |
| 12 | `trivy-action@0.33.1` tag does not exist; `deploy-dev` would queue forever without the `mx-dev` runner | `images` job | `v0.36.0`; deploy gated on `vars.DEV_DEPLOY_ENABLED` |
| 13 | Trivy gate: HIGH CVE-2026-136270 (glibc `libc-bin`, fixed in 2.39-0ubuntu8.13) in the Temurin base | `images` job | OS security upgrade in the ledger runtime stage |

No payment rule changed (D-011, D-015, D-016, D-021 untouched; the e2e asserts them).

## Open items

- Flyway: Boot 4.2 manages Flyway 12.11; the migration images still use `flyway/flyway:11-alpine`. Plain SQL works on both; align after confirming the 12.x image tag.
- `deploy/compose/mi/deployment.local.toml` mounts at `/home/wso2carbon/wso2mi-4.6.0/conf` (layout per the product's Docker distribution; confirm on the image).
- e2e uses a **local API variant**: no partner mTLS, no partner role, scopes stripped from `api.yaml` and the OpenAPI definition, gateway → MI over plain HTTP inside compose. Scope enforcement and partner mTLS are therefore not covered by e2e yet (M4).
- Two WSO2 build inputs are taken from the MI image rather than a Maven repository (Synapse/Axis2 provided jars, the CAR plugin's axiom dependency). Replace with WSO2's subscription Nexus once available.
- The images job (build, Trivy, cosign) runs only on `main`; `deploy-dev` stays off until a self-hosted `mx-dev` runner exists and `DEV_DEPLOY_ENABLED=true`.

## Gaps (not implemented in v0.1)

1. Webhook delivery (signing service + MI flow); queue and event exist.
2. CPR permit-fee saga.
3. Settlement and reconciliation (SFTP file, SETTLED / RECON_EXCEPTION).
4. Reversals.
5. APIM Kubernetes values (Pattern 3) via `wso2/helm-apim`.
6. DR (D-CH33-1/2/3).
7. Payment-invariant oracle job (TBL-CH57-05).
8. Outbox relay confirms one message at a time.
9. Per-partner decimal profiles (D-CH35-1).

## Roadmap

| Milestone | Content | Exit criteria |
|---|---|---|
| M1 Build green | CI green on GitHub; compose stack up; API imported; smoke passes | **Done 2026-12-14** (images job: see run status) |
| M2 LAB-3 parity | Toxiproxy faults; Case A/B/C drills; oracle job | Zero oracle breaks over 1,000 faulted runs |
| M3 Webhooks | Signing service, MI webhook flow | T27 set |
| M4 APIM on Kubernetes | Pattern 3 values, Key Manager, partner mTLS | Staging token/quota/mTLS tests |
| M5 CPR + reconciliation | Saga, settlement import | LAB-4/LAB-5 |
