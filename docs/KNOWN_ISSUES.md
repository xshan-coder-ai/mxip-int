# Known issues, unverified items and roadmap

## Verification status (updated 2026-12-18, M37; M1 baseline below)

Verified by **GitHub Actions on xshan-coder-ai/mxip-int** (formerly payx-int) (run 49224164199 and later), not only by source reading.

| Area | Result | Evidence |
|---|---|---|
| MXTL ledger: unit + Testcontainers IT (PostgreSQL 18, RabbitMQ 4) | Pass | `ledger` job: parallel same-key burst creates one payment; byte-identical replays; key reuse 422; per-client scope; duplicate reference; stale claim fenced; timeout → UNKNOWN |
| MI extension (JWT handler) | Pass | `mi` job: compiled against the MI 4.6.0 image's own Synapse/Axis2 jars; 4 tests incl. APIM standard-Base64 tokens |
| MI CAR build | Pass | `mi` job: vscode-car-plugin 5.4.21 |
| Architecture lint | Pass | DB access, script mediators, payload logging, `<filter>` without `<then>`, unpackaged registry keys, context without `{version}` |
| API contract | Pass | Spectral, custom money / idempotency rules |
| Helm, manifests | Pass | `helm lint`, `kubeconform`; since M37 `tests/ci/check_chart_render.py` (P-016 hook ordering, PDB per environment) |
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

## CI health report (failures in main CI and the nightly since M26, updated 2026-12-18, M35)

Every failed run or re-run attempt on main since M26 (ba43c24), from the GitHub API, sorted by cause. "Flake" means
the failure came from outside the code under test; the defects found by CI in the same period are listed below it.

| Flake | Seen in (run, job) | Fix | Status |
|---|---|---|---|
| Maven Central HTTP 429 / parent POM not resolvable | nightly 49800628082, 49833339691 soak image build; ci 50011548645 ledger + kind image build; nightly 50195018890 finality image build; ci 50213384317 ledger; ci 50233475330 e2e and nightly 50233484804 finality image builds (run together) | M30 retry with backoff and `-U` in the ledger Dockerfile; M34 `.github/actions/maven-mirror` (Google's mirror of Central for every Maven job and the ledger image build; `MAVEN_MIRROR_URL`, `none` = off) | **Fixed.** No 429 since: ci 50243861134 and nightly 50243877872 ran together, green |
| Ubuntu apt mirror mid-sync (index hash mismatch) | ci 49845061517 kind job, `webhook-signer` image build | M30: ledger and signer Dockerfiles retry `apt-get update` 4 times; mx-ops `apk upgrade` retries | **Fixed.** Not seen since |
| APIM revision race on import (400 900350 "Can not create API Revision", then 409 on retry) | ci 50004451189 kind job, Permit Fees API | M30: k8s-e2e imports with `--update --rotate-revision` and retries; M35: the same helper (`scripts/ci/apictl-retry.sh`, 5 tries with growing backoff, Publish until indexed) used by `scripts/dev-deploy.sh`, so `deploy-dev` has it too; unit test in the contracts job | **Fixed** in kind (not seen since); Dev path unexercised until a runner takes `deploy-dev` |
| RabbitMQ `rabbitmq_prelaunch` `.erlang.cookie` permission error in kind | ci 49483761149 (M11; not in the M26–M34 failures) | M35: the readiness probe's CLI (root, `HOME=/var/lib/rabbitmq`) could write a root-owned 0400 cookie before the broker did. The cookie now comes from a per-run dev-only Secret, copied by an init container (owner rabbitmq, mode 0400) into the broker's data volume before broker and probe start; k8s-e2e asserts `rabbitmq 400` | **Fixed** (a race, so absence of recent failures did not prove it gone) |
| `deploy-dev` queued with no runner | dispatch 49955916673, 49962594407, 49973867723, 49998746310, 50004451189, 50012442127, 50023672408; probes 49982321287, 49998729746 | Not a CI defect: no self-hosted runner with `self-hosted, mx-dev` takes jobs from this repository (M30). `scripts/dev-deploy.sh` deploys by hand | **Open** (infrastructure) |

Defects CI found in the same period (real failures, fixed in code, not flakes): Trivy HIGH on the new `mx-ops` image
(ci 49760234795, 49947027424; `apk upgrade`, sqlite-libs CVE-2026-119586); `soak.sh` arithmetic on a `sat0` label
(nightly 49723442636); oracle O24 out-of-order outbox break (nightly 49764666870; fixed in M26, stress-tested in M27);
demo console settlement-file name regex (ci 50213384317, M32).

## M38 Quarantined files and the second pass, DR hold in Helm, fee-saga review exits, CPR-window strand, Tomcat CVE and Boot 4.2.1 (2026-12-21 to 2026-12-22, closed)

- **Closed 2026-12-22.** Everything below is on `main`, and every `ci` job is green on the last code commit
  `0012374` (run 51076373468), Dev deploy skipped as before (M30). In order:
  1. P-017: an earlier QUARANTINED file blocks the second pass only within the missing tolerance (`16a9b01`).
  2. Stale Javadoc fixed and `docs/ARCHITECTURE.md` aligned with the code walkthrough (`16a9b01`).
  3. DR site hold settable in the Helm chart: `mxtl.dr.siteHoldOnStart`, overlay `values-dr-site.yaml` (`2b4a773`).
  4. P-018: a refused reversal leaves the fee saga in MANUAL_REVIEW (`d94845f`), pinned by a test (`7c23eaa`) that
     exposed the `resolve` bug with a held step, fixed in `d2e982f`.
  5. CPR-window holds of sagas that cannot claim are kept for `resolve`; the gauge counts only releasable holds
     (`2a8a1da`).
  6. Trivy CRITICAL CVE-2026-118028: Tomcat 11.0.30 override (`cc93488`), then Spring Boot 4.2.1, which manages it,
     with the override removed (`0012374`).
- One limit remains (below).


- **Quarantined files and the second pass (P-017).** The missing-in-file check ignored an earlier QUARANTINED file
  (the query checked HELD only, though its comment named both). It now waits for such a file while the file is within
  the missing tolerance of the business date (received date, as the file has no parsed business date), and stops
  waiting after that. New `SecondPassQuarantineIT` covers both sides of the boundary.
- **Comments brought up to date:** `SagaService` (CPR windows are driven), `ReconService` (corrections and the DR
  re-read are built; `classify` is Java, not a database function), `DrRegisterService` (holds are enforced on accept,
  claim and re-drive).
- **`docs/ARCHITECTURE.md` aligned** with the walkthrough's section 4F: checksum mismatch stores nothing (422), quote
  cut-off starts when a window falls within quote validity plus the resolution bound, DR site hold needs
  `mxtl.dr.site-hold-on-start`, operations can confirm a reversal on NGB's letter, a refused reversal returns to
  COMPLETED or SETTLED, DR holds include the idempotency key, `mx_recon_classify`/`mx_resolve` are Java methods.
- **Verified in this workspace:** `make lint` (architecture lint, Spectral: 0 errors, one existing warning).
- **Not run in this workspace:** `make test`: Maven Central and the CI mirror are both blocked by this workspace's
  network settings, so the ledger build and `SecondPassQuarantineIT` run in CI only.
- **Verified in CI 50738092900 (`2d00532`, contains `16a9b01`):** every job green, Dev deploy skipped. MXTL ledger
  (unit + Testcontainers, `SecondPassQuarantineIT` included); End-to-end: saga F1-F5 and reconciliation R1-R5,
  reversals V1-V5, breaks X1-X8, corrections and approvers A1/C1-C4, DR register G1-G4, the DR failover drill S0-S6
  and the oracle on DC1 and on DC2; Kubernetes e2e (kind). The two earlier runs with this commit were cancelled by
  later pushes (`concurrency: cancel-in-progress`), not failed.
- **DR site hold in the Helm chart (closed the first M38 limit).** `mxtl.dr.siteHoldOnStart` (default `false`) is
  always rendered as `MXTL_DR_SITE_HOLD_ON_START` on the mxtl container. A DR site layers the new overlay
  `deploy/environments/values-dr-site.yaml` on its environment's file (`deploy/environments/README.md`).
  `tests/ci/check_chart_render.py` fails a render where the variable is missing, set twice, or not the expected value
  (`false` by default, `--dr-site-hold true` for the DR render); `deploy-lint` renders production plus the overlay and
  expects `true`, every other render (defaults, kind, dev, qa, prod, the Dev dry run) expects `false`.
- **Verified in this workspace (Helm part):** the checker against hand-written renders: `false` and `true` (with
  `--dr-site-hold true`) pass; the wrong value either way, a missing variable, a duplicate, an unquoted boolean and a
  bad flag value each fail with a named cause; `--show` prints the value. Workflow YAML parses; `make lint`.
- **Not run in this workspace (Helm part):** `helm lint`/`helm template` (Helm's download host is blocked here); the
  template line runs in CI's `deploy-lint` only.
- **Verified in CI 50759960250 (`2b4a773`, the Helm part):** every job green, Dev deploy skipped. Helm + manifests:
  `helm lint`, the defaults, kind, dev, qa and prod renders (DR site hold `false`), production plus
  `values-dr-site.yaml` (`true`), the Dev dry run and kubeconform; MXTL ledger (unit + Testcontainers); End-to-end
  (all case steps and the oracle on DC1 and DC2); Kubernetes e2e (kind); images built, scanned and signed.
- **Refused reversal and the fee saga (P-018).** Decided: a saga moved to MANUAL_REVIEW by a reversal request stays
  there after NGB refuses, as after a break resolved back to COMPLETED or SETTLED; people take it out with the
  four-eyes `resolve` on CPR's written answer. No code change (calling `onPaymentState` from `refuse` would be a no-op).
  Pinned by `ReversalIT.refusedReversalLeavesTheFeeSagaInManualReviewUntilResolved` (request → MANUAL_REVIEW, step
  HELD; refusal and a timer tick change nothing; `resolve` refuses one person or no evidence; `NOT_RECORDED` → PAID
  with a new DUE REGISTER step, attempt 2, its event in the outbox). Runs in CI only (Maven is blocked here).
- **`resolve` with a held step (bug, fixed).** The first CI run of that test (50873895662, `7c23eaa`) failed:
  `resolve NOT_RECORDED` on a MANUAL_REVIEW saga with a HELD step threw `DuplicateKeyException` on
  `mx_one_live_step`, so no saga held by a payment correction or the review clock could be resolved that way.
  `SagaService.resolve` now retires unsent steps (DUE or HELD → DONE, outcome `RESOLVED_<decision>`, journal
  `STEP_RETIRED`) before it applies the decision (`SagaRepository.retireUnsentSteps`). No other test or e2e case
  resolved a saga with a held step, which is why it went unseen.
- **Verified in CI 50875049004 (`d2e982f`):** MXTL ledger green: `ReversalIT` 8/8 with the P-018 test, 69 integration
  tests, 0 failures.
- **Verified in CI 50875914883 (`94190b0`, the first completed run containing `d2e982f`):** every job green, Dev
  deploy skipped, including End-to-end and Kubernetes e2e (kind).
- **CPR-window steps of sagas that cannot claim (closed the M38 limit).** The window end released every `CPR_WINDOW`
  hold to DUE, including a step whose saga had gone to MANUAL_REVIEW meanwhile (review clock, payment correction): it
  could not run, was re-driven while it waited, kept the gate's "pending" check true (test-permit probes, and an
  overrun escalation past the grace) and counted in `mx_cpr_held_steps` (alert `CprStepsHeldLong`). `CprWindowService`
  now, once CPR is open and before the gate decides, relabels such a hold `SAGA_NOT_RUNNABLE` (journal
  `STEP_KEPT_HELD` with the saga state; step stays HELD, version unchanged) and releases only steps of PAID or
  LATE_REG_REQUESTED sagas; `mx_cpr_held_steps` counts only the window holds it will release. `resolve` retires the
  kept step (P-018). New case `CprWindowIT.windowEndDoesNotReleaseAStepWhoseSagaCannotClaim`: held in a window, saga
  to MANUAL_REVIEW, gauge 0 while closed; at the end gate `OPEN`, step HELD `SAGA_NOT_RUNNABLE`, no step event, no
  `STEP_RELEASED`, one `STEP_KEPT_HELD` across ticks, claim 409; `resolve NOT_RECORDED` retires it and a new step runs.
- **Trivy: CRITICAL CVE-2026-118028 in Tomcat (fixed).** From CI 51020603983 (`3d6d324`) every `ci` run failed
  `Build, scan, sign images` on `tomcat-embed-core` 11.0.27 in the MXTL image (Boot 4.2.0's managed version; fixed in
  11.0.29), so no image was built, signed or deployable. `services/mxtl-ledger/pom.xml` now sets
  `tomcat.version` 11.0.30, the version Boot 4.2.1 manages (one property, moves only Tomcat; the Boot patch would move
  every managed dependency). Drop the override when the parent moves to 4.2.1 or later. Only the MXTL scan had run in
  the failing runs (the steps run in order), so webhook-signer and mx-ops had no result until the fix.
- **Verified in CI 51068909582 (`2ab18b5`, contains the fix `cc93488`):** every job green, Dev deploy skipped. MXTL
  ledger (70 integration tests); End-to-end; Kubernetes e2e; `Build, scan, sign images`: MXTL image scanned with
  `tomcat-embed-core-11.0.30` and no HIGH/CRITICAL finding with a fix, webhook-signer and mx-ops scans green, images
  signed. The run on `cc93488` itself (51066589519) was cancelled by the harness push `2ab18b5`; its ledger job had
  passed.
- **Spring Boot 4.2.0 → 4.2.1; Tomcat override removed.** The MXTL parent is 4.2.1, which manages Tomcat 11.0.30
  itself, so the `tomcat.version` override is gone. Managed versions that change for libraries MXTL uses (from Boot's
  `spring-boot-dependencies` at the v4.2.0 and v4.2.1 tags): PostgreSQL JDBC 42.7.14 → 42.7.15, Jackson 3.1.8 → 3.1.9
  (Jackson 2 annotations 2.21.8 → 2.21.9), Micrometer 1.18.0 → 1.18.1, Micrometer Tracing 1.8.0 → 1.8.1, Spring AMQP
  4.2.0 → 4.2.1, Spring Framework 7.1.0 → 7.1.1, Logback 1.6.6 → 1.6.8, Netty 4.2.20 → 4.2.22 (in the image as a
  transitive dependency), Tomcat 11.0.27 → 11.0.30 (all patch releases). Unchanged: Flyway 12.11.0, RabbitMQ Java
  client 5.37.1, OpenTelemetry 1.68.0, HikariCP 7.1.0, Hibernate Validator, SLF4J 2.0.20, Testcontainers 2.0.5. 34
  managed libraries change in all; the others (Hibernate ORM, Jetty, Kafka, Batch, Security, …) are not among the
  MXTL image's jars (checked against the Trivy jar list of CI 51020603983).
- **Verified in CI 51076373468 (`0012374`, Boot 4.2.1):** every job green, Dev deploy skipped: MXTL ledger (unit +
  Testcontainers), End-to-end, Kubernetes e2e, and `Build, scan, sign images` (MXTL, webhook-signer and mx-ops scans
  green with Tomcat 11.0.30 from Boot's own management, images signed). `PROJECT_CONTEXT.md` stack line corrected (it still said Boot 4.0).

### M38 limits
- A saga in MANUAL_REVIEW after a refused reversal or a resolved break needs CPR's written answer to leave it, even
  when nothing happened at CPR (P-018 costs).

## M37 First-install migration trap, replica-following PDB, alert test coverage (2026-12-18)

- **First Dev install would have failed (P-016).** The migration Job is a `pre-install,pre-upgrade` hook and reads
  Secret `mxtl-owner`; with ExternalSecrets on, that Secret came from a normal-resource ExternalSecret, which Helm
  creates only after the pre-install hooks. A first install therefore waited out `--timeout` (10 min in
  `scripts/dev-deploy.sh`) and rolled back. Kind runs with `externalSecrets: false` and a hand-made Secret, so CI never
  saw it. Found by reading (study plan, Appendix D W10.4). Fix: the `mxtl-owner` ExternalSecret is now a hook with
  weight -5 (Job 0), `before-hook-creation`, and `target.creationPolicy: Orphan` so recreating it on upgrades keeps the
  Secret. Decision P-016 (Final, approved 2026-12-18; merged to main in PR #2).
- **PDB blocked node drains in Dev.** Dev runs MXTL at 2 replicas without HPA while the PDB was fixed at
  `minAvailable: 2` (zero allowed disruptions). The PDB now follows the replica floor (HPA `minReplicas` when enabled,
  else `replicas`): `minAvailable` = floor − 1, or `maxUnavailable: 1` for a single replica. Dev renders
  `minAvailable: 1`; QA and production stay at 2; kind gets `maxUnavailable: 1`.
- **Four alerts had no unit test** (`SettlementPullPoolBusy`, `SettlementPullFailing`, `ParkedMessages`,
  `LedgerErrorRate`). `tests/alerts/settlement-and-errors.test.yml` covers them (firing, not firing, label sets,
  a 700101 series that must not page as pool-busy, a sub-1 % error rate); every rule in `alerts.yml` now has a test.
- **New checks:** `scripts/k8s-e2e/p016-first-install.sh` (kind e2e step 4b: ESO with the Fake provider, fresh
  install in a throwaway namespace, then an upgrade) and `tests/ci/check_chart_render.py` (in `deploy-lint`: owner
  ExternalSecret hook ordering, delete policy and `Orphan`; PDB per environment; no PDB with `minAvailable` >= replicas).
- **Verified in this workspace:** the render checker against hand-written renders (the new shape passes; the old
  chart's ExternalSecret, an `Owner` policy, `minAvailable` = replicas and a wrong expected PDB each fail with a named
  cause); every expected annotation and severity in the new promtool tests equals the rule's; YAML and shell syntax.
- **Not run in this workspace:** `helm lint`/`helm template` (Helm's download host is blocked here), promtool (refused
  by the workspace's safety policy), kind and ESO locally. **Verified in CI 50326154062 (PR #2):** `deploy-lint`
  green: `helm lint` clean; `check_chart_render` OK on the default (PDB minAvailable 2), kind (maxUnavailable 1, no
  owner ExternalSecret), dev (minAvailable 1), qa and prod (minAvailable 2) renders, owner ExternalSecret a hook in all
  ExternalSecret renders; kubeconform 107 valid, 0 invalid; promtool `SUCCESS: 20 rules found` and 4/4 test files
  `SUCCESS`. `k8s-e2e` green: step 4b "fresh install deployed; mxtl-owner written by ESO (no owner); 14/14
  migrations applied as mxtl_owner", "upgrade deployed; ExternalSecret recreated, Secret <uid> kept", then the full
  run (all NEG/CTRL probes as before) `k8s-e2e PASSED`; MXTL ledger, MI and contract jobs green.

### M37 limits
- ESO's chart version is unpinned in the kind check (`ESO_CHART_VERSION` pins it); the check fails with a named cause if
  the installed ESO does not serve `external-secrets.io/v1`.
- Hook resources are not release-tracked: `helm uninstall mxip-core` leaves the `mxtl-owner` ExternalSecret and Secret.
- A release installed before M37 (none is known: Dev was never deployed) would, on its first upgrade, see Helm delete
  the old normal-resource `mxtl-owner` ExternalSecret at the end (it left the release manifest), which is the hook's
  name; the Secret stays (Orphan) but stops refreshing until the next upgrade recreates the hook. Upgrade twice, or
  delete that ExternalSecret before the first upgrade.
- The Dev values still enable no `mi.egress` rules, so Dev MI cannot reach the SFTP and CPR simulators through
  default-deny until CIDRs or peers are set (unchanged, see M30).

## M36 Demo console behind a tunnel (2026-12-18)

- Found on a remote demo through ngrok: every action (`POST` run, reset, choose) was refused with 403 (origin was the
  tunnel, not localhost), the page then polled `/api/runs/undefined` forever on "Starting…", and the "Look deeper"
  links pointed at the viewer's own localhost.
- Fix: `DEMO_ALLOWED_ORIGINS` (exact origins, comma-separated; localhost on the port is always allowed; malformed
  entries stop the console at start). `/api/links` marks `local_only`; the page hides those unless opened from
  localhost. A refused or failed start, poll or choice is shown on the page and stops polling.
- Verified: 42 unit tests (36 before + tunnel origin refused by default and accepted when configured, look-alike
  origin refused, localhost default, `local_only`, origin parsing, start refused on a bad entry, page checks); page
  driven in headless Chrome against the fake lab (refused from an unlisted host with the message shown and no
  `undefined` polls; accepted when listed; links hidden off localhost, shown on localhost). CI 50275784080 green on
  the branch (live demo self-test included). Live lab through the ngrok URL with `DEMO_ALLOWED_ORIGINS` set: all 7
  scenarios "The platform behaved exactly as designed" (four-eyes: Sara proposes, Sara's own approval, Omar
  approves), reset "Ready for the next audience" (0 open breaks), links card hidden.
- Limits: with a tunnel origin allowed, anyone holding the URL can run lab scenarios and reset; stop the tunnel after
  the demo. The console links stay localhost-only (one free ngrok endpoint).

## M35 CI flake hardening (2026-12-18)

- **kind RabbitMQ cookie:** `tests/k8s/manifests/data.yaml` gives the broker a deterministic Erlang cookie from the
  per-run Secret `rabbitmq-erlang-cookie` (created by `scripts/k8s-e2e/run.sh` with `openssl rand`, dev-only), placed
  by an init container with owner rabbitmq and mode 0400 in an `emptyDir` at `/var/lib/rabbitmq`. Cause and evidence
  in the CI health report above. `run.sh` fails unless the cookie in the pod is `rabbitmq 400`.
- **APIM import in `deploy-dev`:** new `scripts/ci/apictl-retry.sh` (`apim_import`, `apim_publish`) replaces the
  separate loops in `scripts/k8s-e2e/run.sh` and `scripts/dev-deploy.sh`. Dev now gets 5 tries with growing backoff
  (was 3 at a fixed 6 s) and also publishes the API after the import (a first import into Dev left it CREATED).
  `tests/ci/test_apictl_retry.sh` (8 cases: first try, race then success, gives up, try count, publish ok, already
  published, published after indexing, gives up) runs in the contracts job.
- Production manifests, Helm chart and NetworkPolicies are unchanged; the compose lab's RabbitMQ is unchanged (its
  health check first runs after 10 s, when the broker has written its cookie).
- **Verified:** main CI 50257050085 and nightly 50257057712 started together on 7098c8a, both green on the first
  attempt (no reruns). Kind log: `RabbitMQ Erlang cookie: rabbitmq 400`, both APIs imported and published through
  `apim_import`/`apim_publish`, k8s-e2e PASSED; helper self-test 8/8 in the contracts job; `dev-deploy.sh` dry run
  prints the import and publish steps. The Dev import itself still waits for a runner (or a by-hand run).

## M34 Demo reset on payments waiting for a bank file; Maven Central mirror in CI (2026-12-18)

- **Correction of M32/M33.** The lab runs with `MXTL_RECON_MISSING_TOLERANCE_DAYS: "0"`, so TIMING breaks cannot
  occur there: a completed payment left out of a settlement file becomes an OPEN MISSING_IN_FILE break at once and
  the payment goes to RECON_EXCEPTION. The M32 four-eyes file (`only` = the demo payment) would therefore have set
  aside every other unsettled payment in a fresh lab (CI did not show it: earlier cases leave HELD files, which skip
  the missing pass). Fixed: every demo file lists all completed payments no file has confirmed (`only` = those plus
  the demo payment; SQL: COMPLETED, unflagged, no POST record), so none is set aside.
- The reset's bank-file step now settles those **waiting payments** (the state a lab can really be in) with one NGB
  file at the next sequence, and still reports TIMING breaks if a lab ever has them. New live CI step right after the
  first demo scenarios, `--selftest reset_waiting`: it requires payments waiting before (the k6 and demo payments)
  and none after (run 50243861134: 57 waiting payments before, all settled by NGB_MX_SETTLE_20261218_0001.csv, PASS; saga-recon and reversal cases passed on computed sequences; oracle PASS).
- `saga-recon-cases.sh` and `reversal-cases.sh` compute the next file sequence (as `dr-cases.sh` and
  `lost-window-cases.sh` already did) instead of fixed 1, 2, 3, because the demo console may have used earlier ones.
- **Maven Central 429s.** New composite action `.github/actions/maven-mirror` points Maven Central at Google's public
  mirror (`https://maven-central.storage-download.googleapis.com/maven2/`) for every Maven job in `ci.yml` and
  `nightly-soak.yml` (`~/.m2/settings.xml`), and passes it to the ledger image build (`MAVEN_MIRROR` build arg via
  compose and build-push-action; empty = Maven Central, so local builds are unchanged). Repository variable
  `MAVEN_MIRROR_URL` switches it, `none` turns it off. The Dockerfile's retry stays as a second line of defence.
  Verified by running main CI and the nightly at the same time (main CI 50243861134 and nightly 50243877872 started together, both green, image builds included).
- Verified locally: 36 unit tests (waiting payments listed and settled, four-eyes file lists them, TIMING-only state
  reported, `reset_waiting` needs waiting payments). The mirror URL is not reachable from the development sandbox
  (agent proxy), so CI is its first real use.

## M33 Demo console: reset between audiences and presenter script (2026-12-18)

- "Prepare for the next audience" closes leftover demo cases with the four-eyes flow from their current state and
  lets a complete NGB settlement file (next sequence) match the TIMING breaks; plain-language report; `/script` gives
  a one-page printable presenter script generated from the scenarios.
- Verified: 33 unit tests (reset from every open state, never approving as the proposer, a complete file without
  `only`, other break types left for a person, nothing-to-do writes no file, the selftest leaves then tidies; script
  covers every scenario); headless Chrome (reset story, script page prints on one A4 page); live CI step
  "Demo console reset on the live stack" (run 50229422859: left case 77 PROPOSED, closed it as ops.b, PASS; oracle
  PASS after it).
- Limits: lab only. The complete file lists every posting the simulator has made, so earlier settled payments appear
  again as REPEAT records (expected); other break types are reported, not closed. In CI no TIMING break existed when
  the reset ran (earlier cases leave HELD files, which skip the missing-in-file pass), so the complete-file path is
  verified by unit tests only, not yet on the live stack.

## M32 Demo console: four-eyes scenario (2026-12-18)

- New scenario "Two people must agree": a fresh payment, an NGB settlement file with only that payment at +1.000 IQD
  (next regular file sequence of the year, so it is STAGED, not HELD), a FIELD_MISMATCH break; the presenter plays
  Sara (acknowledge, propose SETTLED on NGB's letter) and picks the approver in the page. Sara approving her own fix is
  refused (422); Omar approves (200); payment SETTLED, partner COMPLETED. The page pauses with choice buttons
  (`POST /api/runs/<id>/choose/<choice>`, same origin only).
- Verified: 24 unit tests (the fake lab enforces token action and target and the 422 rule; the selftest fails if the
  refusal was skipped; presenter clicks drive the story); headless Chrome against the fake lab; live run in CI step
  "Demo console four-eyes scenario on the live stack" (run 50216493185 PASS; the first live run, 50213384317, caught the NGB file-name format and was fixed in 345849d).
- Limits: lab only. Each run consumes one settlement-file sequence number and leaves TIMING breaks for other
  unlisted completed payments (left out of the open-break count). In CI it must run after the cases that use fixed
  file sequences.

## M31 Demo console (2026-12-17)

- `tools/demo-console`: a lab-only web UI for non-technical demos (DEVELOPMENT.md "Demo console"): six scenarios
  narrated in plain words from the partner status and the ledger journal, component health, open breaks and DR mode,
  links to the consoles. `make demo`, http://localhost:8095.
- Verified: 17 unit tests (scenarios on a fake lab, RS256 read token checked with openssl, CSP, no `innerHTML`,
  cross-origin start refused, localhost only, id validation before SQL); page checked in headless Chrome against
  the fake lab. The live-stack run is the CI step "Demo console scenarios on the live stack" (run 50120913981: all six PASS, oracle PASS; the late-bank story takes about 75 s, because the inquiry runs on a one-minute cycle).
- Limits: lab only by design (dev credentials from `deploy/compose/.e2e`). No four-eyes scenario yet: a break only
  exists after the settlement cases, so the console shows the open-break count read-only.

## M30 First Dev deploy attempt (2026-12-17)

**Result: the first `deploy-dev` run has not executed a step yet: no runner picked it up.**
- Push runs 49947027424 and 49951487864 skipped `deploy-dev`: the workflow does not see `DEV_DEPLOY_ENABLED == 'true'`.
  Likely cause: it was created as a variable of the `dev` environment. A job's `if:` is evaluated before the
  environment applies, so only a **repository** variable works there (Settings → Secrets and variables → Actions →
  Variables → Repository variables). Environment-scoped `DEV_API_URL`, `DEV_TOKEN_URL` and `DEV_APIM_URL` are fine:
  steps see them.
- Added `workflow_dispatch` input `deploy_dev` to `ci.yml`. Dispatch run 49955916673 (`deploy_dev=true`) built,
  scanned and signed all images, then `deploy-dev` stayed **queued for more than 16 minutes with no runner assigned**
  and no pending environment approval. No online runner has both labels `self-hosted` and `mx-dev`: the runner is
  offline, registered without the custom label `mx-dev`, or registered to another repository or organization group
  this repository cannot use. A re-queued dispatch run starts the deploy as soon as such a runner comes online.
- **Second attempt, 2026-12-17** (after the runner was reported online and `DEV_DEPLOY_ENABLED` moved to a repository
  variable): dispatch run 49962594407 (nightly 49969308578 green on the same commit) built, scanned and signed the images. `deploy-dev` was then queued with no runner
  assigned for more than 18 minutes before a cancel, and again for more than 20 minutes after `rerun --failed`. No
  environment approval was pending either time. The repository is owned by a **user account**, so only runners
  registered on `xshan-coder-ai/mxip-int` itself can take its jobs: a runner on another repository (for example one
  registered before the payx-int rename to a different repository) or one without the custom label `mx-dev` never
  matches. The job stays queued for up to 24 hours and starts as soon as a matching runner connects. Kind e2e passed on
  the rerun after a Maven Central parent-POM fetch failure.
- **Third attempt, 2026-12-17** (runner reported Idle with label `mx-dev` under mxip-int → Settings → Actions →
  Runners): run 49973867723 passed every test and image job, then `deploy-dev` stayed queued for over 20 minutes; a
  single-job rerun (job 154062136653) queued for another 8 minutes without a runner. New manual workflow
  `.github/workflows/runner-probe.yml` (no secrets) has a job on `[self-hosted]` alone and one on
  `[self-hosted, mx-dev]`: in run 49982321287 **both** stayed queued, so no self-hosted runner takes this repository's
  jobs at all, whatever its labels. The runner's service is not connected to GitHub (the Runners page can show the
  last state for a while), it was registered with a token for another repository, or its process is not running
  (`./run.sh` / `svc.sh status` on the host). Its `_diag/Runner_*.log` names the cause.
- **Fourth attempt, 2026-12-17** (runner reported `Listening for Jobs` and a passing `runner-probe`): no passing probe
  run exists in this repository. Probe runs 49982321287 and 49998729746 stayed queued (about 45 minutes for the second).
  Dispatch run 49998746310 (`deploy_dev=true`) passed all six test jobs and the images job; `deploy-dev` then queued
  with no runner. A probe that passes shows its run id and the runner name under this repository's Actions →
  runner-probe; if it passed elsewhere, that runner is registered to another repository.
- **Fifth attempt, 2026-12-17** (runner reported listening, probes reported passed): the API still shows probe runs
  49982321287 and 49998729746 as queued, not updated since 05:16 and 07:13 UTC. Dispatch run 50004451189 built and
  signed the images; `deploy-dev` queued again with no runner. Its kind e2e failed on an APIM race: the Permit Fees
  import got 400 900350 "Can not create API Revision" after creating the API, and the fallback import without
  `--update` then got 409. `scripts/k8s-e2e/run.sh` now retries the import up to 5 times with `--update
  --rotate-revision`. The rerun (50011548645) then failed earlier, on Maven Central 429 for the parent POM inside
  the ledger image build (second time that day); the ledger Dockerfile now retries `dependency:go-offline` 4 times with
  backoff and `-U`. Verified: ci 50012442127 (all test and image jobs green; `deploy-dev` queued over 35 minutes with
  no runner), nightly 50017664685 green.
- **Sixth attempt, 2026-12-17** (probe 49998729746 reported green with a runner name): the API at 10:35 UTC still
  returns that run and both its jobs as `queued` with no runner, last updated 07:13 UTC. Dispatch run 50023672408
  passed all six test jobs and the images job; `deploy-dev` queued from 10:18 UTC with no runner (17 minutes at the
  last check).
- **Seventh attempt, 2026-12-17** (probe 49998729746 reported completed with a runner name in the browser): at 11:34
  UTC the API still returned it and both its jobs as `queued`, no runner, last updated 07:13 UTC, while other runs in
  the same responses showed live progress. Dispatch run 50032954193: all test and image jobs green; `deploy-dev`
  queued from 11:04 UTC with no runner (40 minutes at the last check).
- **Alternate route (2026-12-17):** `scripts/dev-deploy.sh` runs the whole Dev deploy (signed digests, preflight,
  Helm, API import, fresh token, k6 smoke, post-deploy) from any machine whose kube context and network reach Dev, so
  the first Dev deploy no longer waits for the runner. The `deploy-dev` job now calls the same script with the digests
  from the images job. It resolves digests from `SHA=<main commit>` (docker buildx), checks the cosign signature
  (identity: ci.yml on main) when cosign is installed, and has `DRY_RUN=1` and `SKIP=<steps>`. Verified here: syntax,
  the dry run, refusal of a malformed digest and of missing tools; this workspace cannot reach GHCR or Dev, so the
  digest lookup and the live steps are untested.
- Fixed on the way (main CI was red at a7e7609):
  - The `webhook-signer` image build failed on an Ubuntu mirror serving a mismatched index during sync. The ledger and
    signer Dockerfiles now retry `apt-get update` 4 times and fail if all attempts fail.
  - Trivy failed the new `mx-ops` image on sqlite-libs CVE-2026-119586 (HIGH, fixed in 3.54.1-r1). The image now runs
    `apk upgrade` with retries, like the other images apply OS fixes. Images green in run 49951487864.
- **Dry run with the rendered Dev releases (M37, 2026-12-18).** `DRY_RUN=1` used to print only the Helm command lines.
  `scripts/dev-deploy.sh` now renders the three Dev releases with the exact deploy arguments (`helm template`, no
  cluster) and runs `tests/ci/check_chart_render.py --show` on mxip-core before any upgrade, dry run included. CI run
  50334645558 (PR #3, `deploy-lint`, placeholder digests, `SKIP=verify`) printed:
  `ExternalSecret/mxtl-owner hook=pre-install,pre-upgrade weight=-5 delete=before-hook-creation creationPolicy=Orphan`,
  `Job/mxtl-migrate-1 hook=pre-install,pre-upgrade weight=0 delete=before-hook-creation,hook-succeeded`,
  `PodDisruptionBudget/mxtl minAvailable=1 (Deployment replicas 2)`, the three `helm upgrade --install ... --atomic`
  lines with `values-dev.yaml` and the digests, then the API import, token, smoke and post-deploy commands, and
  `DRY RUN done (nothing changed)`. So the first Dev install would create `mxtl-owner` before the migration Job (P-016)
  and the Dev PDB allows a node drain. **Not shown yet:** the same dry run with `SHA=<main commit>` (digest lookup on
  GHCR with `docker buildx`, cosign verification), which needs a machine logged in to GHCR; this workspace has neither
  GHCR nor Dev access, and no machine that reaches Dev has run it. The render check needs `helm`, `python3` and PyYAML on
  the deploy machine, also with `DRY_RUN=1` (it stops with a named error otherwise).
- Preflight, Helm, the API import, the token, the smoke and the post-deploy checks are unchanged from M29 and still
  unconfirmed against Dev. Pull secret, ESO store, APIM env and egress CIDRs (`values-dev.yaml` still holds
  documentation ranges) can only be fixed after the first run reaches them.

## M29 Dev deploy checks (2026-12-16)

The first `deploy-dev` run has **not happened**: `DEV_DEPLOY_ENABLED` is not `true` (the job was skipped on main run
49823719764), and this session cannot read the repository's runners, secrets or variables (the proxy refuses those
API paths). Done instead, so the first run fails fast with a named cause or passes:
- **Fixed before the first run:** the job logged in with `apictl login dev` but never created the `dev` environment, so
  it would fail on a fresh runner (preflight now adds it from `vars.DEV_APIM_URL`); the APIM password went on apictl's
  command line (now `--password-stdin`).
- **Preflight** (`scripts/ci/dev-preflight.sh`, before Helm): cluster reachable, namespaces, zone NetworkPolicies,
  pull secret `mx-registry` (dockerconfigjson) in Z3/Z2/mx-ops, ClusterSecretStore `vault-mxip` Ready, apictl env.
- **Post-deploy** (`scripts/ci/dev-postdeploy.sh`, after the smoke): every ExternalSecret in Z3/Z2 Ready, Secret
  `mx-approvals` holds a public key at `issuer.pub.pem`, and the `mx-ops-probe` CronJob run now as a Job reports 8081
  open and 8080 blocked.
- **Exercised in CI:** the k8s-e2e runs the preflight after applying namespaces and policies (pull secret, store and
  apictl checks off: kind has none) and the post-deploy probe part (`CHECK_EXTERNAL_SECRETS=0`: kind has no ESO). The
  ExternalSecret and pull-secret branches run first in Dev.

### M29 limits
- Environment-specific fixes (registry, ESO store, APIM env) can only be confirmed on the first real Dev run; it needs
  the `mx-dev` runner, the `dev` environment with its secrets, and the variables `DEV_API_URL`, `DEV_TOKEN_URL`,
  `DEV_APIM_URL`, `DEV_DEPLOY_ENABLED=true`.

## M28 Environment values and the dev deploy (2026-12-16)

Closes the setup gaps the setup handbook found; D-011, D-015, D-016, D-021 unchanged; no service code changed.
- **`deploy/environments/values-{dev,qa,prod}.yaml`** (examples, no secrets): GHCR registry and repositories, images by
  digest (QA/prod placeholders), partner endpoints, egress CIDR placeholders, approvals ExternalSecret. CI
  (`deploy-lint`) renders each with ledger + signer, MI and mx-ops, checks the approvals ExternalSecret and the GHCR
  migrations image are there, and fails on a password or private key in the file.
- **Chart:** `mxtl.approvals.externalSecret.path` (optional) renders an ExternalSecret creating
  `approvals.publicKeySecret` (key `issuer.pub.pem`) from Vault; `mxtl.migrationsImage` makes the Flyway image's
  repository, tag and digest configurable (it was fixed to `mxip/mxtl-migrations` with the ledger's tag, so it could
  not come from GHCR or be pinned by digest).
- **`deploy-dev`:** uses `values-dev.yaml` and the digests output by the `images` job (ledger, migrations, MI, signer,
  mx-ops), installs `mxip-ops` too, mints a fresh partner token (`scripts/ci/partner-token.sh`) instead of the static
  `DEV_PARTNER_TOKEN`, and runs the k6 smoke with the partner's client certificate. The k8s-e2e mints its smoke token
  with the same script, so CI exercises it against a real APIM.
- **Images job:** now also builds, scans (Trivy) and signs `webhook-signer`, which no job published before.

### M28 limits
- `deploy-dev` has not run yet: it still needs the `mx-dev` runner and the Dev secrets and variables listed in
  `docs/DEVELOPMENT.md`.
- The QA and production files carry placeholders (`<...>`, documentation CIDRs 192.0.2.0/24, 198.51.100.0/24,
  203.0.113.0/24) until NGB and CPR answer Q-041, Q-050 and Q-058.

## M27 Outbox order stress (2026-12-16)

Keeps the M26 O24 fix honest; D-011, D-015, D-016, D-021 unchanged; no service change.
- **Nightly step** "Outbox order stress" (`scripts/e2e/order-stress.sh`, inputs `order_stress` 2400, `order_latency`
  uniform:20:150), after the soak and before the oracle: a burst of accepts straight to MXTL fills the gate's line
  (L = 8); eight outcomes finish at once and each pumps the oldest waiting payment, and the line outlasts the quick
  re-drive's 30 s, so its re-drives and pumps hit the same waiting payments.
- **Evidence the race window is exercised:** a `\watch 0.2` sampler on `pg_locks` counts the samples in which an
  inserter waited on the trigger-insert lock (advisory key 5573297251264442934); also reported: gate pumps, quick and
  D-021 re-drives, payments that got more than one extra trigger, gate line peak.
- **Fails on:** any pair of one payment's outbox rows published out of id order, any unpublished row, an extra attempt,
  NGB above L. The oracle then checks O24 (and O1–O32) over the whole run. Section in the soak summary.
- **Runs (3 nightlies on a0b4f44, all green, oracle PASS):**

| Nightly | Drain | Gate line peak | Gate pumps / quick re-drives | Payments with >1 extra trigger | Lock-wait samples | Out-of-order |
|---|---|---|---|---|---|---|
| 49787651422 | 70 s | 1,804 | 2,401 / 1,194 | 1,307 | 27 of 354 (max 6) | 0 |
| 49793996870 | 104 s | 1,905 | 2,453 / 2,087 | 1,436 | 38 of 526 (max 6) | 0 |
| 49800628082 | 86 s | 1,801 | 2,423 / 1,241 | 1,355 | 36 of 439 (max 6) | 0 |

  Run 3's soak job first failed on a Maven Central 429 while building (no test ran) and was re-run.

## M26 Operations tooling: mxops (2026-12-16)

P-015 follow-up; D-011, D-015, D-016, D-021 unchanged; MXTL and MI unchanged.
- **CLI** `tools/mx-ops/mxops.py` (stdlib Python, image `mx-ops`, non-root, read-only root): `get` (read token),
  `act` (operator + approver tokens that are set), `probe` (8081 open and 8080 closed, else exit 3). Tokens only from
  `MXOPS_*_TOKEN` or `MXOPS_*_TOKEN_FILE`; token-like arguments or bodies refused before anything is sent; tokens never
  printed. 6 unit tests in CI (`tools/mx-ops/test_mxops.py`).
- **Helm** `opsTools`: Job (one-shot args) and CronJob (default `probe`, every 15 min) in `mx-ops`, tokens from Secret
  `mx-ops-tokens` as files; no service-account token mounted. CI renders both and fails if a token env var is set
  directly.
- **NetworkPolicy** `deploy/k8s/network-policies/ops.yaml` (new): `mx-ops` default deny; egress only DNS, `mxtl:8081`,
  APIM control plane 9443 (apictl). With `mxtl-ingress` (M25), 8080 is now refused at both ends.
- **k8s-e2e** step 12b (kind, policies enforced): MXTL gets the operations IdP's public key (dev-only key per run); the
  chart's Job reads `GET /v1/dr/site` through 8081 with a read token from the Secret file (OPS-1); the CronJob's probe
  finds 8081 open and 8080 blocked (OPS-2); a Job posting an outcome (an MI path) through 8081 gets 404 (OPS-3). The
  existing control (MI-labelled pod → 8080 = 200) keeps the blocked result conclusive.
- **Images job:** `mx-ops` built with SBOM and provenance, Trivy-scanned and cosign-signed with the others. The first scan
  failed on 5 HIGH CVEs in pip's vendored msgpack/urllib3 and setuptools from the Python base image; the image now drops
  pip, setuptools and ensurepip (the CLI uses the standard library only).

- **Defect found by the scheduled nightly (49764666870, O24):** an outbox row for one payment was published before an
  earlier one. Cause (M21): a gate pump inside an outcome and the quick pass (or D-021's re-drive) could both insert a
  trigger for the same waiting payment, each seeing "nothing unpublished"; ids were taken in one order and committed
  in the other, so the relay published the higher id first. Harmless for payments (claim CAS: one attempt), but it
  breaks per-aggregate order. Fix: those three inserts take a transaction-scoped advisory lock
  (`lockTriggerInserts`), so the second waits and then sees the first's row; the maintenance job now sweeps stale
  claims before its re-drive (lock order row → trigger everywhere, no deadlock with `recordOutcome`).
  `LostTriggerRedriveIT.concurrentPumpsInsertOneTriggerPerPayment` holds one transaction open and checks one trigger.
  D-021 unchanged (same triggers, same conditions).

### M26 limits
- Token issuance is the operations IdP's job; the lab mints tokens with `scripts/e2e/approval.sh`. A CronJob doing
  four-eyes actions is not intended (each action needs two people's fresh tokens); scheduled use is reads and the probe.

## M25 Operator view (P-015) (2026-12-16)

P-015 option (b), Final; D-011, D-015, D-016, D-021 unchanged; MI's ledger calls unchanged.
- **Ledger gauges in MXTL** (`LedgerOpsMetrics`, every 15 s, aggregates only): `mx_unknown_oldest_age_seconds`,
  `mx_received_oldest_age_seconds`, `mx_outbox_unpublished_oldest_age_seconds`, `mx_webhook_undelivered_oldest_age_seconds`,
  `mx_transactions_by_state{state}`, `mx_webhook_undeliverable` (was `_total` from the exporter; a count),
  `mx_recon_breaks_open{status,break_type}`, `mx_recon_breaks_overdue{owner}`, `mx_dr_site_mode{mode}`,
  `mx_dr_held_entries`. The SQL exporter config is deleted (it never ran, and PostgreSQL admits only MXTL).
- **Alerts repointed:** the 7 ledger alerts use `max()` over replicas; `WebhookUndeliverable` fires when the count
  rose in 15 min. promtool tests `tests/alerts/ledger-ops.test.yml` (lagging replica, breaks by label, rise then flat).
- **Read token** (`ApprovalVerifier.verifyRead`): `use=read`, role `ops-viewer`, ≤ 15 min, reusable, not recorded,
  never accepted as an operator or approver token. Required on the ops GETs (breaks, DR register and site, CPR windows,
  sagas, settlement file list) on both ports; MI's reads (payment status, live quote, file register lookup) need none.
- **Operations listener 8081** (`OpsPortConfig`, `OpsAccess`): serves the ops GETs and the four-eyes actions only;
  MI's paths and actuator 404; paths matched on the container-normalised servlet path. NetworkPolicy `mx-ops` →
  `mxtl:8081`; Helm container and Service port `ops`. **Deviation from the approved text** (`mx-ops` → 8080): see
  P-015 "As built": 8080 carries MI's network-authenticated writes.
- **Dashboards:** 4 generated JSON files in the chart (`scripts/gen_dashboards.py`, `--check` in CI), Prometheus
  datasource variable only; Helm `dashboards.enabled` ConfigMap for Grafana's sidecar; compose Grafana provisions the
  same files with Prometheus as its only datasource.
- **Tests:** `ApprovalIT` read token (reusable, expired, over 15 min, operator use, no role, foreign key) and
  `OpsAccess` by port and path; `LedgerOpsMetricsIT` (breaks by label, overdue by owner, DR mode and holds, label
  sets removed when empty); e2e `ops-access-cases.sh` P1–P5 (read token, MI paths, listener 404s, gauges equal the
  ledger, Grafana dashboards and datasource, every panel query valid in Prometheus); the case scripts' ops GETs carry
  read tokens.

### M25 limits
- Dashboards show aggregates; details (which break, which payment) come from the token-checked GETs on 8081, no UI.
- Grafana itself (users, SSO) is the observability stack's configuration, not this chart.
- MI's paths on 8080 remain network-authenticated (unchanged design, CH-29); the ops listener does not change that.
- Nightly 49753370426 showed the M23 pattern again: accept transaction p95 up to 60–70 ms (S2, spike) with iowait 4–6 %
  and CPU idle; spike recovery 6.2 s. The new gauge refresh only reads (no WAL, no commit flush); per-hop data attribute it to
  PostgreSQL commits on the runner disk, as in M23.

## M23 Accept-path latency under load (2026-12-16)

D-011, D-015, D-016, D-021 unchanged; instrumentation and report only (no accept, dispatch or database change).
- **Question:** M22 nightly 49712516837 showed accept p95 13 → 62/45/206 ms at ramp steps S3–S5 and spike recovery
  9.3 s (M21 2.7 s).
- **Repeat runs** (6 instrumented nightlies on M23 commits): flat in 5 (p95 13–20 ms, no knee, recovery 1.8–3.6 s);
  one (cb7ea8d, 49725937241) reproduced a rise (S2/S3 22/31 ms, spike 45 ms). Earlier history: 2 of 6 green
  nightlies (1dd4028, 5062ba1). Never monotonic with load; recovery follows the dispatch backlog at the gate (L = 8,
  random NGB latency) and varies run to run.
- **Breakdown by hop** (p95, flat runs): MXTL POST /v1/accept 5–7 ms (spike 9); accept transaction (pool acquire +
  SQL + commit = the PostgreSQL hop) 5–7 ms (spike 8.5); pool acquire about 1 ms, pending 0 in every window (pool 20);
  MXTL GC 12–36 ms per 45 s window; runner 13–47 % busy, iowait < 1 %, steal 0; APIM + MI (k6 − MXTL) 6–15 ms.
- **Where the rise is:** in the reproducing run it was entirely in the accept transaction (5 → 13.8 → 24.9 ms, spike
  36.7 ms) while iowait rose 0.9 → 3.9–4.8 %; APIM + MI stayed 6–10 ms, pool and CPU unchanged. So the occasional rise
  is PostgreSQL commit latency on a busy runner disk, not the accept code, the pool or the outbox insert.
- **Checkpoint hypothesis tested, not confirmed:** baseline (stock PostgreSQL, 49730548740) and checkpoint tuning
  (15 min, 2 GB, lz4; 49730552012) ran in parallel with checkpoint/WAL counters: both flat; the baseline's one
  checkpoint during the ramp wrote 172 buffers with no rise. The tuning was reverted (not shown to matter; it would also
  mask the next occurrence). No MX bottleneck up to 19/s (spike 32/s).
- **Fixed:** (1) the knee rule turned runner/disk stalls into a "knee" (M22 S3, 1dd4028 S2): with hop data a latency
  knee now needs the rise in MXTL's HTTP p95 (> 2× S1's), pool waits or a saturated runner (CPU ≥ 85 %) in every later
  step; otherwise `latency_rise` (not attributed) and no knee. (2) Helm had MI's metric handler but not
  `-DenablePrometheusApi=true`, so production's `mi:9201/metric-service/metrics` scrape served nothing: flag added.
  (3) `soak.sh` / `cpr-window-cases.sh` metric helpers exited awk early; with the larger scrape curl got SIGPIPE under
  pipefail (failed nightly 49723442636): they now read the whole page.
- **Instrumentation:** MXTL SLO histograms (`http.server.requests`, `hikaricp.connections.acquire`) and timer
  `mx_accept_tx_seconds`; MI metric handler in compose; `scripts/e2e/hop_sampler.py` (MXTL, MI, /proc/stat,
  `docker stats`, PostgreSQL checkpointer/WAL every 2 s during ramp and spike) and `hop_report.py` (bucket-delta p95
  per step/phase, pool, GC, CPU, busiest containers, sampler gap, checkpoints, WAL MB, FPI %); per-hop table in the
  soak summary and log; `test_hop_report.py` (10 tests) in CI.

### M23 limits
- MI's latency buckets start at 190 ms and are not configurable through a documented setting: MI is reported as
  "<190" and APIM + MI only together (k6 p95 − MXTL p95, an estimate).
- The disk contention behind the reproduced rise is not explained (no checkpoint, CPU idle); next occurrence will show
  in the per-window iowait, WAL and checkpoint columns. Production commit latency depends on the managed database's
  storage, not this runner.
- `pg_ckpt_write_ms` is PostgreSQL's checkpoint write-phase time, which includes the pacing sleeps of a spread
  checkpoint (one window showed 107 s): read it as "a checkpoint was writing", not as disk busy time.
- Branch `m23-baseline` (experiment) still on the remote: this session cannot delete branches (proxy refuses ref deletion); delete it in GitHub → Branches.

## M22 Alerting for the dispatch path (2026-12-16)

D-011, D-015, D-016, D-021 unchanged; metrics and alerts only (no dispatch behaviour change).
- **MXTL metrics** (`DispatchPathMetrics`): counters `mx_redrive_quick_total{kind=payment|webhook}` (quick re-drive)
  and `mx_dispatch_gate_pumped_total` (freed slot or quick pass triggered a waiting payment); gauges, re-read from the
  ledger every 10 s by one query: `mx_dispatch_gate_waiting`, `mx_dispatch_gate_waiting_oldest_age_seconds`,
  `mx_dispatch_in_flight` (SUBMITTING inside the in-flight window), `mx_dispatch_submitting_stale` and
  `mx_dispatch_submitting_oldest_age_seconds`, `mx_dispatch_received_oldest_age_seconds` (not flagged, no row hold,
  0 under a DR site hold). `mx_dispatch_saturated_total` (M20) unchanged.
- **Alerts** (`alerts.yml` group `mxip-dispatch`, 7 rules): `DispatchGateSaturated` (> 1 refusal/s for 10 min,
  ticket), `DispatchGateLineLong` (> 100 waiting for 5 min, ticket), `DispatchGateLineStalled` (wait > 120 s for
  2 min, page), `LostTriggersRedriven` (any quick re-drive in 15 min, per kind, ticket), `DispatchClaimsStale`
  (stale claims for 3 min, ticket), `DispatchDeadlineSweepStalled` (SUBMITTING > 240 s for 2 min, page),
  `ReceivedNotClaimed2m` (dispatchable RECEIVED > 120 s for 1 min, page). promtool unit tests
  `tests/alerts/dispatch-path.test.yml` (short bursts stay quiet, sustained signals fire, clear after recovery).
- **Runbook:** `docs/DEVELOPMENT.md` "Dispatch path alerts (M22)"; release checklist routes the three pages and now
  lists V14 and O1–O32.
- **Tests:** `LostTriggerRedriveIT` 5 tests (new: counters move, gauges show line, in-flight vs stale claims and
  RECEIVED age, gate pump counted; webhook counter asserted in the webhook case); compose restart case asserts the
  restarted process's `mx_redrive_quick_total{kind="payment"}` ≥ the burst's lost-trigger re-drives and that the
  dispatch gauges are exposed.

### M22 limits
- Counters are per process: an MXTL restart resets them (`increase()` handles the reset; the compose check therefore
  compares with re-drives after the restart only).
- Gauges are refreshed every 10 s and alert `for:` windows are minutes, so a stall shorter than ~1 min is not
  alerted by design; `ReceivedNotDispatched` (SQL exporter, 5 min) stays as the backstop independent of MXTL.
- Thresholds (100 waiting, 1 refusal/s, 240 s) are lab-derived (L = 8, NGB 150–300 ms); revisit with NGB's agreed
  concurrency and latency (Q-041). Alertmanager routing to the on-call tool is environment configuration, not in Git.

## M21 Faster recovery of dropped dispatch triggers (2026-12-16)

M20 limit; D-021 adapted (P-014 updated); D-011, D-015, D-016 unchanged; claim CAS unchanged.
- **Quick re-drive** (`OutboxRelay.quickRedrive`, every 10 s, first pass 5 s after start, one replica via an advisory
  lock): a RECEIVED payment whose last dispatch trigger (`payment.received`/`payment.retry`) was created more than
  `mxtl.redrive.trigger-stale` (30 s) ago, with nothing unpublished, not flagged, not DR-held and with its NOT_SENT bound
  not spent, gets a fresh `payment.received`. Right after start the threshold is the uptime, so triggers created before
  the restart count as lost at once. D-021's 15-min re-drive stays the backstop; a duplicate trigger never makes a
  second attempt (claim compare-and-set).
- **Webhooks too:** a PENDING delivery untouched for 30 s with no lease, no partner not-before ahead and no recent
  webhook trigger gets a `payment.webhook-retry` (same event_id and sequence). Found by oracle O9 on the first compose
  run: MI's three webhook retries ran out while MXTL was stopped and could not record them, leaving 30 deliveries
  PENDING for good.
- **Gate waiting line** (replaces M20's 5 s retry): a claim refused by the gate marks the payment
  `gate_waiting_since` (V14); each recorded outcome triggers the longest-waiting payment, and the quick pass refills
  slots freed without an outcome. The timed retry turned a restarted burst into refusal bursts every 5 s (~3/s
  dispatched on the first compose run).
- **Stale claims stop counting:** the gate counts only SUBMITTING claims younger than `mxtl.dispatch.in-flight-window`
  (30 s, above MI's 10 s NGB timeout plus the outcome call); claims stranded by an outage no longer block it while they
  wait for the dispatch deadline (→ UNKNOWN → inquiry).
- **Lab:** MI resolves `mxtl` every 5 s (`-Dsun.net.inetaddr.ttl=5`), since a restarted container may change address.
- **Tests:** `LostTriggerRedriveIT` (4: lost trigger replaced once and claimed once while recent/unpublished/flagged/
  NOT_SENT-exhausted rows are left alone; lost webhook trigger replaced once with the same event_id and sequence; stale
  claim stops counting; waiting line gives the freed slot to the longest-waiting payment); `DispatchGateIT` updated;
  `scripts/e2e/redrive-cases.sh` Q1–Q2; `load_report.py`: a p95 knee must persist through every later step.

**Verified:** main CI run 49616684678 (fd51912) all 7 jobs green (ledger 62 tests; O1–O32 PASS on DC1 and DC2);
nightly-soak run 49616764418 (fd51912) both jobs green.
- Q1: MXTL stopped for 15 s with 244 of a 300-payment gated burst (NGB latency 300 ms) still to dispatch: 242 RECEIVED
  re-triggered by the quick re-drive, every one claimed 44 s after MXTL was ready, the 2 interrupted mid-call resolved
  by inquiry, all 300 COMPLETED. Q2: one attempt per payment, NGB max in flight 8 = L.
- Soak: ramp 4→19/s every step kept pace (no knee), spike 4→32→4/s recovery 2.7 s (M20: 7.3 s) with NGB max in flight
  8 and 977 gate refusals; O1–O32 PASS over 8,572 transactions; finality job green.

### Defects found in M21
63. Lost webhook triggers during an MXTL outage left deliveries PENDING for good (above).
64. The M20 gate's timed retries synchronised a backlog into 5 s refusal bursts (above).
65. Relay bench counted every `payment.received` row; gate and re-drive triggers are extra rows, so it now counts
    accept-time triggers only.
66. A compile error (duplicate local variable) in the first M21 push; caught by the ledger job.

### M21 limits
- Recovery time after restart is dominated by the gate's pace through the outbox (each freed slot's trigger goes
  through the relay): 244 payments took 44 s at L = 8 with 300 ms NGB latency.
- With MXTL down, accepts fail too (the gateway returns errors); only dispatch and webhook triggers in flight are
  recovered here.

## M20 Bound NGB dispatch concurrency (2026-12-15)

Finding F47 / M19; P-014 (extends D-021); D-011, D-015, D-016 unchanged; NOT_SENT and UNKNOWN unchanged.
- **Choice** (P-014): a gate on the MXTL claim rather than a blocking dispatch call or a Synapse throttle. The claim
  refuses with 429 `dispatch-saturated` when `mxtl.dispatch.max-in-flight` payments are already SUBMITTING (claim to
  outcome, which contains the NGB call), counted under a transaction-scoped advisory lock so concurrent claims cannot
  overshoot. Exact across MI nodes; no MI fault-path or broker change.
- **Semantics:** a refused claim is not an attempt (no ATTEMPT_STARTED, row stays RECEIVED); the ledger re-triggers
  it through `payment.retry` (5 s TTL, as NOT_SENT); MI acks the 429 and logs `dispatch-saturated`.
  `mx_dispatch_saturated_total` counts refusals.
- **Configuration:** `MXTL_DISPATCH_MAXINFLIGHT` (application default 0 = off; chart `mxtl.dispatch.maxInFlight` 16,
  compose 8). Production: L − R from NGB (Q-041).
- **Tests:** `DispatchGateIT` (refusal without an attempt, one retry trigger, duplicate delivery still 409, NOT_SENT and
  AMBIGUOUS free a slot with their usual states, 12 concurrent claims on a gate of 3 give exactly 3); oracle O32 (the
  NGB mock's in-flight maximum ≤ L, `--ngb-limit 8` in CI and nightly); the soak's per-phase check at `NGB_L` = 8.

**Verified:** nightly-soak run 49579731109 (ad21732) both jobs green; main CI run 49583150090 (bbd543b, with the relay-bench fix) all jobs green, O1–O32 PASS on DC1 and DC2.
- Ramp 4→19/s (NGB lognormal median 150 ms): every step kept pace (19.04/s completed at 19/s offered), NGB max in
  flight 8 = L, 1 gate refusal.
- Spike 4 → 32 → 4/s: NGB max in flight **8 (was 14 in M19)**, 401 gate refusals, all 1,140 spike payments COMPLETED
  7.3 s after the spike ended (0.1 s before the gate), accept p95 9.2 ms, no errors or dropped iterations.
- Oracle O1–O32 PASS over 8,573 transactions; the finality job green.

### Defects found in M20
62. First main CI run: the relay bench restarted MXTL while its gated 400-payment burst was still dispatching; retry
    triggers that reached the restarting ledger were dropped (MI acks a failed claim), leaving 267 payments RECEIVED
    until the 15-min D-021 re-drive. The bench now lets each burst dispatch before restarting.

### M20 limits
- (Closed in M21: lost triggers are replaced within about a minute.) A dispatch trigger that reaches MXTL while it is
  down is acked and dropped; the payment used to wait for the D-021 re-drive of RECEIVED rows (15 min). The gate makes this more likely during an outage because more triggers
  are in the retry loop; a shorter re-drive or a re-trigger on MXTL start would close it.
- The gate counts claims, not inquiries: R (GetTransferStatus) is bounded by the inquiry lease size, not by this gate.

## M19 Ramp and spike (2026-12-15)

D-011, D-015, D-016, D-021 unchanged; no service code changed.
- **Ramp** (CH-52 §3.2): `tests/k6/payments-ramp.js` MODE=ramp, `ramping-arrival-rate` in steps of 25/50/75/100/120 %
  of `ramp_target` (default 16 POST/s), 10 s ramp and 60 s hold per step, the first 15 s of each hold tagged warm-up and
  left out. `scripts/e2e/load_report.py` gives per step the offered, accepted and COMPLETED rate (from ledger
  timestamps) and the accept p95, and names the knee: the first step whose completion rate is below 95 % of offered or
  whose p95 is over twice the first step's.
- **Spike:** MODE=spike, target/4 for 60 s, `spike_rate` (default 2 × target) for 30 s, back for 60 s: accept
  p95/p99 per phase and the recovery time (last spike payment COMPLETED after the spike ended).
- **NGB mock latency:** `POST /__admin/latency` draws each answer's delay from none, fixed, uniform or lognormal
  (input `ngb_latency`, default `lognormal:150:0.6`, capped at 8 s below MI's 10 s read timeout) during ramp and spike;
  `GET /__admin/stats` counts SubmitTransfer calls in flight, and the soak fails if the maximum exceeds `NGB_L`
  (lab placeholder 20, D-CH52-1).
- **Correctness:** every accepted ramp and spike payment must reach COMPLETED, error rate below 1 %, then the oracle
  O1–O31 over the whole run.

**Verified: nightly-soak run 49571748490 (3554bf1), both jobs green**; main CI run 49571694197 all jobs green.

| Step | Offered /s | Accepted /s | Completed /s | Accept p95 ms |
|---|---|---|---|---|
| S1 25 % | 4 | 4.0 | 4.0 | 14.5 |
| S2 50 % | 8 | 8.0 | 8.0 | 14.2 |
| S3 75 % | 12 | 12.0 | 12.0 | 14.2 |
| S4 100 % | 16 | 16.0 | 16.02 | 14.5 |
| S5 120 % | 19 | 19.0 | 18.98 | 14.8 |

- No knee up to 19 POST/s with NGB lognormal latency (median 150 ms); NGB max in flight 8.
- Spike 4 → 32 → 4/s: 1,140 spike payments, accept p95 15.4 ms (p99 23.6 ms) against 13.3 ms at base; all spike
  payments COMPLETED 0.1 s after the spike ended; 0 dropped, 0 errors; NGB max in flight 14.
- Oracle O1–O31 PASS over 8,572 transactions (8,567 COMPLETED, 5 FAILED by fault Case D); finality job green.

### Finding from M19
- (Closed in M20 by P-014.) **NGB concurrency is not bounded by the dispatch consumer count.** The spike reached 14 SubmitTransfer calls in flight
  with one MI and one sequential, prefetch-1 dispatch consumer: dispatch uses non-blocking calls and the message is
  acked when the call is handed off (F1), so concurrency follows arrival rate × NGB latency. CH-32's 2 × C + R ≤ L
  therefore needs an explicit bound (for example a blocking call, or a concurrency throttle on the dispatch sequence)
  before production rates; the soak now measures it and fails above `NGB_L`. Not changed here (it touches D-021's
  dispatch path).

### M19 limits
- The lab runner (2 cores) never reached a knee at 19/s; the knee search at P2/P5 rates (up to 70/s) needs LAB-5
  hardware. The knee rule's thresholds (95 %, 2 × p95) are placeholders.
- Accept latency is the gateway → MI → MXTL path; dispatch latency shows only as the completion rate.

## M18 Open-model load and finality (2026-12-15)

D-011, D-015, D-016, D-021 unchanged; no service code changed (finality timing is configuration).
- **Open model** (CH-52 §3.2, CH-77 §6): `tests/k6/payments-open.js` drives POST and GET as two
  `constant-arrival-rate` scenarios (VUs sized by rate × 30 s client timeout). Thresholds: no dropped iteration,
  accept p95/p99 (defaults 1,000/2,000 ms), POST and GET error rate < 0.1 %, every accept 202 PENDING. The soak's
  phase 1b (inputs `open_rate`, default 10/s, `open_duration`, default 3m) voids the run if the achieved POST rate is
  below 98 % of the target and requires every accepted payment to reach COMPLETED; it reports the drain time.
- **Finality nightly job:** a second stack with `MXTL_INQUIRY_FINALITYWINDOW=90s` (first delay and backoff 20 s;
  compose passes these from the shell, defaults unchanged) runs `scripts/e2e/finality-cases.sh`: N1 a request lost
  before NGB booked it (NGB mock amount ...666: no posting, reply after MI's read timeout) is UNKNOWN, NOT_FOUND inside
  the window leaves it UNKNOWN and the partner PENDING, the first NOT_FOUND past the window makes it FAILED with
  `NGB_NOT_FOUND_AFTER_FINALITY`; N2 a posted payment with a late reply is COMPLETED by inquiry despite the short
  window.
- **Oracle O31:** an UNKNOWN payment becomes FAILED by inquiry only with NOT_FOUND-after-finality evidence whose
  `unknown_for_s` is at least the window, and the journal shows the FAILED at least the window after UNKNOWN
  (`--finality-s`, default 600).

**Verified: nightly-soak run 49559260234 (2214ef1), both jobs green**; main CI on 43137b7 (M18 plus the payx→mxip
comment rename) run 49561343381 all jobs green (ledger rerun after a Maven Central transfer failure; images built and signed as ghcr.io/xshan-coder-ai/mxip-int/*).
- Open model: 1,801 POSTs at 10.01/s (target 10/s) with GET at 5/s for 180 s; 0 dropped iterations; accept p95
  19.1 ms, p99 25.8 ms, error rate 0; GET p95 14.5 ms; all COMPLETED by the time the load ended (drain 0 s).
- Closed phase again: 1,000 payments COMPLETED in 110 s, accept p95 44.3 ms; 20 fee sagas; 5 fault rounds; 10 UNKNOWN
  resolved (p95 59.7 s). Oracle O1–O31 PASS over 2,899 transactions.
- Finality: N1 FAILED 105 s after UNKNOWN (unknown_for_s 105, window 90 s) after 2 NOT_FOUND inquiries inside the
  window; one SubmitTransfer, no posting; partner FAILED. N2 COMPLETED by inquiry. Oracle O1–O31 PASS (55
  transactions, finality 90 s).

### M18 limits
- 10 POST/s is the lab rate on a 2-core runner, far below P2/P5 (CH-52 TBL-CH52-02, up to 70/s): the knee search
  (ramp to 120 % of P2) needs LAB-5 parity hardware.
- The drain time is measured from when k6 exits, at one-second resolution.
- NOT_FOUND → FAILED is proven with a 90 s window; the production window stays 10 min (placeholder, CH-35).

## M17 Nightly soak and release readiness (2026-12-15)

D-011, D-015, D-016, D-021 unchanged; no service code changed.
- **Nightly soak:** `.github/workflows/nightly-soak.yml` (21:17 UTC daily and `workflow_dispatch`: payments, fee
  sagas, fault rounds, VUs) brings the compose stack up with `run.sh`, then `scripts/e2e/soak.sh` runs N payments
  through the gateway with k6 (accept, byte-identical replay, key reuse 422, missing key 400, each COMPLETED), N/50 fee
  sagas (quote, pay, REGISTERED, one QuoteFee each) and N/200 rounds of fault cases A–D, then the oracle O1–O30.
  `scripts/e2e/soak_summary.py` writes the job summary and the `soak-summary` artifact (summary.json, k6 summary,
  oracle output, fault-round logs). `payments-smoke.js` takes VUS, ITERATIONS, POLL_SECONDS, REF_PREFIX and tags the
  accept call (defaults unchanged for the main e2e). `run.sh` keeps the dev-only per-run partner client so long runs
  re-mint tokens.
- **Release checklist:** `docs/DEVELOPMENT.md` (images by digest and cosign verification, chart version, migration
  order V1–V13, Vault paths incl. `mxip/cpr-wssec`, lab values that must change, open approvals P-005/P-013, release
  order and rollback).

**Verified:** main CI run 49552712236 (c98bff5) all 7 jobs green; **nightly soak run 49552775030 green** (after one
Maven Central transfer failure in the image build, rerun):
- 1,000 payments accepted and COMPLETED in 111 s (10 VUs), 0 failed k6 checks; accept p95 54.4 ms (mean 21.6 ms);
  9.0 accepted/s and 9.2 completed/s (the k6 iteration polls each payment to COMPLETED, so this is a closed-model
  rate, not capacity).
- 20 fee sagas REGISTERED (one QuoteFee each); 5 fault rounds A–D (756 s), each with one SubmitTransfer per e2e_id.
- UNKNOWN entered 10, resolved 10: p50 52.2 s, p95 59.7 s, max 59.7 s (inquiry cadence in the lab).
- Oracle O1–O30 PASS over 1,093 transactions (1,088 COMPLETED, 5 FAILED by Case D), 1,093 SubmitTransfer calls,
  1,093 webhooks DELIVERED, 20 sagas REGISTERED.

### M17 limits
- The soak is a closed model (each VU waits for its payment); the open-model load profile (CH-52) stays with k6
  scenarios still to write. Reconciliation, DR and window cases are not looped (they are in every main CI run).
- The soak has no settlement files, so O12/O18 are vacuous in it.
- (NOT_FOUND → FAILED end to end: nightly finality job, M18.)

## M16 CPR WS-Security (2026-12-15)

The last Gap 2 item (U-100); D-011, D-015, D-016, D-021 unchanged.
- **Signing in MI** (CH-41 §5.1): every CPR request (QuoteFee for partner quotes, RegisterFeePaid and
  RequestLateRegistration, test-permit calls) is signed right before the call by `CprSignSeq` with the policy key
  `cprWsSecPolicy`: WS-Security 1.0 X.509 token profile, a Timestamp (TTL 300 s) and an XML Signature (RSA-SHA256,
  exclusive C14N, SHA-256) over the Timestamp and the Body. The signer is a JDK XML Signature extension
  (`io.meridian.mi.wssec`, P-013, proposed in place of Rampart `enableSec`) with unit tests (sign/verify, tampered Body
  or Timestamp, foreign key, fail closed). In the step flow it signs before the attempt record, so a missing key is a
  log line and a re-drive, never an ambiguous call; without a key nothing is sent unsigned.
- **Keys:** PKCS#8 key and the certificate CPR registered, mounted read-only from a Secret named by
  `mi.cprWsSec.keySecret`; with `global.externalSecrets` an ExternalSecret syncs it from Vault (`mxip/cpr-wssec`).
  Compose and kind generate a dev-only pair per run. Key files are re-read when they change.
- **CPR mock** verifies with lxml + cryptography against the registered certificate (compose installs pinned binary
  wheels at start): missing → `wsse:InvalidSecurity`, changed or foreign → `wsse:FailedAuthentication`, stale →
  `wsse:MessageExpired`. Each journalled call records `signature` and `signature_valid`; `/__admin/trust` simulates
  CPR holding a different key ("unregistered key").
- **Architecture lint:** class mediators are allowed only from an allow-list of unit-tested extensions (this one).
- **Tests:** `WsSecuritySignerTest` (3); `scripts/e2e/cpr-wssec-cases.sh` S1–S4; oracle O30 (every CPR call MX made
  carried a valid signature with MX's registered key; the lab's direct negative calls excluded, also from O11).

**Verified: run 49529278153 (ef8ecc4), all 7 jobs green** (MI extensions 7 tests incl. `WsSecuritySignerTest` 3, lint 42 artifacts; ledger; compose e2e with every case script, the oracle on DC1 (884 transactions), the DR drill and the oracle on DC2 (889 transactions), O1–O30 PASS; k8s-e2e with MI signing every CPR call from the per-run Secret; images).
- S1: unsigned request → 500 `wsse:InvalidSecurity`.
- S2: a request MI signed, with its Body (PermitId) or its Timestamp (Expires) changed → 500 `wsse:FailedAuthentication`.
- S3: fee through MI: QuoteFee and RegisterFeePaid both verified (`signature valid`), saga REGISTERED.
- S4: CPR holding a different key for MX: one RegisterFeePaid (validly signed by MX, untrusted by CPR) → security
  fault → CPR_UNKNOWN; no refund, no compensation, no retry.

### Defects found in M16
59. MI 4.6.0 runs axiom 1.2.11.wso2v36: compiled against axiom-api 1.2.22 the signer failed at run time
    (`NoSuchMethodError OMElement.getNamespaceURI`). The extension now compiles against the image's own axiom bundle.
60. Inside MI (Equinox) `javax.xml.crypto` comes from an OSGi bundle, so the JDK's default XML Signature provider
    failed with a ClassCastException. The signer uses the provider shipped with the API classes it sees.
61. The saga-recon diagnostic probe called the CPR mock directly without a signature; it is now marked lab-direct and
    expects the security fault.

### M16 limits
- In kind the CPR mock has no lxml/cryptography (stock image, no egress): MI signs with the per-run key and the fee
  saga passes, but the mock does not verify; verification is proven in compose.
- No replay cache in the mock beyond the Timestamp window; CPR deduplicates on the business reference (Q-062 (5)).
- Responses from CPR are not signature-checked (CPR's signing of responses is not specified, U-100).

## M15 CPR quote cut-off and overrun alerting (2026-12-15)

M14 limits; D-011, D-015, D-016, D-021 unchanged.
- **Quote cut-off** (CH-45 §3, D-CH43-2): a new fee quote is refused (503 `cpr-window`, `Retry-After` until no window
  falls within a new quote's horizon) when an announced window's drain margin starts before the quote's validity plus
  the payment's resolution bound (`mxtl.saga.cpr-quote-resolution-bound`, placeholder 15 min; lab 2 min). The lookup
  uses `quote-validity`; recording uses CPR's own expiry when shorter. An unexpired quote is still reused.
- **Overrun alerting** (CH-50): gauges `mx_cpr_window_overrun` (1 while past a window's end plus the grace without an
  OK test-permit call) and `mx_cpr_held_steps` (steps held for a window), refreshed each saga timer tick; alerts
  `CprWindowOverrun` (page, immediate) and `CprStepsHeldLong` (ticket, held > 2 h) in `deploy/observability/alerts.yml`,
  checked and unit-tested with promtool in CI (`tests/alerts/cpr-overrun.test.yml`).
- **Fix:** the "last window end" for release counts only windows that closed CPR; a window cancelled before its start
  (drain margin included) never did.
- **Tests:** `CprProbeIT` (gauges in the overrun; cut-off: a window in 40 min refuses a 30 min quote, accepts a 20 min
  one, cancel lifts it); `scripts/e2e/cpr-window-cases.sh` K6 (cut-off) and K7 (overrun, lab grace 20 s); oracle O29
  (no quote recorded with an announced window inside its validity plus the resolution bound, `--cpr-quote-bound-s`).

**Verified: run 49515554761 (22d900c), all 7 jobs green** (ledger 56 tests incl. `CprProbeIT`; promtool: 13 rules, unit tests SUCCESS; compose e2e with every case script, the oracle on DC1 (882 transactions), the DR drill and the oracle on DC2 (887 transactions), O1–O29 PASS; k8s-e2e; images).
- K6: a window starting in 20 min → quote 503 `cpr-window`, Retry-After 1800 s, no QuoteFee; after the four-eyes
  cancel the quote is given.
- K7: every test-permit call failing → CPR_WINDOW_OVERRUN, `mx_cpr_window_overrun` 1, `mx_cpr_held_steps` 1, step
  HELD, clock running; CPR answers again → released once, REGISTERED, both gauges 0.
- K4 still passes with the 20 s lab grace (the overrun may resume the clock before the OK call; release still waits).

### M15 limits
- The resolution bound is a single placeholder, not derived per payment from the NGB resolution SLO.
- The compose stack does not run Prometheus; the alert expressions are proven by promtool unit tests and the gauge
  values by K7.

## M14 CPR window completion (2026-12-15)

Remainders of Gap 2 and the M13 limits; D-011, D-015, D-016, D-021 unchanged.
- **Quotes while CPR is closed** (CH-43 §7 rule 2, T43-04): from the drain margin to the window's end
  `GET /v1/quotes/live` answers 503 `cpr-window` with `Retry-After` (seconds until CPR reopens) when a new quote would
  follow, and `POST /v1/quotes` refuses a new quote the same way; an unexpired quote issued before the window is still
  reused. MI relays the 503 and its `Retry-After` without calling CPR (it now copies MXTL's response headers on that
  blocking call, F10).
- **Release after a test-permit call** (CH-45 TBL-CH45-10, Q-065 (3)): when a window has ended and steps are HELD or
  clocks paused, MXTL requests a probe (`mx_cpr_probe`, one open request at a time, the next one
  `cpr-probe-interval` after a failure, a lost lease expires in 2 min). MI's `CprProbeTask` (10 s) leases it
  (`POST /v1/cpr/probes/lease`), calls CPR `QuoteFee` for the CPR-designated test permit
  (`mxtl.saga.cpr-test-permit`) and reports (`POST /v1/cpr/probes/{id}/result`; a fault or timeout is FAILED). Only an OK
  result completed after the window's end resumes clocks (`CLOCK_RESUMED` reason CPR_PROBE_OK) and releases held steps
  once (`STEP_RELEASED` with `probe_id`). Without a configured test permit the end itself releases (`NO_TEST_PERMIT`,
  as CH-45 allows). Past the end plus `cpr-overrun-grace` (30 min) without an OK call the overrun is an outage: clocks
  resume, `CPR_WINDOW_OVERRUN` per saga, steps stay HELD until an OK call.
- **Calendar changes** (four-eyes, action `cpr.window`, target the window id): `POST /v1/cpr/windows/{id}/cancel` ends
  a window now (or before it starts) and `/shorten` moves its end earlier (not before its start or now); never longer
  (422 `not-shorter`), an ended or cancelled window 409. Every change in `mx_cpr_window_change`. V13 adds
  `mx_cpr_window.cancelled_at`; the effective end is the earlier of `ends_at` and `cancelled_at`.
- **Tests:** `CprProbeIT` (overrun, quote refusal and reuse, failed then OK probe, cancel/shorten rules), `CprWindowIT`
  updated (quote before the window); `scripts/e2e/cpr-window-cases.sh` K1–K5; oracle O27 (no quote recorded while CPR
  was closed) and O28 (no release before an OK test-permit call after the window's effective end).

**Verified: run 49510358486 (986d65d), all 7 jobs green** (ledger 56 tests incl. `CprProbeIT`, `CprWindowIT` 2; compose e2e with every case script, the oracle on DC1 (881 transactions), the DR drill and the oracle on DC2 (886 transactions), O1–O28 PASS; k8s-e2e; images).
- K2: quote inside the window → 503 `cpr-window`, `Retry-After` 595 s, no QuoteFee at CPR, nothing recorded.
- K3: fee paid inside the window (quoted before it): step HELD, clock paused, no RegisterFeePaid.
- K4: shorten to a later end 422, cancel by one person 422, cancel by two 200; the first two test-permit calls failed
  and the step stayed HELD; released after OK call 3 (clock paused 40 s), RegisterFeePaid once, REGISTERED.
- K5: a future window shortened by 30 min and cancelled (200, 200), cancelled again 409.

### Defects found in M14
58. M14 itself: MI dropped MXTL's `Retry-After` on the 503 because the blocking sender keeps the request headers
    unless `BLOCKING_SENDER_PRESERVE_REQ_HEADERS` is false (F10); the K2 case caught it.

### M14 limits
- (Quote cut-off built in M15.)
- The probe is a QuoteFee on the test permit; a non-locking health operation (the Q-065 (3) alternative) is not
  modelled. In Kubernetes no test permit is configured, so release happens at the window's end.
- (Overrun alert rule added in M15.)

## M13 Webhook and CPR remainders (2026-12-15)

Gaps 1 and 2 (webhook remainders, CPR windows and paused clocks); D-011, D-015, D-016, D-021 unchanged.
- **Re-delivery marking** (CH-36 TBL-CH36-09): `POST /v1/webhooks/{id}/redeliver` with `X-MX-Operator`
  (`webhook.redeliver`, target = mx_txn_id) and `X-MX-Approval` (ops-approver), different verified people. An
  UNDELIVERABLE (or still pending) record goes back to PENDING with its original `event_id` and `sequence`; the only
  trigger is a `payment.webhook-retry` outbox row (bound to `webhook-dispatch` alone), which also starts a fresh retry
  budget. Delivered → 409 `already-delivered`. Journal `WEBHOOK_REDELIVERY_MARKED` (event_id, sequence, operator,
  approver).
- **Partner "not before"** (CH-27 §5.1): MI reads `Retry-After` (seconds or HTTP-date) on a 429/503 from the partner and
  calls `POST /v1/webhooks/{id}/not-before`. At or above `mxtl.webhooks.not-before-min` (production 60 s, lab 10 s) the
  delivery is parked until then (capped at `not-before-max`, 24 h), its lease released and no retry spent (MI acks);
  shorter values get 422 and the ordinary retry. `render` answers Busy while parked; `NotBeforeSweep` (5 s) re-triggers
  due deliveries through `payment.webhook-retry`. Journal `WEBHOOK_NOT_BEFORE` (retry_after_s, not_before_ms).
- **CPR operating windows** (CH-43 D-CH43-2, CH-45 TBL-CH45-10): V12 `mx_cpr_window`, maintained four-eyes through
  `POST /v1/cpr/windows` (action `cpr.window`, target `calendar`; `GET` lists). From `mxtl.saga.cpr-drain-margin`
  (15 min; lab 0 s) before a window to its end CPR is closed: new steps are created HELD (`CPR_WINDOW`) with no step
  event, DUE steps are held, claims answer 409 `cpr-window`, and the clock of every saga waiting on CPR is paused
  (`CLOCK_PAUSED`); a saga with an OPEN attempt is not paused. When the window ends the paused time is added to
  `mx_saga.clock_paused_total` (`CLOCK_RESUMED`), the review timer counts from `paid_at + clock_paused_total`, and held
  steps are released once with a fresh step event at their current version (`STEP_RELEASED`).
- **Tests:** `WebhookOpsIT` (2), `CprWindowIT` (2), `RetryAfterTest`, `ApprovalIT` M13 case;
  `scripts/e2e/webhook-ops-cases.sh` H1–H3 (partner down → UNDELIVERABLE → four-eyes re-delivery with the same event_id
  and sequence, 401/422/409 negatives; Retry-After 20 s parks, no attempt before it; 2 s is an ordinary retry);
  `scripts/e2e/cpr-window-cases.sh` K1–K3 (calendar four-eyes; fee paid inside a window: step HELD, clock paused, no
  RegisterFeePaid; after the window: resumed, released, one RegisterFeePaid, REGISTERED); oracle O25 (re-delivered
  webhooks reach the partner with the marked event_id and sequence; nothing before a not-before) and O26 (no CPR attempt
  or re-drive inside a window, every pause resumed, no review before the net step clock ran out).

**Verified: run 49501608047 (89c6ad3), all 7 jobs green** (ledger 55 tests incl. `WebhookOpsIT` 2, `CprWindowIT` 2, `RetryAfterTest`, `ApprovalIT` 6; compose e2e with every case script, the oracle on DC1 (881 transactions), the DR drill and the oracle on DC2 (886 transactions), O1–O26 PASS; k8s-e2e; images).
- H1: partner down → UNDELIVERABLE; re-delivery without tokens 401, one person 422, ops.a + ops.b 204; partner
  accepted evt-1729 at sequence 1 (unchanged); second re-delivery 409.
- H2: 503 with Retry-After 20 → WEBHOOK_NOT_BEFORE, no attempt for 12 s, delivered 20.5 s after the 503, same event_id.
- H3: Retry-After 2 → ordinary retry (attempts 503, 200), no not-before.
- K1–K3: window 57 s; fee paid inside it: step HELD, clock paused, no RegisterFeePaid; at the end clock resumed
  (55 s added), step released, RegisterFeePaid once, REGISTERED.

### M13 limits
- (Closed in M14: test-permit probe before release, quote 503 inside a window, cancel/shorten endpoints.)
- The not-before sweep re-triggers through the outbox, so a parked delivery is sent up to one sweep interval plus relay
  lag after its time.

## M12 Partner decimal profiles + outbox batch confirms (2026-12-15)

D-CH35-1 (Gap 9) and Gap 8 (relay confirmed one message at a time); D-011/D-016/D-021 unchanged.
- **Decimal profiles** (V11 `mx_partner_currency_profile`): the accept path and the fee quote use the partner's
  places per currency, else `mx_currency.max_accept_decimals`; problem types unchanged (`too-many-decimals`,
  `unsupported-currency`). A trigger keeps every profile within the currency's minor units. The migration seeds every
  client the ledger has seen with the precision it had (`mx_seed_partner_profiles()`, idempotent). Configuration
  (`mxtl.decimal-profiles.clients`, chart `mxtl.decimalProfiles` → ConfigMap file, compose `mxtl/decimal-profiles.yaml`)
  is applied at start (source `config`); an invalid profile fails the start.
- **Batch confirms** (`mxtl.outbox.batch-confirms`, default true): a poll sends the whole batch, then waits for all
  confirms against one deadline; acked and routed rows are marked published, the rest are retried (at-least-once).
  `lockUnpublished` now takes only the earliest unpublished row of each aggregate, so per-aggregate order holds across
  batches, failures and competing relay replicas (index `mx_outbox_aggregate_unpublished`). The per-row mode remains
  for comparison.
- **Tests:** `DecimalProfileIT` (3), `OutboxBatchIT` (2); `scripts/e2e/profile-cases.sh` D1–D4;
  `scripts/e2e/relay-bench.sh` + `tests/k6/relay-throughput.js` (same burst in both modes; publish lag and rows/s from
  the outbox, every row published in both); oracle O23 (no accepted amount beyond the partner's precision) and O24 (no
  outbox row lost, publish order per aggregate).

**Verified: run 49494348679 (9553656), all 7 jobs green** (ledger 50 tests incl. `DecimalProfileIT` 3, `OutboxBatchIT` 2, `DrRunbookIT`, `DrRegisterIT`, `LostWindowIT`, `ApprovalIT` 5; compose e2e with every case script, the relay bench, the oracle on DC1 (877 transactions), the DR drill and the oracle on DC2 (882 transactions), O1–O24 PASS; k8s-e2e; images).
- D1–D4: partner-b IQD 10.500 accepted, 10.5005 → 422 too-many-decimals; partner-z (no profile) IQD 10.5 → 422,
  10 accepted; partner-c USD 5.50 → 422; partner-b USD 5.555 → 422; accepted payments posted once each.
- Relay bench (400 accepts, 40 VUs, shared runner; three runs during M12):

  | Run | Mode | avg ms | p95 ms | rows/s |
  |---|---|---|---|---|
  | 49490347782 | batch / per-row | 523 / 1338 | 933 / 2226 | 155 / 103 |
  | 49492369766 | batch / per-row | 1035 / 2461 | 1485 / 3836 | 121 / 77 |
  | 49494348679 | batch / per-row | 532 / 1505 | 1082 / 2557 | 106 / 100 |

  Batch confirms cut publish lag (p95) by roughly 2–2.6×; rows/s is bounded by the accept rate of the burst.

### Defects found in M12
56. Pre-existing: a payment in an unsupported currency (the MI schema checks only `^[A-Z]{3}$`) is a stored ledger 422,
    but its REJECTED row violated `mx_transaction`'s foreign key to `mx_currency`, so the partner got a 500. V11 lets a
    REJECTED row keep the currency as sent; a trigger still requires a known currency on every other row.
57. `reversal-cases.sh` picked the latest SETTLED transfers of any non-saga client; with the internal bench and profile
    clients present it chose payments the gateway partner cannot read (404). It now picks the gateway partner's own.

### M12 limits
- Profiles removed from configuration stay in the table until changed (explicit change); there is no profile API.
- The lab settlement file is single-currency (IQD), so no USD payment is dispatched in compose; USD acceptance by
  profile is covered by `DecimalProfileIT`.
- The relay bench numbers are reported, not asserted (shared CI runners vary).

## M11 DR failover drill (2026-12-15)

CH-33 FIG-CH33-02 (stages A–C), D-CH33-1/2/3; CH-36 TBL-CH36-09; CH-40 TBL-CH40-07; P-010 approved (Final).
- **Two-site compose lab:** `postgres-dc2` (profile `dr`) is a streaming replica of DC1 (base backup with slot
  `dc2`, dev-only replication role from `postgres/02-replication.sh`); `dr-site.yml` restarts MXTL on DC2's promoted
  database with `MXTL_DR_SITE_HOLD_ON_START=true`. Broker, MI, APIM and the mocks are shared (lab simplification).
- **Runbook in MXTL** (`DrRunbookService`, V10 `mx_dr_site`, append-only `mx_dr_runbook`; every step operator +
  approver tokens): HOLD_ON_START (site hold before any claim), `POST /v1/dr/site/declare` (FULL|FAST),
  `/epoch` (DR_EPOCH: claim_version + E for non-final rows, journal `DR_EPOCH`, webhook floor E, outbox identity past
  E), `/full-mode` (every RECEIVED/SUBMITTING row from before the hold → `DR_RUNBOOK_ATTEMPT` → `DR_ATTEMPT_UNKNOWN`,
  inquiry decides, nothing re-sent), `POST /v1/dr/lost-window/{id}/recreate` (Present entry → row under its
  mx_txn_id with the same DR attempt; the waiting record is re-read and matched), `/resume` (site hold off,
  RECEIVED rows re-driven; held rows stay held).
- **P-010 enforcement:** `409 dr-hold` + `Retry-After` on held references and keys (not stored); claims refused under
  the site hold and on `ROW` holds. Unmatched settlement records are re-read each run (CH-40 COR-065), so a recreated
  row meets its record.
- **Drill** (`scripts/e2e/dr-drill.sh`, then the oracle on DC2): replica caught up → PH replicated, link cut while
  NGB is slow → PL1, PL2 posted and webhooked by DC1 only → DC1 fenced, DC2 promoted, MXTL on DC2 with the hold →
  declare, epoch, full mode (PH resolved by inquiry) → list, `409 dr-hold` on partner retries, NGB's file, Present,
  recreate → SETTLED with webhook sequences ≥ E → resume (payment accepted under the hold re-driven) → every payment
  posted once. Oracle O20 (no payment sent twice across sites), O21 (partner webhook sequences never regress), O22
  (runbook four-eyes, resume after epoch, DR rows at or above E); O1 accepts a DR attempt as the record for a posting
  DC1 made in the lost window.
- **Tests:** `DrRunbookIT` (1); oracle unit tests for O20–O22.

**Verified: run 49483761149 (761ad7c), all 7 jobs green** after one re-run (attempt 1: compose job hit a Maven Central download failure and kind's RabbitMQ an `.erlang.cookie` permission error; neither touched M11 code). Ledger incl. `DrRunbookIT` 1, `DrRegisterIT`, `LostWindowIT`, `ApprovalIT` 5, `CorrectionIT` 3, `BreakIT` 7, `ReversalIT` 7, `FeeSagaReconIT` 12; compose e2e with every case script, the oracle on DC1, the drill S0–S6 and the oracle on DC2 (O1–O22) both PASS; k8s-e2e; images.
- S0 replica in recovery, streaming, caught up. S1 PH SUBMITTING on DC2 when the link was cut; DC1 posted it 9 s later.
  S2 PL1, PL2 posted and webhooked (sequence 1) by DC1 only. S3 DC1 fenced, DC2 promoted, MXTL on DC2 with the hold.
- S4 declare without tokens 401; declare, DR_EPOCH (floor 1000000), full mode 200; PH DR attempt → UNKNOWN →
  COMPLETED by inquiry with one SubmitTransfer; PN0 accepted under the hold stayed RECEIVED.
- S5 list 201 (PH IN_LEDGER); partner retries of PL1's reference and key → 409 dr-hold; NGB's file → PH SETTLED,
  PL1/PL2 MATCHED; Present ×2; recreate PH's entry 409, PL1 and PL2 200 → SETTLED; PL1's DC2 webhook ≥ 1000000.
- S6 resume of another declaration 409; resume 200; PN0 re-driven and COMPLETED; PN1 COMPLETED on DC2; every drill
  payment posted exactly once. Runbook: HOLD_ON_START > DECLARE > EPOCH > FULL_MODE > RECREATE > RECREATE > RESUME.

### Defects found in M11
55. `@Transactional` ended up on the new `DR_HOLD` constant instead of `accept()` (compile error caught by CI);
    moved back, so the accept path keeps its single transaction (D-015 unchanged).

### M11 limits
- One broker, MI, APIM and NGB/partner mock serve both sites; a real DC2 has its own (CH-31) and the fence is the
  ISP/NGB/CPR block on authenticated request (Q-044, Q-046), not a container stop.
- FAST mode (dispatch gate proven active all window) is declarable but the drill exercises FULL only; the audit-store
  input (CH-44 §5.4) is not wired.
- The UNMATCHED_BANK_RECORD break joined to a Present entry stays open for people to close after recreation.
- Accepts are not refused (503) during stage B, by the D-015/D-011 constraint; rows accepted under the hold are new
  by construction (`held_at`) and are re-driven at resume.

## M10 DR lost-window register + NGB holiday calendar (2026-12-15)

CH-40 §6.3 and TBL-CH40-07 (D-CH33-3; DR holds per TBL-CH36-09); the M9 holiday limit.
- **Register** (`DrRegisterService`, V9 `mx_dr_declaration`, `mx_lost_window`, `mx_dr_hold`, `mx_lost_window_event`):
  `POST /v1/dr/lost-window` loads Orbit Pay's list (or DC1's copied lost window, or the audit store's) as one
  declaration, all or nothing, with operator + approver tokens (`dr.register`). Each entry holds `ROW` (listed
  mx_txn_id) and `REF` (client + partner reference); an entry DC2 already holds is `IN_LEDGER` and holds nothing.
- **Matching** (scheduled with reconciliation): listed mx_txn_id + a record with its derived e2e_id → `MATCHED` (the
  record's UNMATCHED_BANK_RECORD break joins); listed without id + exactly one unmatched record of equal amount,
  currency and creditor, booked within accepted date −1 … +3 days → `CANDIDATE` (two or more: left to people);
  nothing by T+1 10:00 (+03:00, next NGB business day) → `ESCALATED`, holds kept. Unlisted MXE records stay
  UNMATCHED_BANK_RECORD and are never re-sent.
- **Release**, four-eyes with verified operator and approver tokens: `POST /{id}/present` cites the record (its
  derived e2e_id, or an unmatched record of equal amount, currency and creditor; one record, one entry);
  `POST /{id}/absent` needs NGB's window report or letter, the finality window passed (`mxtl.dr.finality-window`,
  placeholder 2 days; lab 1 day) and still no record. Holds end with their entry (DB CHECKs: outcome, evidence, two
  different names).
- **NGB holidays** (`mxtl.lost-window.holidays`, ISO dates): never a business day, never a LOST_WINDOW break, and
  skipped when computing the next business day's deadline (lost windows and T+1 escalation).
- **Tests:** `DrRegisterIT` (1, end to end), `LostWindowIT` (holiday); `scripts/e2e/dr-cases.sh` G1–G4; the lab
  holiday is generated per run (`.e2e/ngb-holidays`) and checked by `lost-window-cases.sh`; oracle O18 (holidays) and
  O19 (DR register).

**Verified: run 49478954068 (2945a2a), all 7 jobs green** (ledger incl. `DrRegisterIT` 1, `LostWindowIT` 1 with a holiday, `ApprovalIT` 5, `CorrectionIT` 3, `BreakIT` 7, `ReversalIT` 7, `FeeSagaReconIT` 12; MI; contracts; Helm; compose e2e with G1–G4 and oracle O1–O19 PASS over 71 transactions; k8s-e2e; images).
- G1 declaration without operator token 401, one person on both tokens 422, two people 201; E5 IN_LEDGER without
  holds. G2 E1 MATCHED (its UNMATCHED_BANK_RECORD break joins), E2 CANDIDATE, E3 ESCALATED, E4 OPEN; the unlisted
  MXE record stays UNMATCHED_BANK_RECORD. G3 refusals 401/422/422/409/422/409/422, no hold released. G4 E1 and E2
  PRESENT, E3 ABSENT on NGB's window report, holds released with evidence and two verified names; E4 still held.
- Lab NGB holiday (2026-12-06 (Sun)) opened no LOST_WINDOW break.

### Defects found in M10
54. The DR matcher could see a settlement record before reconciliation classified it, so an entry went MATCHED before
    its UNMATCHED_BANK_RECORD break existed and never joined it. Listed entries now match only reconciled records, and
    each run joins breaks opened later.

### M10 limits
- Holds are recorded, not enforced: refusing accepts (`409 dr-hold`) and claims on held keys/references extends
  D-011/D-016 and D-021 (CH-36 TBL-CH36-09), which stay unchanged until you approve that extension (M11 with the
  failover drill). **M11: approved (P-010) and enforced.**
- Recreating a Present row under its mx_txn_id (or NGB's e2e_id for a candidate), the DR attempt and `DR_EPOCH` are
  runbook steps for M11; `resolved_mx_txn_id` records the identity to recreate. **M11: done.**
- `KEY` holds (idempotency keys) are not loaded: Orbit Pay's list format is open (Q-045). **M11: optional `idempotency_key` per entry loads a KEY hold.**

## M9 Operator identity + lost settlement windows (2026-12-15)

CH-47 TM47-03/TM47-04 (operator and approver both authenticated); CH-40 §4.2 delivery calendar; T40-24.
- **Operator identity:** every operations action needs `X-MX-Operator`, the operator's own RS256 token
  (`use=operator`, role `ops-operator`, `act` + `tgt` bound, single use). Actions: break acknowledge, bank query,
  bank answer, propose, write-off proposal; reversal request, refusal and confirmation; refund release; saga resolve;
  file revalidation. Approver tokens now carry `use=approval`, so neither kind can stand in for the other. Operator ≠
  approver (and the two write-off approvers distinct) is enforced between **verified subjects**; body
  `operator`/`actor`/`approver` names are ignored. Both kinds are recorded in `mx_approval_use` (`kind`, V8).
  Break approve/reject compare the approver token's subject with the proposer, who was authenticated at proposal.
- **Lost settlement windows** (`LostWindowService`, `mxtl.lost-window.*`): from the first regular file's business date
  (or `from`), every NGB business day (Sunday–Thursday, placeholder Q-058) still without a DONE regular file after
  06:00 +03:00 on the next business day opens a P1 `LOST_WINDOW` break (`LOST_WINDOW:DAY:<date>`); a sequence number
  still missing within a business year `seq-grace` (2 h) after a later file arrived opens `LOST_WINDOW:SEQ:<year>:<n>`.
  They escalate through the normal ageing and close themselves (AUTO_MATCHED, citing the file; V8 closure CHECK) when
  the file is reconciled. Note: CH-40 §6.3 uses "lost-window register" for DR-held *payments* (TBL-CH40-07,
  D-CH33-3); that register is still not built, and this one tracks undelivered *files*.
- **Year-end sequence reset (T40-24):** contiguity and HELD promotion are per business year; file 1 of a new year is
  staged; a second regular file claiming a (year, sequence) already accepted is quarantined (unique index, V8).
- **Tests:** `LostWindowIT` (1, end to end over days, escalation, closure, year reset, sequence gap), `ApprovalIT`
  (5); `scripts/e2e/lost-window-cases.sh` L1–L3, A2; every case script mints operator tokens (`approval.sh`); oracle
  O17 extended to operator tokens (break events, reversal actions, refund releases, saga resolutions, revalidations)
  and O18 (every due business day has a DONE file or an open lost-window break; no break on a non-business day; one
  regular file per year and sequence).

**Verified: run 49473471714 (aa1e271), all 7 jobs green** (ledger incl. `LostWindowIT` 1, `ApprovalIT` 5, `CorrectionIT` 3, `BreakIT` 7, `ReversalIT` 7, `FeeSagaReconIT` 12; MI; contracts; Helm; compose e2e with every case script on operator + approver tokens and oracle O1–O18 PASS over 71 transactions; k8s-e2e; images).
- L1 file for 2026-12-03 → 7 open P1 lost windows, none on Friday/Saturday; L2 the 2026-12-06 break escalated, NGB's
  late file → CLOSED AUTO_MATCHED citing it (OPEN > ESCALATED > CLOSED); L3 second file claiming sequence 6 of 2026 →
  QUARANTINED, 2026-12-07 stays a lost window.
- A2: no operator token, an approver-use token, a token for another break 401; no operator role 403; valid token →
  event actor is the token subject (body ignored); operator and approver tokens naming one person → 422.

### Defects found in M9
53. `ApprovalIT` built tokens inside `assertThrows` lambdas (checked exception); tokens are now built first.

### M9 limits
- The NGB calendar has no holidays: a bank holiday opens a LOST_WINDOW break that people close (NGB letter). **M10: holiday calendar done.**
- Lost windows are detected per file, not per payment; the DR lost-window register (TBL-CH40-07) is open. **M10: register done (holds not yet enforced).**
- Roles still come only from the IdP token; no role administration in MXTL.

## M8 Settlement corrections + approver identity (2026-12-15)

CH-40 §4.3 labelled corrections and four-eyes revalidation (T40-05, T40-24); CH-47 TM47-03/TM47-04 (G-02).
- **Corrections:** header field 9 `replaces` names the corrected NGB file. A correction is refused into quarantine
  when its original is unknown or HELD, or when a correction of that file was already accepted. It has its own NGB
  file ID, stands outside the sequence (no gap check; `max(file_seq)` ignores corrections) and is reconciled only
  after its original is DONE. Records: identical → `REPEAT`; changed (same e2e_id, ngb_ref, type) →
  `BREAK_CORRECTION` (CORRECTION break; RECON_EXCEPTION from UNKNOWN/COMPLETED/SETTLED/FAILED); an original record
  the correction drops → `WITHDRAWN_IN_CORRECTION` break (P1) with `SETTLEMENT_BREAK` → RECON_EXCEPTION on its row,
  else a note. Never an automatic undo: rows leave RECON_EXCEPTION only through four-eyes `mx_resolve` (M7).
- **Revalidation:** `POST /v1/settlement-files/{id}/revalidate` re-validates a QUARANTINED file's stored bytes
  (never re-uploaded) with the same parser and register checks; success stages the same row once (STAGED, or HELD on
  a gap), otherwise it stays quarantined with the new reason. Every attempt is kept in `mx_file_revalidation` (V7,
  append-only, approver ≠ operator).
- **Approver identity:** break approve/reject/write-off, reversal request/refusal/confirmation, refund release, saga
  resolve and file revalidation need `X-MX-Approval` (write-off also `X-MX-Approval-2`): an RS256 JWT from the
  operations IdP with `iss`, `aud=mxtl-approvals`, `sub`, `iat`/`exp` (≤ 15 min, 60 s skew), `jti`, `roles`
  (`ops-approver`, or `finance-approver` for write-offs and refund releases), `act` (the action) and `tgt` (the id).
  MXTL (`ApprovalVerifier`) checks the signature against the issuer's public key, then records the `jti` in
  `mx_approval_use` (V7) before the action: single use, bound to action and target. The approver is the token's
  `sub`; body `approver` fields are ignored. 401 missing/invalid/replayed/foreign/expired, 403 role, 422 approver =
  operator or the same person twice, 503 no issuer key (fail closed). Chart `mxtl.approvals.publicKeySecret` (ESO
  Secret from Vault, off by default); compose generates a dev-only keypair per run.
- **Tests:** `CorrectionIT` (3), `ApprovalIT` (4); `scripts/e2e/correction-cases.sh` A1, C1–C4; every earlier case
  script now mints approver tokens (`scripts/e2e/approval.sh`); oracle O16 (corrections) and O17 (approver tokens
  for every closure, write-off, operator reversal action, refund release, saga resolution, revalidation).

**Verified: run 49462619045 (6fdb879), all 7 jobs green** (ledger incl. `CorrectionIT` 3, `ApprovalIT` 4, `BreakIT` 7, `ReversalIT` 7, `FeeSagaReconIT` 12; MI; contracts; Helm; compose e2e with A1, C1–C4 and oracle O1–O17 PASS over 71 transactions; k8s-e2e; images). The e2e job was re-run once for a Maven Central resolution flake.
- A1 on revalidate: no token, foreign key, expired, other file, other action 401; wrong role 403; nothing recorded;
  approver = operator 422; valid token → 422 still-quarantined (attempt recorded, approver from the token); replay 401.
- C1 correction before its original → QUARANTINED; C2 original DONE, own revalidation 422, revalidation 201 (staged
  once), again 409; P REPEAT (SETTLED), Q BREAK_CORRECTION → RECON_EXCEPTION, R WITHDRAWN_IN_CORRECTION →
  RECON_EXCEPTION; C3 second correction → QUARANTINED; C4 both closed four-eyes with approver tokens (no token 401).
- Every earlier case (saga refund release/resolve, reversal request/refusal/confirmation, break approve/reject/write-off)
  passes with signed approver tokens; one-approver write-off is now 401 (second token missing).

### Defects found in M8
50. CorrectionIT used `10.000` IQD amounts; IQD accepts no decimals (CS-PAY profile), so accept refused them.
51. A MISSING_IN_FILE break closed by people (NGB letter → COMPLETED) was re-flagged by the next regular file's second
    pass (payment back in RECON_EXCEPTION with only a CLOSED break). The second pass now skips rows with a CLOSED
    MISSING_IN_FILE break; oracle O12 now requires an **open** break for every RECON_EXCEPTION.
52. Oracle O16 counted the four-eyes MANUAL_RESOLUTION of a correction break as "moved by a correction"; it now checks
    settlement entries only.

### M8 limits
- The operator is still asserted by the caller (only the approver is authenticated); an operator session token is
  the next step. **M9: done.** Roles come from the IdP token; no role administration in MXTL.
- A token is consumed even when the action it approves is then refused (409/422): the approver asks for a new one.
- Year-end sequence reset (T40-24 third case) and the lost-window register are not built. **M9: year reset and lost settlement windows done.**
- Ageing buckets and owners are still placeholders (Q-059).

## M7 Break workflow (2026-12-15, done)

CH-40 §6 (TBL-CH40-06, FIG-CH40-02), the M6 limits and Gap 3's remainder.
- **Break lifecycle (`BreakService`):** OPEN / ESCALATED → INVESTIGATING ⇄ BANK_QUERY → PROPOSED → CLOSED
  (approver ≠ operator) or back to INVESTIGATING on rejection (not by the operator); INVESTIGATING →
  WRITE_OFF_PROPOSED → CLOSED `WRITTEN_OFF` with two finance approvers distinct from the operator and each other.
  The reconciliation job adds TIMING → OPEN when the tolerance passes, TIMING → CLOSED `AUTO_MATCHED` when a later
  record matches (the record is the evidence), and OPEN / INVESTIGATING / BANK_QUERY → ESCALATED past the due time.
  V6: append-only `mx_break_event` (immutable trigger, backfilled opening events), proposal evidence columns,
  closure CHECK `mx_break_closure` (two names, a third for WRITTEN_OFF, or AUTO_MATCHED citing its record).
- **`mx_resolve`:** the only way out of RECON_EXCEPTION, applied at approval: a MANUAL_RESOLUTION journal row
  naming the break and both people, re-checked under lock. Evidence rules: SETTLED needs NGB's posting record;
  COMPLETED a posting or NGB's letter; FAILED NGB's letter and no posting in any file (D-CH40-2); REVERSAL_PENDING
  and REVERSED NGB's REV record or letter (D-CH40-3, so allowed even while `reversal_mechanism` is unknown).
  Flagged rows are refused (they close through OP_* four-eyes). A changed customer status raises a webhook.
- **Reversal confirmation by operations:** `POST /v1/transactions/{id}/reversal-confirmation` (four-eyes,
  NGB's letter or REV record of this payment) → REVERSED; UNEXPECTED_REVERSAL now closes as MANUAL_RESOLUTION →
  REVERSAL_PENDING, then REVERSAL_CONFIRMED (TBL-CH40-06).
- **Endpoints:** `/v1/recon/breaks` (list, `?status=`), `/{id}` (with events), `/{id}/acknowledge`, `bank-query`,
  `bank-answer`, `propose`, `approve`, `reject`, `write-off`, `write-off/approve`.
- **Alert-ready pull metric:** MI's `SettlementFetchFaultSeq` reports each fault to MXTL
  (`POST /v1/settlement-files/pull-faults`): `mx_settlement_pull_faults_total{code,phase}` (bounded labels) and
  `mx_settlement_pull_consecutive_faults` (reset when MI lists NGB's folder). Alerts in
  `deploy/observability/alerts.yml`: `SettlementPullPoolBusy` (700110, page), `SettlementPullFailing` (3+ runs),
  `ReconBreakP1Overdue`, `ReconBreakEscalated` (gauges `mx_recon_breaks_open`, `mx_recon_breaks_overdue` in the SQL
  exporter).
- **Tests:** `BreakIT` (7: T40-20 closure and write-off, TIMING auto-close, escalation, evidence rules,
  UNEXPECTED_REVERSAL by record and by letter, pull metrics); `scripts/e2e/break-cases.sh` X1–X8 (every M5/M6 break
  type closed four-eyes; SFTP stopped to prove the metric path); oracle O14 (break register) and O15 (mx_resolve),
  O12/O13 extended.

**Verified: run 49452072001 (202657d), all 7 jobs green** (ledger incl. `BreakIT` 7, `ReversalIT` 7, `FeeSagaReconIT` 12; MI; contracts; Helm; compose e2e with X1–X8 and oracle O1–O15 PASS over 71 transactions; k8s-e2e; images). X1 own closure 422, second person → SETTLED; X2 bank query/answer, SETTLED without posting 422, COMPLETED on letter; X3–X7 every remaining break type CLOSED, UNEXPECTED_REVERSAL → REVERSAL_PENDING → REVERSED by its REV record, REFUND_AND_REVERSAL WRITTEN_OFF by two finance approvers; no payment left in RECON_EXCEPTION; X8 SFTP stopped → `mx_settlement_pull_faults_total{code="700101",phase="LIST"}` after 20 s.

### M7 limits
- Approver identity is asserted by the caller (no separate authenticated session yet; TM47-03/TM47-04, G-02). **M8: done.**
- Ageing buckets and owners are placeholders (1 h P1, 1 day otherwise; Q-059); no reassignment to a named person.
- Corrections (`replaces`, `BREAK_CORRECTION`, `WITHDRAWN_IN_CORRECTION`) and the lost-window register are not built. **M8: corrections done; lost-window register open.**

## M6 Reversals + M5 production hardening (2026-12-15, done)

Bank reversals per CH-40 D-CH40-3 and CH-36 TBL-CH36-04, and the M5 production limits.
- **MXTL:** `ReversalService` (four-eyes `REVERSAL_REQUESTED` COMPLETED/SETTLED → REVERSAL_PENDING, refused while
  `reversal_mechanism` is `unknown` (Q-051), on any other state, on a flagged row or with a linked refund;
  four-eyes `REVERSAL_REFUSED` back to the state before, kept in `state_before_reversal`, V5). REV records:
  `REVERSE` → REVERSED, `BREAK_DUPLICATE_REVERSAL` (new), `BREAK_REFUND_AND_REVERSAL` (P1), `BREAK_UNEXPECTED_REVERSAL`,
  `BREAK_EVIDENCE`. Partner status REVERSING / REVERSED (CH-06 §7C; OAS enum gains `REVERSING`), each a webhook with
  a higher sequence. A refund is refused after a matched REV. Profile `MXTL_RECON_REVERSAL_MECHANISM`, chart
  `mxtl.recon.reversalMechanism` (default `unknown`).
- **Settlement cadence per environment:** MI's task ticks every 15 s; each run first takes MXTL's poll slot
  (`POST /v1/settlement-files/poll-slot?min_seconds=…`, V5 `mx_poll_slot`) with `ngb.sftp.poll.seconds` (chart
  `mi.ngbSftp.pollSeconds`, default 300; lab 10). One UPDATE decides, so only one MI node lists NGB's folder.
- **MI egress (chart, off by default):** `mi.egress.ngbSftp` / `mi.egress.cpr` render additive NetworkPolicies
  (`cidrs` for production private links, `peers` for labs); the zone default-deny is unchanged.
- **k8s-e2e:** PermitFeesAPI imported with its real scope (`permits:read`), mutual SSL and its own certificate
  alias; K1 quote → PERMIT_FEE → REGISTERED (one CPR call) and K2 settlement file over SFTP → SETTLED, with CPR (8091)
  and SFTP (22) reachable **only** through the chart egress values (the lab rule opens 8080).
- **Tests:** `ReversalIT` (7), `ReversalServiceTest` (2), `DomainRulesTest` (12); `scripts/e2e/reversal-cases.sh`
  V1–V5; oracle O13 (reversals) and O9 on the latest-sequence webhook; NGB mock REV records.

**Verified: run 49446327812 (4f3f6f6), all 7 jobs green** (ledger incl. `ReversalIT` 7, `ReversalServiceTest` 2, `DomainRulesTest` 12, `FeeSagaReconIT` 12; MI; contracts; Helm; compose e2e; k8s-e2e; images).
- V1 one-name request 422; two names → REVERSAL_PENDING, partner REVERSING. V2 NGB refusal → SETTLED, partner
  COMPLETED. V3 request on FAILED 409; with a linked refund 409 `refund-linked`. V4 re-sent file 2 over SFTP:
  requested reversal REVERSED (partner REVERSED); unrequested REV on SETTLED → RECON_EXCEPTION +
  UNEXPECTED_REVERSAL, partner keeps COMPLETED; REV citing another `ngb_ref` → evidence only; REV of the refunded
  fee payment → P1 REFUND_AND_REVERSAL. V5 second REV → P1 DUPLICATE_REVERSAL, state stays REVERSED.
- Oracle PASS (O1, O2, O4, O5, O9, O10, O11, O12, O13) over 71 transactions and 73 settlement records.
- k8s-e2e: K0 MI-labelled pod reads NGB SFTP's banner through `mi-egress-ngb-sftp`; K1 quote 200 → PERMIT_FEE 202 → saga REGISTERED, one CPR call (via `mi-egress-cpr`); K2 settlement file over SFTP → DONE, fee payment SETTLED (52 MATCH), partner sees COMPLETED; negatives, k6 (350/350) and webhook unchanged.

### Defects found in M6
45. Partner status for REVERSAL_PENDING was `REVERSED` (told the partner too early); now `REVERSING` per CH-06 §7C.
46. Oracle O9 compared every accepted webhook with the current status; a payment that moves on (COMPLETED →
    REVERSING → REVERSED) broke it. Only the highest-sequence accepted webhook must match.
47. CI: `azure/setup-kubectl@v4` without a version fell back to kubectl v1.15.0 (`--dry-run=client` unknown);
    pinned v1.34.2.
48. Chart: MI's SFTP key was mounted inside the `gateway-jwt` secret volume (`/home/wso2carbon/secrets/sftp`);
    nested mount points in atomic secret volumes are unreliable. Now its own path `/home/wso2carbon/sftp-key`.
49. k8s lab SFTP server: under containerd `RLIMIT_NOFILE` is ~1.07e9 and OpenSSH, chrooted without `/proc`, closes
    every descriptor up to it: each SFTP session spun for minutes after a successful login. The sidecar caps
    `ulimit -n 65536` (compose's Docker default 1,048,576 hid it).

### M6 limits
- `reversal_mechanism` stays `unknown` in the chart until Q-051: production refuses every `REVERSAL_REQUESTED`;
  the lab runs `file` (NGB's REV record confirms). ~~NGB-letter confirmation, MANUAL_RESOLUTION → REVERSAL_PENDING,
  break closure and write-off~~ built in M7.
- Production egress CIDRs for NGB SFTP and CPR are not known (Q-058, CH-46): the values ship disabled.
- **File connector 7.x has no operation timeout for a stalled SFTP server** (alert-ready metric since M7): a session that authenticates and then
  never answers keeps its pool connection; every later poll ends `FILE:POOL_BUSY` (700110) until MI restarts.
  Alert on 700110 (CH-50 RC-01); a per-operation deadline needs connector support (re-check on U27+, Q-001).

## M5 CPR saga + reconciliation (2026-12-14, done)

Permit-fee saga (CH-45: D-026, D-CH45-1, D-CH45-2) and settlement import (CH-40: D-CH40-1, D-CH40-2).
- **MXTL:** `V4__fee_saga_and_reconciliation.sql` (quote, saga, step, journal, settlement file/record, break);
  `SagaService` (states, CPR outcome classification, timers, four-eyes refund release and resolution),
  `SettlementIngest` (SHA-256 marker, strict TBL-CH40-03 parse, quarantine, sequence HELD), `ReconService`
  (`mx_recon_classify`, TBL-CH40-04 actions, missing-in-file pass). Payments gain optional `quote_id` (fp2).
- **MI:** `PermitFeesAPI` (QuoteFee, mapped fields recorded before answering), `CprStepInbound`/`CprStepSeq`
  (claim, CPR XSD, attempt record, one call, classified outcome), `ngbSftp` + `SettlementFileTask` /
  `SettlementFetchSeq` (File connector 7.0.0 over SFTP, read-only, key login, host key pinned).
- **APIM:** `PermitFeesAPI` project (`permits:read`); Payments OAS gains `quote_id`.
- **Lab:** stateful CPR mock, `atmoz/sftp` serving the NGB mock's settlement folder read-only (dev-only keys per
  run), `scripts/e2e/saga-recon-cases.sh`, oracle O11 (saga) and O12 (reconciliation).

**Verified: run 49393618737 (68770a3), all 7 jobs green** (ledger incl. `FeeSagaReconIT` 12 tests, MI, contracts,
Helm, compose e2e, k8s-e2e, images):
- F1 quote reused on a second GET, wrong amount 422 `quote-invalid`, PERMIT_FEE paid, one RegisterFeePaid,
  REGISTERED. F2 CPR reply after MI's timeout: CPR_UNKNOWN, refund release refused (409 `not-compensating`),
  one-person resolution 422, four-eyes resolution REGISTERED, one attempt record. F3 listed refusal:
  COMPENSATING, one-person release 422, two-person release 201, repeat release makes no second refund, REFUNDED.
  F4 QUOTE_EXPIRED: LATE_REG_REQUESTED, one late registration, REGISTERED, two attempt records. F5 permit outside
  the CPR schema: step DEFECT, nothing sent to CPR, saga PAID awaiting review.
- R1 full match SETTLED; R2 amount mismatch RECON_EXCEPTION + FIELD_MISMATCH break, partner still sees COMPLETED;
  R3 missing in file RECON_EXCEPTION + MISSING_IN_FILE break; R4 unknown record UNMATCHED_BANK_RECORD break, no
  transaction created; R5 truncated file QUARANTINED, nothing staged. 66 earlier payments settled by match.
- Oracle PASS over 71 transactions, 7 sagas, 68 settlement records (O1, O2, O4, O5, O9, O10, O11, O12).
- k8s-e2e unchanged and green (MI carries the new artifacts; the SFTP task fails harmlessly there, see below).

### Defects found in M5
35. File connector 7.x: the CAR plugin resolves the connector's drivers from its `descriptor.yml`;
    `smbj 0.14.0.wso2v2` is in no reachable repository. SMB is unused, so `connector-config.json` omits it.
36. File connector 7.x `listFiles`/`read` require `responseVariable` even with `overwriteBody`.
37. The blocking sender appends the API's `REST_URL_POSTFIX` to uri-template endpoints too: `/v1/quotes` became
    `/v1/quotes/{permit}/fee` (404). `PermitFeesAPI` removes it once.
38. Blocking calls build responses with `axis2_blocking_client.xml`, which lacks deployment.toml's
    `application/problem+json` builder: RFC 9457 bodies failed as XML. The MI image patches the template.
39. After a blocking call in a GET resource, `NO_ENTITY_BODY` and a non-JSON message type dropped the body;
    `PermitFeeRelaySeq` sets both.
40. APIM had no `application/problem+json` builder: with response schema validation the partner got an empty
    422 body. Added to the e2e toml and to `values-gw.yaml`.
41. The quote echoed CPR's `25000.000`; IQD partners may send 0 decimals, so paying the quote was rejected
    (`too-many-decimals`). The quote now states the partner precision; an unpayable fee is not recorded.
42. `GET /v1/quotes/live` bound `permitId`, not `permit_id` (snake_case covers JSON only).
43. Missing-in-file compared `completed_at` with NGB's second-precision creation time; a payment completed in
    that second was not expected. Now compared at second precision (it is expected in the next file).
44. CI: a Central 429 left a cached "missing" marker (setup-java cache); `mvn -U` re-checks. k8s-e2e: verified
    cert copy into the probe pod (exit 58 once) and re-opened edge port-forward before k6.

### M5 limits and lab-only differences
- File connector 7.x worked on the **GA** MI 4.6.0 image in the lab; the handbook ties it to U27+ (Q-001):
  re-verify on the subscription image.
- ~~`SettlementFileTask` fixed 20 s; no egress to NGB SFTP or CPR; k8s-e2e without PermitFeesAPI~~ closed in M6
  (poll slot per environment, chart egress values, K1/K2 in kind).
- The CPR response hash covers the mapped fields MI forwards, not the raw SOAP bytes (no digest mediator without
  a class mediator).
- Refund transactions (`client mx-saga`) emit webhooks to the lab's default target; production needs no partner
  webhook for internal refunds (or an ops target).
- Not built: CPR registration windows and paused clocks, the lost-window register, corrections (`replaces`),
  WS-Security signing toward CPR (CH-41), agency calendar check. (Bank reversals: M6.)

## M4 APIM on Kubernetes (2026-12-14, done)

Pattern 3 on the official `wso2/helm-apim` charts (`deploy/helm/apim/`, tags `*-4.7.0-5`: ACP on PostgreSQL in
Z3, TM in Z2, Universal Gateway in Z1), backend JWT (base64url), header-based partner mTLS behind a Z1 edge,
certificate-bound tokens, zone NetworkPolicies, the Payments API with its real scopes and `mutualssl_mandatory`,
and the `k8s-e2e` job (`tests/k8s/`, `scripts/k8s-e2e/run.sh`).

**Verified: run 49338829776 (7728af6), all 7 jobs green** (ledger, MI, contracts, Helm, compose e2e, k8s-e2e, images):
- All workloads start under the production NetworkPolicies (applied first); the only lab rule is MI -> partner mocks.
- Partner `orbitpay` (role `mx-partner`) gets a token through the edge with its certificate: scopes
  `payments:write payments:read`, `cnf.x5t#S256` equal to the certificate thumbprint.
- POST 202 -> GET 200 `COMPLETED` through edge -> gateway -> MI (HTTPS 8253, hostname-verified lab-CA certificate;
  8290 is admitted by no policy) -> MXTL -> NGB mock.
- Negatives: NEG-1 no client cert 401; NEG-1b forged `x-wso2-client-certificate` header 401 (edge overwrites it);
  NEG-2 POST without `payments:write` 403; NEG-2c GET without `payments:read` 403; NEG-2b foreign-CA cert 400 at the
  edge; NEG-3/3b/3c Z1 pods (gateway, edge, unlabelled identity) -> ledger blocked, Z2 `app=mi` control 200.
- k6 over mTLS with the bound token: 350/350 checks, p99 260 ms; 51 signed webhooks verified at the partner mock.

**Hardening verified: run 49358765337 (9f5cc1b), all 7 jobs green:**
- Gateway -> MI is **mTLS**: the gateway presents its own `gateway-tls` key (chart value `keystores.tls`,
  lab-CA signed); MI's 8253 listener requires it (`listener.verify_client = "require"`, own listener truststore).
  NEG-4: a gateway-labelled Z1 pod without a client cert is refused at the handshake (curl exit 35, MI sent
  CertificateRequest); NEG-4b: a foreign-CA client cert is refused (exit 35); CTRL-4: the gateway's cert completes
  TLS and MI's backend-JWT handler answers 401 (no JWT). The partner flow, k6 and webhooks still pass over it.
- Resident KM validation is a deploy step, `deploy/helm/apim/configure-resident-km.sh` (`jwks` with an internal
  URL, or `pem`): k8s-e2e runs it twice and requires `changed`/`unchanged` then `unchanged` (idempotent).

### Defects found in M4
18. `kind load docker-image` imports `--all-platforms` and fails on the runner's containerd store: host-platform `ctr` import.
19. Keystore Secret exceeds the last-applied annotation: server-side apply.
20. Keystore/dbscript extraction ran as the image user: run as root.
21. **Production policy:** Z3 default-deny blocked the Flyway migration Job: `mxtl-migrate-egress` added.
22. **Production chart:** `readOnly: false` rendered `readOnlyRootFilesystem: true` (Helm `default` on false): MI crashed.
23. MI runs as uid 10802 (`wso2/wso2mi:4.6.0`); chart default corrected, group left to the image.
24. **Production policy:** Z2 `mi-ingress` selected gateways by a label the official chart does not set: now `product: apim`.
25. The chart required External Secrets CRDs: `global.externalSecrets=false` for labs.
26. **Production params:** `mutualSslCerts` entries need `keyType` (APIM 4.7 import NPE), and apictl ships certificates only
    with a params *directory* (`params.yaml` + `certificates/<keyType>/<file>`); `path` is the file name.
27. APIM 4.7 import writes `Client-certificates/{PRODUCTION,SANDBOX}/client_certificates.json` and fails if the SANDBOX
    folder is absent: the import ships both folders.
28. The Key Manager reads the token-request certificate header as bare Base64 (no URL-decoding), the gateway as
    URL-encoded PEM: the edge sends each its format (njs on `/oauth2/token`).
29. **Production values:** the gateway reloads registered partner certificates every 10 min by default; set to 60 s.
30. Gateways validate Resident-KM JWTs via a JWKS URL built from the control plane's public hostname (unresolvable
    in-cluster): lab sets the Resident KM to `PEM` validation (URL-encoded value, the KM listener URL-decodes it).
31. **Production API definition:** POST's `payments:write` was only in the OpenAPI global `security`; APIM derives
    resource scopes from operation-level security, so POST had **no scope** (NEG-2 caught it). Now operation-level;
    k8s-e2e asserts the resource scopes after import.
32. Publisher indexing lag after import: Publish is retried.
33. Maven Central answered HTTP 429 to CI runners for minutes: the MI-provided jars are now written straight into
    the local repository layout (no plugin download).
34. In-cluster probes with `kubectl run -i` dropped output intermittently (and read `$?` after an `echo`): long-lived
    probe pods + `kubectl exec`.

### Lab-only differences (kind)
- nginx stands in for the Z1 edge; RabbitMQ is plaintext AMQP on 5671 so the production policies apply unchanged;
  single replicas; GA images; per-run lab CA, partner certificate (its own CA) and dev-only keystore passwords.
- The KM deploy step runs with `KM_VALIDATION=pem` in the lab; production chooses `jwks` (internal URL) or `pem`.

## M3 Webhooks (2026-12-14)

Run 49250615670 (`7c6a8f8`), first run green. Design follows CH-27 D-CH27-2 and the CH-36 render/record contracts.

| Part | Implementation |
|---|---|
| Signing service | `services/webhook-signer` (JDK only): `X-MX-Signature: v1=hex(HMAC-SHA256(key, ts + "." + raw body))`, one `v1=` per active key (rotation), per-partner keys ≥ 256 bits from env (ESO from Vault); only MXTL may call it (NetworkPolicy) |
| MXTL | `mx_webhook_delivery` (V3) written in the same transaction as the final state (`event_id = evt-<outbox id>`, `sequence`); render: 200 raw body + `X-MX-Timestamp/Signature/Event-Id/Sequence/Webhook-Target`, 204 delivered, 409 lease held / not before, 404, 422, 503 signer down; 15 s delivery lease; `delivered`, `attempt-failed` (releases the lease), `undeliverable` (never overwrites a delivery); targets from a registry only (SSRF guard) |
| MI | `WebhookDispatchInbound`: **blocking** render → POST → record, so rollback is honoured (finding F1); `whPhase` classification per CH-27 §5.1; past the cap MI publishes to `mx.webhook-error` → `WebhookErrorInbound` records UNDELIVERABLE (EXHAUSTED) |
| Broker | `webhook-dispatch` → `webhook-dispatch.retry` (TTL 5 s lab / 5 min prod) → back; `mx.webhook-error` → `webhook-error` |
| Receiver mock | `mocks/orbitpay`: HMAC verified on raw bytes, constant time, 300 s window, any `v1=`; `event_id` dedupe; scripted 503 sequences; reached through Toxiproxy route `orbitpay` |

| Case | Observed |
|---|---|
| W1 COMPLETED | Delivered in 3 s; partner attempts `[200]` |
| W2 FAILED | FAILED webhook delivered in 3 s |
| W3 503, 503, 200 | Delivered in 12 s with fresh signatures; partner attempts `[503,503,200]` |
| W4 receiver down | 3 retries exhausted → UNDELIVERABLE (phase EXHAUSTED) in 21 s; partner saw nothing; `GET` still returns COMPLETED |
| O9 | PASS over 61 payments: 60 DELIVERED, 1 UNDELIVERABLE; 62 partner attempts, **0 signature rejections** (MI relays the signed bytes unchanged, F27-10) |

Simplifications vs CH-27, tracked: 401/403 go straight to permanent (no extra fresh render); partner "not before" is stored and honoured by render but nothing sets it yet; no operator re-delivery endpoint yet (runbook item); retry TTL is one value per environment.

## M2 LAB-3 parity (2026-12-14)

Run 49241728636 (`97e39e5`), all jobs green. The `e2e` job now runs, after the k6 smoke:

| Case | Fault | Expected and observed |
|---|---|---|
| A | Toxiproxy proxy disabled (connection refused) | `OUTCOME_NOT_SENT` → ledger-scheduled retry, same `e2e_id` → COMPLETED; 0 NGB calls while refused, 1 after |
| B | Toxiproxy `timeout` toxic on the reply (posted, reply lost) | `OUTCOME_AMBIGUOUS` → UNKNOWN (partner sees PENDING) → `INQUIRY_RESOLVED` → COMPLETED; 1 posting |
| C | Mock replies after 15 s (> 10 s read timeout) | UNKNOWN → inquiry → COMPLETED; no `OUTCOME_COMPLETED` row (late reply never applied); 1 posting |
| D | Documented business fault | FAILED with `fault_code=ngb:InsufficientFunds`; partner sees FAILED |

**Oracle** (`tests/oracle/check_invariants.py`, evidence = ledger journal + NGB mock journal): O1, O2, O4, O5, O10 pass over every payment of the run. A self-test proves each check fires on a bad history.

**NGB mock** is now stateful (`mocks/ngb/ngb_mock.py`): postings per `e2e_id`; `GetTransferStatus` answers from real postings (POSTED with the original reference, else NOT_FOUND); a resubmitted `e2e_id` is not posted twice.

### Defects found in M2

| # | Defect | Found by | Fix |
|---|---|---|---|
| 14 | **MI 4.6 RabbitMQ inbound ignores a rollback set after a non-blocking `call`**: `RabbitMQInjectHandler#onMessage` reads `SET_ROLLBACK_ONLY` when injection returns, before the call's response or fault, then acks | Case A (NOT_SENT payment never retried) + MI source | NOT_SENT retry moved to MXTL: `payment.retry` outbox event → `ngb-dispatch.retry` (5 s TTL) → `ngb-dispatch`, bounded at 120; claim-stage failures fall back to the D-021 re-drive. MI no longer sets post-call rollbacks. **Affects the handbook's D-CH27-2 assumption (U-062/U-063).** |
| 15 | Async endpoint faults of an inbound-injected flow go to the **inbound's** `onError`, not the sequence's; the old handler only nacked, leaving the payment SUBMITTING with no outcome | Case A (MI log) | Inbound `onError` = classifying `NgbDispatchFaultSeq` |
| 16 | WireMock inquiry stub always answered POSTED: after the dispatch deadline it could mark an unsent payment COMPLETED | Review of Case A | Stateful mock (above); O5 also guards it |
| 17 | Mock read `Content-Length` only; MI pass-through sends chunked bodies | e2e (all payments UNKNOWN, none falsely FAILED, oracle held) | Chunked decoding |

Inquiry now has its own URL (`NGB_COREBANK_INQUIRY_URL`, compose and Helm), so dispatch-path faults leave inquiry healthy.

### Not covered yet

- O3 (after the drain, nothing stuck outside final/UNKNOWN-under-inquiry), O6 (concurrency ≤ L, ≤ R), O7 (amount unchanged per hop): need mock concurrency counters. O9 done in M3; O8 (CPR) covered by O11 in M5.
- NOT_FOUND → FAILED after the finality window (10 min) is implemented and unit-covered; exercised end to end by the nightly finality job with a 90 s window (M18).
- Dispatch-deadline path (SUBMITTING > 2 min → UNKNOWN) is not exercised in e2e.

## Open items

- **Partner certificate reload in the gateway chart (found by the authorization lab, 2027-01-01, not changed):**
  `deploy/helm/apim/values-gw.yaml` sets `[transport.passthru_https.listener.ssl_profile] interval`. On the APIM 4.7.0
  release zip that key has no effect (the generated `axis2.xml` keeps 600000 ms); the working key is
  `[transport.passthru_https.listener] ssl_profile_interval`. A second timer, `[apim.certificate_reloader] period`
  (600 s), must fire too. Until fixed, a new partner certificate can take up to 10 minutes to work. Confirm on kind.

- **Decisions closed 2026-12-16:** operations listener 8081 confirmed (P-015); P-005 approved with conditions (etcd
  encryption, Secrets RBAC; release checklist §3); P-007 approved; P-013 confirmed; P-014 accepted. Still Proposed:
  P-001 (Java 21 + Spring Boot 4 for MXTL). Questions to NGB (Q-041, Q-050, Q-051, Q-058) and CPR (Q-065, Q-066) sent as drafts 2026-12-16.

- ~~Flyway image behind Boot's Flyway~~ aligned in M24: migration image and compose use `flyway/flyway:12.11-alpine` (= Boot 4.2's 12.11); compose e2e asserts V1–V14 applied, none failed, Flyway 12.x.
- `deploy/compose/mi/deployment.local.toml` mounts at `/home/wso2carbon/wso2mi-4.6.0/conf` (layout per the product's Docker distribution; confirm on the image).
- Compose e2e uses a **local API variant** (no partner mTLS, scopes stripped). Real scopes, partner mTLS and cert-bound tokens are covered by `k8s-e2e` (M4).
- Two WSO2 build inputs are taken from the MI image rather than a Maven repository (Synapse/Axis2 provided jars, the CAR plugin's axiom dependency). Replace with WSO2's subscription Nexus once available.
- ~~No operator path to MXTL in Kubernetes; SQL exporter not deployed~~ resolved in M25 (P-015): operations listener 8081 for `mx-ops`; ledger gauges from MXTL, exporter retired.
- The images job (build, Trivy, cosign) runs only on `main`; `deploy-dev` stays off until a self-hosted `mx-dev` runner exists and `DEV_DEPLOY_ENABLED=true`.

## Gaps (not implemented in v0.1)

1. ~~Webhook delivery~~ done in M3; operator re-delivery and partner "not before" done in M13.
2. ~~CPR permit-fee saga~~ done in M5; operating windows and paused clocks in M13; quote refusal, test-permit release and calendar changes in M14; quote cut-off and overrun alerting in M15; WS-Security signing in M16.
3. ~~Settlement and reconciliation~~ done in M5; egress values and cadence in M6; break workflow (closure, write-off, letters) in M7; corrections and approver identity in M8; operator identity and lost settlement windows in M9; operator view in M25 (P-015: Grafana dashboards over ledger gauges, read-token ops GETs, operations listener); a dedicated operator UI is deferred past v0.1.
4. ~~Reversals~~ done in M6 (REV records, four-eyes request/refusal) and M7 (NGB letter confirmation); remaining: real mechanism (Q-051).
5. ~~APIM Kubernetes values (Pattern 3)~~ done in M4 (incl. gateway -> MI mTLS and the KM deploy step).
6. ~~DR (D-CH33-1/2/3)~~ done: lost-window register, DR holds and NGB holidays in M10 (D-CH33-3, TBL-CH40-07); two-site failover drill with the MXTL runbook (hold on start, declare, epoch, FULL/FAST mode) in M11 (D-CH33-1/2). Lab limit: broker, MI, APIM and mocks are shared between sites.
7. ~~Payment-invariant oracle job (TBL-CH57-05)~~ done in M2 and extended to O1–O32 through M20 (`tests/oracle/check_invariants.py`, self-tests in CI, run on both DR sites in `e2e` and in the nightly soak).
8. ~~Outbox relay confirms one message at a time~~ batch confirms in M12.
9. ~~Per-partner decimal profiles (D-CH35-1)~~ done in M12.

## Roadmap

| Milestone | Content | Exit criteria |
|---|---|---|
| M1 Build green | CI green on GitHub; compose stack up; API imported; smoke passes | **Done 2026-12-14** (images job: see run status) |
| M2 LAB-3 parity | Toxiproxy faults; Case A/B/C drills; oracle job | **Cases A–D and oracle green 2026-12-14**; 1,000-payment nightly soak green 2026-12-15 (M17, run 49552775030) |
| M3 Webhooks | Signing service, MI webhook flow | **Done 2026-12-14** (W1–W4, O9) |
| M4 APIM on Kubernetes | Pattern 3 values, Key Manager, partner mTLS | **Done 2026-12-14** (k8s-e2e, run 49338829776) |
| M5 CPR + reconciliation | Saga, settlement import | **Done 2026-12-14** (F1–F5, R1–R5, O11/O12; run 49393618737) |
| M6 Reversals + hardening | REV records, reversal ops, egress values, poll cadence, k8s saga/recon | **Done 2026-12-15** (V1–V5, K1–K2, O13; run 49446327812) |
| M7 Break workflow | Four-eyes mx_resolve, write-off, letters, escalation, pull-fault metric | **Done 2026-12-15** (X1–X8, O14/O15; run 49452072001) |
| M8 Settlement corrections | Correction files, approver identity | **Done 2026-12-15** (see M8 section; O16, O17) |
| M9 Operator identity + lost windows | Operator tokens, lost settlement windows | **Done 2026-12-15** (see M9 section; O17, O18) |
| M10 DR lost-window register | Register, DR holds, NGB holiday calendar | **Done 2026-12-15** (see M10 section; O19) |
| M11 DR failover drill | Two-site drill, MXTL runbook, P-010 | **Done 2026-12-15** (see M11 section; O20–O22) |
| M12 Decimal profiles + outbox batch | Per-partner decimal profiles, batch publisher confirms | **Done 2026-12-15** (see M12 section; O23, O24) |
| M13 Webhook and CPR remainders | Re-delivery marking, partner not-before, CPR windows with paused clocks | **Done 2026-12-15** (H1–H3, K1–K3, O25/O26; run 49501608047) |
| M14 CPR window completion | Quote 503 in a window, test-permit release, overrun, cancel/shorten | **Done 2026-12-15** (K1–K5, O27/O28; run 49510358486) |
| M15 CPR quote cut-off + overrun alerting | Cut-off at validity + resolution bound, overrun gauges and alerts | **Done 2026-12-15** (K6, K7, O29, promtool; run 49515554761) |
| M16 CPR WS-Security | MI signs every CPR call (Timestamp + Body), mock verifies, key from Vault via ESO | **Done 2026-12-15** (S1–S4, O30; run 49529278153) |
| M17 Nightly soak + release readiness | 1,000-payment soak with fee sagas, faults and oracle; release checklist | **Done 2026-12-15** (soak run 49552775030) |
| M18 Open-model load + finality | Constant-arrival-rate POST/GET with thresholds; 90 s finality nightly; O31 | **Done 2026-12-15** (nightly-soak run 49559260234) |
| M19 Ramp + spike | Stepped ramp to 120 % with warm-up discarded, spike, NGB latency distribution, knee, NGB in-flight check | **Done 2026-12-15** (nightly-soak run 49571748490) |
| M20 NGB dispatch concurrency | Gate on the MXTL claim (P-014), O32, soak L check | **Done 2026-12-15** (nightly-soak run 49579731109) |
| M21 Lost-trigger recovery | Quick re-drive (payments, webhooks), gate waiting line, stale-claim window | **Done 2026-12-16** (ci 49616684678, nightly 49616764418) |
| M22 Dispatch-path alerting | MXTL gauges/counters, 7 alert rules + promtool tests, runbook, restart-case counter check | **Done 2026-12-16** (ci 49709040797, nightly 49712516837) |
| M23 Accept-path latency | Per-hop p95 (MXTL HTTP/tx/pool, MI, APIM+MI est., GC, CPU, PG) in the soak; stalls outside MX no longer called a knee | **Done 2026-12-16** (ci 49735340987, nightly 49735351020) |
| M24 Hardening | Flyway 12.11 migration image with V1–V14 check, Gaps list updated | **Done 2026-12-16** (ci 49745314811, nightly 49745326125) |
| M25 Operator view (P-015) | Ledger gauges in MXTL, alerts repointed, read token on ops GETs, operations listener 8081, Grafana dashboards | **Done 2026-12-16** (ci 49752501895, nightly 49753370426) |
| M26 Operations tooling | mxops CLI + image, Helm Job/CronJob, mx-ops NetworkPolicy, kind proof 8081 open / 8080 blocked | **Done 2026-12-16** (ci 49772050225, nightly 49772079914) |
| M27 Outbox order stress | Nightly stress of concurrent gate pumps, quick re-drives and outcomes; O24 per payment; lock-wait evidence | **Done 2026-12-16** (ci 49787641746; nightly 49787651422, 49793996870, 49800628082) |
| M28 Environment values + dev deploy | values-dev/qa/prod rendered in CI, deploy-dev on GHCR digests with a fresh partner token, approvals ExternalSecret, signer image | **Done 2026-12-16** (ci 49823719764, nightly 49824161034) |
| M29 Dev deploy checks | Preflight and post-deploy checks (ExternalSecrets incl. approvals key, mx-ops-probe), apictl env + password-stdin fixes | **Done 2026-12-16; first Dev run pending the runner** (ci 49832250329, nightly 49833339691 — soak rerun after Maven 429) |
| M30 First Dev deploy | `scripts/dev-deploy.sh` (by hand or from the job); dispatch input `deploy_dev`; apt/apk retries; mx-ops sqlite CVE fix; repository-variable scope documented | **Blocked 2026-12-17: no runner matching `self-hosted, mx-dev` takes the job** (dispatch 49955916673, 49962594407, 49973867723; probe 49982321287, 49998729746; dispatch 49998746310, 50004451189, 50012442127, 50023672408, 50032954193; nightly 50017664685 green; images green 49951487864) |
| M31 Demo console | Lab-only UI for non-technical demos: six narrated scenarios, health, ops summary; unit tests + live self-test in CI | **Done 2026-12-17** (ci 50120913981: live demo self-test PASS, oracle PASS) |
| M32 Demo four-eyes scenario | Settlement break on demand; presenter plays two officers; own approval refused, second approves | **Done 2026-12-18** (ci 50216493185: live four-eyes PASS, oracle PASS) |
| M33 Demo reset + presenter script | Reset between audiences (four-eyes closure of leftovers, complete bank file for TIMING breaks); printable script | **Done 2026-12-18** (ci 50229422859: live reset PASS, oracle PASS) |
| M34 Live reset on waiting payments; Maven mirror | Demo files list all unsettled payments (fix); `reset_waiting` live step; computed file sequences in two case scripts; Maven Central mirror action | **Done 2026-12-18** (ci 50243861134, nightly 50243877872 concurrent, both green) |
| M35 CI flake hardening | Deterministic Erlang cookie in kind; shared apictl import/publish retries for k8s-e2e and `deploy-dev`; CI health report | **Done 2026-12-18** (ci 50257050085, nightly 50257057712 concurrent, both green first attempt) |
| M36 Demo console behind a tunnel | `DEMO_ALLOWED_ORIGINS`; console links hidden off localhost; failed actions shown instead of endless polling | **Done 2026-12-18** (ci 50286185086 on main after PR #1; branch 50275784080, PR 50282013311; live through ngrok: 7/7 + reset; checklist `tools/demo-console/REMOTE_DEMO.md`) |
