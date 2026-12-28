# Platform decisions (ADR index)

Handbook decisions (D-xxx) are inherited unchanged and referenced in code comments. Decisions new to this repository are numbered **P-xxx**. Status follows the handbook's TBL-CH34-01 (Proposed → Final → Superseded).

## Inherited from the handbook

| ID | Decision | Where it lives in code |
|---|---|---|
| D-001 | APIM 4.7.0, MI 4.6.0 | images, `pom.xml`, `api.yaml` |
| D-010 | Key scope (client_id, key), 24 h | `mx_idempotency` PK, `mxtl.idempotency.retention` |
| D-011 / D-016 | 400 / 409 / 422 rules; only 202 and ledger 422 stored. **Extended by P-010 (M11):** `409 dr-hold` + `Retry-After` on a held reference or key, never stored | `AcceptService`, `Problems`, `Respond400Seq` |
| D-015 | POST always async, 202 after persistence | `AcceptService`, `LedgerUnavailableSeq` |
| D-017 | Inquiry = MI scheduled task + MXTL lease | `NgbInquiryTask`, `leaseInquiries` (SKIP LOCKED) |
| D-021 | Outbox → broker → competing MI consumers; claim fence; re-drive. **Extended by P-010 (M11):** no claim while the DR site hold is on or the row is held; DR_EPOCH raises claim versions | `OutboxRelay`, `claim`, `redriveStaleReceived`, `DrRunbookService` |
| D-023 | RabbitMQ quorum queues in Z3 | `definitions.json`, NetworkPolicies |
| D-025 | `e2e_id = 'MXE' ‖ mx_txn_id`, fixed at acceptance | `insertTransaction` |
| D-CH28-1 | MI never touches the ledger DB | NetworkPolicy, `tests/arch` |
| D-CH30-1 | Layer responsibilities | ARCHITECTURE §3 |
| D-CH37-1/2/4 | Unique-index wait + lock_timeout; fingerprint fp1; stored bytes | `insertIdempotency`, `Fingerprint`, `Json` |
| D-026 | MI records quote Q in MXTL; the payment names it by optional `quote_id`; fingerprint fp2 | `PermitFeesAPI`, `SagaService.recordQuote/checkAccept`, `Fingerprint.v2` |
| D-CH45-1 | Saga, step and timer tables; payment-linked transitions in the payment's transaction; one fenced step per CPR attempt | `V4__fee_saga_and_reconciliation.sql`, `SagaService`, `CprStepSeq` |
| D-CH45-2 | Refund only on CPR's definitive refusal: new REFUND transaction, key `saga_id:refund:n`, four-eyes release | `SagaService.releaseRefund` |
| D-CH40-1 | MI pulls over SFTP (File connector 7.x, read-only, key login, host key pinned); MXTL validates, stores, stages in one transaction | `SettlementFetchSeq`, `ngbSftp`, `SettlementIngest` |
| D-CH40-2 | Match on e2e_id with every field equal; only a full match settles; absence is never FAILED | `ReconService.classify/secondPass` |
| D-CH40-3 | Reversal corrects a processing error and needs NGB's evidence (REV record); refund is a new payment under a mandate; never both | `ReversalService`, `ReconService.classify` (REV branch), `SagaService.releaseRefund` guards |
| CH-40 §6 (TBL-CH40-06, FIG-CH40-02) | Breaks owned, timed, evidenced; closure four-eyes, write-off by two finance approvers; payment state changes only through `mx_resolve` | `BreakService`, `V6__break_workflow.sql` (`mx_break_closure`, `mx_break_event`), `ReconService` (TIMING, escalation) |

## New in this repository

### P-001 Custom services in Java 21 + Spring Boot 4 — Proposed
- **Problem:** MXTL (system of record) is custom code; which language and framework?
- **Options:** (a) Java 21 + Spring Boot; (b) Ballerina / WSO2 Integrator: BI; (c) .NET 10; (d) Go.
- **Choice:** (a). One JVM, JDK and patch stream with the WSO2 runtimes; MI extensions (handlers, class mediators) are Java too, so one skill set covers both. Mature PostgreSQL, AMQP, Testcontainers and OpenTelemetry support; virtual threads for blocking JDBC.
- **Why not (b):** strong for integration services, but the ledger needs explicit control of transactions and lock timeouts, and the hiring pool is smaller. Revisit for lightweight adapters (e.g. a future PSP onboarding) where BI's low-code view helps.
- **Why not (c):** a capable option, but a second runtime stack to patch, scan and staff.
- **Revisit trigger:** team composition; a WSO2 roadmap change that makes BI the only supported pro-code path.

### P-002 Mediation stays in MI Synapse artifacts — Final (follows D-001)
MI 4.6 artifacts built with WSO2 Integrator: MI for VS Code; no script mediators; Java only in tested extensions. Aligns with the MI Developer certification path. WSO2 Integrator 5.0 ships MI 4.6 as a profile, so this choice holds inside the unified product.

### P-003 Explicit SQL (JdbcClient), not JPA — Final
Idempotency and fencing depend on exact locking (`ON CONFLICT DO NOTHING` waits, `SKIP LOCKED`, compare-and-set). Hand-written SQL keeps that reviewable and is checked by the PostgreSQL parser in CI.

### P-004 Stored responses written by a deterministic JSON writer — Final
Replays must be byte-identical for 24 h across deployments; a library's serialiser settings must not change stored bytes.

### P-005 Secrets via External Secrets Operator — Final (approved 2026-12-16 with conditions; **changes the D-CH29-1 mechanism**)
- **Handbook:** MI reads flow secrets from HashiCorp through the Vault Java driver.
- **Here:** Vault stays the source; ESO syncs to Kubernetes Secrets, injected as env vars (`$SYSTEM:` / `$env{}`), the same for MI, MXTL and the migration Job.
- **Why:** one mechanism for every workload, no Vault driver in the MI image, rotation by ESO refresh plus a rolling restart.
- **Cost:** secrets exist as Kubernetes Secrets (etcd encryption and RBAC required); rotation needs a restart.
- **Approved 2026-12-16 on two conditions** (release checklist §3): etcd encryption at rest is enabled for Secrets in every
  cluster, and RBAC lets only ESO's service account and the consuming workloads read the synced Secrets (no human
  `get`/`list` on Secrets in the zone namespaces).

### P-006 MI replicas fixed, MXTL autoscaled — Final
MI consumer count × prefetch is the concurrency limit toward NGB (oracle O6), so MI does not autoscale. MXTL is stateless and scales on CPU.

### P-007 Dispatch deadline in MXTL — Final (approved 2026-12-16)
A SUBMITTING payment with no outcome after 2 min moves to UNKNOWN with evidence `NO_OUTCOME_BEFORE_DEADLINE`. Closes the gap where MI crashes, or its outcome report fails, after claiming.

### P-008 APIOps with apictl; workloads with Helm; images signed — Final
One pipeline: build → test → lint (architecture, contract, manifests) → image + SBOM → scan → sign → deploy (Helm `--atomic`, `apictl import --rotate-revision`) → k6 invariants.

### P-009 Approver identity by a signed, single-use token verified in MXTL — Final (M8; CH-47 TM47-03/04, G-02)
The approver presents a separate RS256 JWT (issuer = operations IdP, audience `mxtl-approvals`, ≤ 15 min, `act` and
`tgt` bind it to one action on one id). MXTL verifies it with the issuer's public key (Vault via ESO; empty key fails
closed) and writes its `jti` to `mx_approval_use` before acting: replays, a second use as the other approver and
tokens for another action or target are refused. No JWT library: JDK `SHA256withRSA` and a strict claims reader
keep the approval path small and version-independent. M9: the operator presents its own token (`use=operator`, role `ops-operator`) for every operations action; operator ≠ approver is checked between verified subjects.

### P-010 DR holds enforced on accept and claim — Final (approved 2026-12-15; **extends D-011/D-016/D-021**, D-015 unchanged)
CH-36 TBL-CH36-09 makes a DR hold refuse accepts (`409 dr-hold` + `Retry-After`) and claims on held keys, references
and rows. That changes the accept (D-011/D-016) and claim (D-021) rules, which this project keeps unchanged without
your approval, so M10 recorded holds and ended them four-eyes without enforcing them. Approved for M11:
- **D-011/D-016:** a POST whose `op_payment_ref` (`REF` hold) or `Idempotency-Key` (`KEY` hold) is on the DR register
  gets `409 dr-hold` with `Retry-After: 300`; nothing is stored (409 is never stored). D-015 (202 after persistence)
  is unchanged; accepts are not refused with 503 during the hold.
- **D-021:** `claim` refuses while `mx_dr_site.mode = DR_HOLD` (the DR site starts with it on) and on a row with a
  live `ROW` hold; the DR_RUNBOOK attempt is the one write allowed under the hold. DR_EPOCH adds E (10^6) to the
  claim_version of every non-final row, so no DC1-era claim can be reused; resume re-drives RECEIVED rows through the
  outbox, and the claim CAS fences duplicates as before.
- Webhook sequences (CH-27) gain a floor E after DR_EPOCH, and the outbox identity moves past E, so event IDs and
  sequences never collide with or regress below DC1's.

### P-011 Batch publisher confirms, one row per aggregate per poll — Final (M12; D-021/D-023 unchanged)
The relay sends a whole batch and then awaits every confirm, instead of one round trip per row. To keep the outbox's
per-aggregate order without the old "stop at the first failure", a poll takes only the earliest unpublished row of
each aggregate; a nacked, returned or late row stays unpublished and blocks only its own aggregate. Delivery stays
at-least-once; consumers keep deduplicating by message id and the claim fence.

### P-012 Partner decimal profiles in the ledger, seeded from the defaults — Final (M12; D-CH35-1)
Precision is per partner and currency in `mx_partner_currency_profile`, configured per environment and applied at
start; clients without a profile keep the currency default, and existing clients were migrated to explicit rows with
the precision they already had, so no partner's behaviour changed on upgrade.

### P-013 CPR WS-Security signed by a tested JDK XML Signature extension, not Rampart `enableSec` (M16; **implementation of CH-41 §5.1**) — Final (confirmed 2026-12-16)
- **Handbook:** MI signs Body and Timestamp after transformation with `enableSec` and a policy key (CH-41 §5.1, U-100).
- **Here:** the same wire format (WS-Security 1.0 X.509 token profile: BinarySecurityToken, Timestamp, RSA-SHA256,
  exclusive C14N, SHA-256 over Timestamp and Body) produced by `io.meridian.mi.wssec.WsSecuritySignMediator`, driven
  by the policy local entry `cprWsSecPolicy` and called by `CprSignSeq` right before every CPR call. Key and
  certificate are PEM files mounted from the secret store (Vault via ESO, `mi.cprWsSec.keySecret`).
- **Why:** a Rampart policy carries keystore paths and passwords in the registry, its use on blocking calls is not
  verified on MI 4.6, and it cannot be unit-tested outside MI; the extension is JDK-only, unit-tested (sign, verify,
  tamper, fail closed) and verified end to end against an independent verifier (the CPR mock, lxml + cryptography).
- **Cost:** a class mediator (the architecture lint now allow-lists exactly this one); WS-Security options beyond
  signing (encryption, SAML) would need Rampart or more code.
- **Confirmed 2026-12-16.** Switching back to `enableSec` would change only `CprSignSeq`. Verify the signature format
  against CPR's test endpoint once CPR provides one (Q-065/Q-066).


### P-014 Bound NGB dispatch concurrency with a gate on the MXTL claim (extends D-021) — Final (M20, finding F47; reviewed and accepted 2026-12-16)
- **Problem:** CH-32 §6 requires 2 × C + R ≤ L, assuming C consumers bound the SubmitTransfer calls. MI dispatches with
  non-blocking calls and acks on hand-off (F1), so in-flight calls follow arrival rate × NGB latency: 14 in the M19
  spike with C = 1.
- **Options:** (a) blocking dispatch call: C then bounds calls per node, but it changes the fault path (synchronous
  faults instead of the inbound `onError` classification that NOT_SENT/AMBIGUOUS rely on), needs more consumers per
  node to keep throughput, and still bounds per node, not across nodes; (b) Synapse throttle mediator (concurrency
  policy): node-local counters, a release on the response path that a fault can miss, and a reject branch to invent;
  (c) **a gate on the MXTL claim:** the claim refuses (429 `dispatch-saturated`) when `mxtl.dispatch.max-in-flight`
  payments are already SUBMITTING (claim to outcome, a superset of the NGB call), counted under a transaction-scoped
  advisory lock so concurrent claims cannot overshoot.
- **Choice:** (c). Exact across every MI node (one database), no MI fault-path change, no broker change.
- **Effect on D-021:** the claim gains a refusal reason. A refused claim is not an attempt: no ATTEMPT_STARTED, the
  row stays RECEIVED, the ledger re-triggers it through `payment.retry` (the 5 s TTL path NOT_SENT uses), and the
  re-drive of stale RECEIVED rows stays the backstop. NOT_SENT and UNKNOWN keep their meaning; D-011, D-015, D-016
  unchanged. MI acks a 429 and logs `dispatch-saturated`.
- **Cost:** claims are serialised for the length of the claim transaction (a short UPDATE); saturated payments wait
  in 5 s steps; `max-in-flight` must be set per environment (chart default 16, compose 8, 0 = off) from L − R
  (placeholder until Q-041). Metric `mx_dispatch_saturated_total`; oracle O32 checks the NGB mock's in-flight maximum.
- **M21 update:** a refused claim no longer gets a timed retry; it waits in line (`gate_waiting_since`) and each freed
  slot triggers the longest-waiting payment. Only claims younger than `in-flight-window` (30 s) count, so claims
  stranded by an outage do not block the gate. D-021's re-drive gains a quick pass (30 s since the last trigger, the
  uptime right after start) for RECEIVED payments and PENDING webhook deliveries whose trigger was lost; the 15-min
  re-drive stays the backstop and the claim's compare-and-set is unchanged.



### P-015 Operator view for v0.1: Grafana over MXTL metrics, actions through the four-eyes API — Final (option (b) approved 2026-12-16; implemented in M25)
- **Gap:** every operations action (breaks, reversals, refund releases, saga resolves, CPR windows, webhook
  re-delivery, DR register and runbook) is API-only with operator + approver tokens (P-009). There is no view of what
  needs attention beyond alerts.
- **Found while scoping (true for every option):**
  1. *No operator path to MXTL in Kubernetes.* `mxtl-ingress` (z3-core) admits only MI (Z2) and `mx-observability`;
     `mx-ops` reaches only the APIM control plane (apictl). Today an operator cannot call any four-eyes endpoint in a
     cluster; the labs use localhost.
  2. *The SQL exporter is not deployed.* `deploy/observability/sql-exporter.yaml` feeds `mx_unknown_oldest_age_seconds`,
     `mx_received_oldest_age_seconds`, `mx_outbox_unpublished_oldest_age_seconds`, `mx_webhook_undelivered_*` and
     `mx_recon_breaks_open/overdue`, used by 7 alerts (5 of them pages), but no chart or manifest runs it, and
     `pg-ledger-ingress` admits only MXTL and the migrations Job. In a cluster those alerts never fire.
  3. *Ledger GETs are unauthenticated* (breaks, sagas, CPR windows, DR site, webhooks): safe only because the network
     path is MI-only. Operator tokens are single-use and bound to one action and target, so they cannot authenticate
     browsing.
- **Options:**

| | (a) Read-only ops page served by MXTL | (b) Grafana over MXTL metrics + API for actions | (c) Defer past v0.1 |
|---|---|---|---|
| What | `/ops` HTML in the ledger: open breaks, held CPR steps, gate line, DR register, with detail rows | MXTL exposes the missing gauges itself (replacing the SQL exporter, as M22 did for dispatch); provisioned dashboards (attention, dispatch, CPR, DR, reconciliation); drill-down by the existing GET APIs; actions as today | Alerts + API only |
| Effort (lab, incl. tests) | 2–3 milestones: page, a browsing session (OIDC login to `mx-ops-idp` or a new reusable read token), CSP/XSS hardening, ingress, e2e | 1.5–2 milestones: about 10 gauges, 4–5 dashboard JSONs (compose + Helm ConfigMap), ops ingress, read token on ops GETs, promtool/e2e checks | 0 for the UI; findings 1–2 still need about 1 milestone |
| Data exposure | Payment-level detail in a human-facing page | Aggregates only in Grafana (no references or accounts in the observability zone); details only via token-checked GETs | Unchanged |
| Four-eyes tokens | Unchanged for actions; a session or read token is new auth code in the ledger | Unchanged for actions; one new token use `use=read` (role `ops-viewer`, ≤ 15 min, reusable, not bound to a target), verified by the P-009 code; required on ops GETs, not on the MI paths | Unchanged |
| NetworkPolicies | New human-reachable ingress into Z3's ledger (from an ops gateway or `mx-ops`) | Grafana → Prometheus inside `mx-observability`, no new rule; one new rule `mx-ops` (runbook/tooling pod) → `mxtl:8080`, needed for actions in any case; no rule into PostgreSQL | One new rule `mx-ops` → `mxtl:8080` (finding 1) |
| Risk | Largest new surface on the most sensitive service; UI code in the ledger's release cycle | Small: metrics and dashboards; auth change limited to ops GETs | Operators blind between alerts; finding 2 stays |

- **Recommendation: (b).** It closes findings 1–2, which v0.1 needs anyway, puts no human-facing UI and no PostgreSQL
  access next to the ledger, and keeps the four-eyes path exactly as it is. Revisit (a) after v0.1 if ops volume
  calls for it, as a separate ops service in Z2 behind SSO that calls the MXTL APIs, not as pages in the ledger.
- **If approved, the work would be:**
  - MXTL gauges for oldest UNKNOWN, oldest unpublished outbox row, oldest PENDING webhook, open and overdue breaks by
    owner and status, DR site mode and held register entries; the SQL exporter retired; existing alerts repointed
    (promtool tests updated).
  - Provisioned Grafana dashboards in compose and Helm, read from Prometheus only.
  - NetworkPolicy `mx-ops` → `mxtl:8080`, and the read token required on ops GETs (401 without it).
  - Runbook links from each alert to its dashboard panel.
  - D-011, D-015, D-016 and D-021 unchanged; MI's ledger calls unchanged.
- **As built (M25), one change from the approved text (confirmed 2026-12-16):** the operations namespace reaches MXTL on a separate
  **operations listener, port 8081**, not on 8080. On 8080, MI's ledger calls (accept, claim, outcome, saga steps,
  webhooks, settlement ingest) are authenticated by the network alone, so admitting `mx-ops` there would let any pod in
  that namespace post an NGB outcome. Port 8081 serves only the ops GETs (read token) and the four-eyes actions (their
  own operator and approver tokens); everything else answers 404 there (`OpsAccess`). NetworkPolicy: `mx-ops` →
  `mxtl:8081` only; 8080 stays MI + observability. The read token goes in `X-MX-Operator` (`use=read`, role
  `ops-viewer`, ≤ 15 min, reusable, not recorded). It is required on the ops GETs on both ports; MI's reads (a payment's
  status, the live quote, the file register lookup) need none.

### P-016 The migration Job's Secret comes from a hook ExternalSecret in the chart — Final (M37, approved 2026-12-18)
- **Problem:** the `mxtl-migrate-<revision>` Job is a `pre-install,pre-upgrade` hook and reads Secret `mxtl-owner`.
  With `global.externalSecrets: true` (Dev, QA, prod) that Secret comes from the `mxtl-owner` ExternalSecret, which was
  a normal release resource. Helm creates every pre-install hook before any normal resource, so on a **first** install
  the Job's pod waited for a Secret that Helm would create only after the hook succeeded: `CreateContainerConfigError`
  until `--timeout` (10 min in `scripts/dev-deploy.sh`), then `--atomic` rolled back. Upgrades were unaffected (the
  Secret already existed). Kind never took this path: it runs with `externalSecrets: false` and creates the Secret by
  hand, so CI stayed green. Found by reading (study plan, Appendix D W10.4); M30's first Dev install would have met it.
- **Options:** (a) make the `mxtl-owner` ExternalSecret a `pre-install,pre-upgrade` hook with a lower weight than the
  Job; (b) a bootstrap in `scripts/ci/dev-preflight.sh` that applies the ExternalSecret before Helm and waits for the
  Secret; (c) run migrations as an init container.
- **Choice: (a).** `helm.sh/hook-weight: "-5"` (the Job is now explicitly `"0"`),
  `helm.sh/hook-delete-policy: before-hook-creation`, and `target.creationPolicy: Orphan`. Helm creates the
  ExternalSecret first and does not wait for it (only hook Jobs and Pods are waited for); ESO writes the Secret within
  seconds and the kubelet retries the Job's pod until it can start.
- **Why not (b):** it fixes only the `dev-deploy.sh` path, while QA, production and anyone following
  `deploy/environments/README.md` run Helm directly; and Helm refuses to adopt a pre-created ExternalSecret unless the
  bootstrap copies Helm's ownership labels and annotations, so its spec would be duplicated outside the chart.
- **Why not (c):** migrations would run once per pod during a rolling update, instead of once before it.
- **Costs and rules that come with (a):**
  - `before-hook-creation` recreates the ExternalSecret on every upgrade. With ESO's default `creationPolicy: Owner` the
    old ExternalSecret's Secret would be garbage-collected right then; `Orphan` keeps the Secret (ESO still updates it).
  - No `hook-succeeded`: the ExternalSecret must stay to keep refreshing the password (`refreshInterval: 1h`).
  - Hook resources are not release-tracked: `helm uninstall` leaves the ExternalSecret and its Secret behind; delete
    them with the namespace or by hand. `helm diff`/`helm get manifest` do not show them.
  - Only `mxtl-owner` is a hook. `mxtl-app`, the approvals key and the MI and signer ExternalSecrets stay normal
    resources: the pods that read them are not hooks and simply start once ESO has synced.
- **Proof:** `scripts/k8s-e2e/p016-first-install.sh` (kind e2e step 4b) installs ESO with its Fake provider and does a
  fresh install in a throwaway namespace with no `mxtl-owner` beforehand: the Job migrates a stub ledger database with
  the password ESO wrote, and the Secret has no owner. It then upgrades: the ExternalSecret is recreated and the Secret
  keeps its uid. `tests/ci/check_chart_render.py` (in `deploy-lint`) fails any render where the owner ExternalSecret is
  not a lower-weight hook, keeps `hook-succeeded`, or is not `Orphan`.
- **Revisit trigger:** a move from ESO to a CSI or agent-injected secret mechanism (see P-005), or Helm gaining ordered
  creation of normal resources before hooks.

### P-017 A quarantined settlement file blocks the second pass only within the missing tolerance — Final (M38, requested by the owner 2026-12-21; refines CH-40 §5.2)
- **Problem:** `ReconService.secondPass` (COMPLETED rows missing from a file) was meant to wait for any earlier HELD or
  quarantined file, but its query checked only HELD. Payments carried by a quarantined file could get MISSING_IN_FILE
  breaks and, past the tolerance, RECON_EXCEPTION, while NGB's file showing them sat in quarantine. Making a quarantined
  file block unconditionally would have the opposite fault: one file nobody fixes stops missing-in-file detection for
  every later file. Found in the code walkthrough (section 4F).
- **Choice:** an earlier QUARANTINED file blocks the second pass while its date plus `mxtl.recon.missing-tolerance-days`
  is after the reconciled file's business date; after that it no longer blocks. A quarantined file has no parsed
  business date (the parse failed), so its date is the day it was received (UTC); a fixed file is revalidated four-eyes
  and staged under its real business date. HELD files still block unconditionally.
- **Costs:** a file whose second pass was skipped while blocked does not get one later (as before for HELD); its
  missing rows are found by the next file's second pass. The received date is a proxy: a file received late blocks a
  little longer, never shorter.
- **Proof:** `SecondPassQuarantineIT` (tolerance 2): received 1 day before the business date blocks (no break, row
  COMPLETED); received exactly 2 days before no longer blocks (MISSING_IN_FILE TIMING break, row COMPLETED).
- **Revisit trigger:** NGB file IDs or business dates becoming recoverable from quarantined bytes, or a LOST_WINDOW-style
  break for a quarantined file that outlives the tolerance.

### P-018 A refused reversal leaves a fee saga in MANUAL_REVIEW; people take it out (four-eyes `resolve`) — Final (M38, 2026-12-21; same rule as a resolved break)
- **Question:** `ReversalService.refuse` does not call `SagaService.onPaymentState`, while `request` and `confirm` do
  (walkthrough section 4F, row 9). A REVERSAL_REQUESTED on a fee payment moves a live saga (PAID, LATE_REG_REQUESTED,
  CPR_UNKNOWN, COMPENSATING) to MANUAL_REVIEW with its steps held (`PAYMENT_CORRECTION`). When NGB refuses, should the
  saga return to its earlier state automatically, or stay for people?
- **Facts from the code:**
  - A REGISTERED saga never leaves REGISTERED on a payment correction (journal `CPR_JOINS_CASE` only), so there is
    nothing to return for it.
  - Calling `onPaymentState` from `refuse` would change nothing today: the payment returns to COMPLETED or SETTLED,
    and `onOriginal` moves a saga only from PAYMENT_PENDING (COMPLETED) or ABANDONED (journal); MANUAL_REVIEW is left
    alone. "Notify" therefore means new restore logic, not one added call.
  - The same holds for a break resolved back to COMPLETED or SETTLED (`BreakService.resolve`): the saga stays in
    MANUAL_REVIEW. Today one rule covers every payment correction.
- **Choice: stay in MANUAL_REVIEW** (no code change). People take the saga out with the existing four-eyes
  `resolve` on CPR's written answer: `NOT_RECORDED` → PAID (or LATE_REG_REQUESTED) plus a new step,
  `REGISTERED` → REGISTERED, `WILL_NOT_REGISTER` → COMPENSATING.
- **Why not restore automatically:**
  - MANUAL_REVIEW has several causes (`PAYMENT_CORRECTION`, `REFUND_FAILED`, `STEP_CLOCK_REVIEW`,
    `NO_LATE_REG_OPERATION`, a guard in `releaseRefund`) and corrections can overlap (a break and a reversal on the same
    payment). Restoring would need to prove that the reversal was the only reason and nothing else happened since.
  - While the steps were held, CPR's side may have moved (an attempt closed by its deadline, CPR's own processing).
    Releasing held steps without CPR's answer risks a second registration call or a refund the evidence does not
    support (CH-13 rule 2: an unknown is never compensated).
  - Reversals are rare, manual and four-eyes already; one more reviewed step per refused reversal on a fee payment
    costs little.
- **Costs:** a reviewer must obtain CPR's written answer even when nothing happened at CPR; the saga's clocks do not
  run while it waits.
- **Proof:** `ReversalIT.refusedReversalLeavesTheFeeSagaInManualReviewUntilResolved` pins it: a PAID fee saga whose
  payment gets a four-eyes reversal request goes to MANUAL_REVIEW with its step HELD (`PAYMENT_CORRECTION`, claim
  refused `saga-not-runnable`); after NGB's refusal (payment back to COMPLETED) and a timer tick it is still
  MANUAL_REVIEW with the step HELD; `resolve` refuses one person and blank evidence (422); `resolve NOT_RECORDED`
  moves it to PAID with a new DUE REGISTER step (attempt 2, its `saga.cpr_step` event in the outbox, claimable).
  Only `CPR_WINDOW` holds are ever released (`CprWindowService`), so no timer frees a `PAYMENT_CORRECTION` hold.
- **Bug found by the proof, fixed with it:** `resolve` from MANUAL_REVIEW failed whenever the saga still had a HELD
  step (any `PAYMENT_CORRECTION` or `REVIEW` hold): `NOT_RECORDED` inserted its new step while the held one still
  counted as live on `mx_one_live_step` (S2), so the call threw `DuplicateKeyException` and the saga could not leave
  review. `resolve` now first closes every live step not yet sent to CPR (DUE or HELD) as DONE with outcome
  `RESOLVED_<decision>`, one `STEP_RETIRED` journal entry each (with both names), for all three decisions; OPEN
  attempts are still refused (`attempt-open`). The test asserts the retired step and its journal entry.
- **Revisit trigger:** refused reversals on fee payments becoming frequent, or a need for a four-eyes "release
  review" operation that restores the saga's last state from its journal without CPR evidence.

### P-019 MI looks for overdue calls every second — Proposed (2026-12-27; found by the three-tier demo)

- **Problem:** `NgbCoreBankEP` has a 10 s timeout, but MI accepted a reply after 15 s and gave up on others after 14.7 to
  23.9 s.
- **Cause:** MI does not time each non-blocking call. Synapse's `TimeoutHandler` (4.1.0-wso2v48, in MI 4.6.0) wakes on a
  fixed interval and expires calls already past their timeout. The interval is `synapse.timeout_handler_interval`, default
  15 s, which MI 4.6.0 leaves unset. The real wait is the timeout plus 0 to 15 s. Every non-blocking endpoint is affected:
  the ledger (3 s) and NGB inquiry (5 s) too. Blocking calls use the socket timeout instead and are not affected.
- **Confirmed on the real stack** (demo run 52153281143): five payments sent 2.3 s apart were expired in one sweep, within
  12 ms of each other and 89.999 s (6 x 15 s) after an earlier expiry.
- **Choice:** `[synapse_properties] 'synapse.timeout_handler_interval' = "1000"` in all four MI configurations. It has to be
  under `[synapse_properties]`: MI 4.6.0's key mappings have no `[mediation]` name for it. Measured after the change
  (run 52154492733): 10.1 to 10.9 s.
- **Why not a shorter endpoint timeout:** the spread would still be 15 s.
- **Costs:** a sweep walks the calls in flight once a second instead of every 15 s; the dispatch gate keeps those few.
  Accepts and status reads now also give up on a stuck ledger after 3 to 4 s, not 3 to 18 s, so a stall that used to
  end in a slow 202 now ends in 503. That is safe: the partner retries with the same key.
- **Also restores** the assumption behind `mxtl.dispatch.in-flight-window` (30 s, "above MI's 10 s timeout plus the outcome
  call"): with a 25 s wait plus an outcome call of up to 18 s it did not always hold.
- **Proof:** fault case E (platform e2e), `demo/three-apps/tests/measure_bank_wait.py` (demo), and
  `tests/arch/check_mi_timeout_sweep.py`, which also covers the production file that no lab runs.

### P-020 MI signs in to each bank, and routes by account number — Proposed (2026-12-28; needed by the one-screen demo)

- **Problem:** MI sent SubmitTransfer without any authorisation of its own (production relies on mutual TLS alone), and knew one
  bank only.
- **Choice:** `BankTokenMediator` (integration/mi-extensions) runs before every call to a bank. It picks the bank by the beginning
  of the receiving account's number (`BankRoutes`, a mounted properties file), and attaches this platform's own OAuth 2.0
  client-credentials token at that bank (`BankTokens`): one token per bank, kept until 30 s before it ends. The id and secret are
  read from a mounted file on every use, so a new secret needs no restart.
- **Off by default:** without `NGB_TOKEN_URL` and `BANK_ROUTES_FILE`, every payment goes to NGB without a token, as before. No
  Helm value sets them yet.
- **What a refusal means for the payment:** no token, or a second 401, means the bank did not look at the transfer: `NOT_SENT`,
  and MXTL retries. This holds only where the platform signs in to the bank; without a sign-in a 401 stays `AMBIGUOUS`,
  as before, and is never sent again (fault case F). A first 401 renews the token and sends once more with the same e2e id.
  `TransferNotPermitted` (403) is a definite "no" there too, like the other business faults. A read timeout stays `AMBIGUOUS`.
- **To confirm with each bank before switching it on:** that a 401 is always given before the transfer is looked at. If it is
  not, sending again could pay twice, unless the bank refuses a repeated e2e id.
- **Further banks use `BankRouteEP`** (address from the message, no breaker): one breaker shared by several banks would let
  trouble at one stop the others. NGB keeps its own endpoint and breaker.
- **Why not MI's built-in OAuth on HTTP endpoints:** its token call has no outcome that the sequence can tell apart (refused or
  unreachable), and the bank and its secret are fixed per endpoint.
- **Costs:** the token call blocks one dispatch thread for at most 4 s, once per token. The inquiry lease now also returns
  `creditor_ngb_account`, so that the right bank is asked.
- **Not covered:** settlement files and reconciliation still know NGB only; every bank must speak the same SOAP contract.
- **Proof:** `BankTokensTest`, `BankRoutesTest`; on real WSO2, `demo/three-apps/tests/run_cases.py` (cases e2, e3, b6, m1 to m5) and
  `check_alone.py`.

### P-021 Orbit Pay's client app is a separate product with its own registration (2026-12-28)

- **Context:** client app, middleware and bank will each be hosted separately. The client can assume nothing about the
  MXIP stack except its public addresses.
- **Decision:** `clients/orbit-pay` has its own image, compose project, settings and data. It is its own application in API
  Manager, so MXTL sees its own `client_id` and sends its webhooks to its own address (`mxtl.webhooks.targets`, built for this
  in CH-27). `orbitpay-mock` keeps every other client's webhooks. No MXIP code or contract changed.
- **Signature check:** the image contains `mocks/orbitpay/orbitpay_mock.py` unchanged and calls its `verify()`. One
  implementation, so a contract change is noticed in one place.
- **Certificates:** always checked, chain and name. `TLS_NAME` says which name to expect when the address differs (lab
  certificate: `localhost`). Proven against `wso2/wso2am:4.7.0` on 9443 and 8243 before building.
- **Checker:** `check_invariants.py --orbitpay` takes several receivers separated by commas (O9, O21, O25).
- **Costs:** registering it restarts the ledger once in the lab, because the application id exists only afterwards. The app
  signs people in with one shared password.
- **Revisit trigger:** a second real user (personal sign-in), or the app moving to its own repository.

### P-022 Northgate Bank is a separate product, reached only over HTTPS — Proposed (2026-12-28)

- **Context:** the bank is the third layer that is hosted on its own (P-021). MXIP already signs in to its banks (P-020).
- **Decision:** `banks/northgate` puts two ports around `demo/three-apps/banks/bank.py`, used unchanged: MXIP's entrance
  (HTTPS, only the token service and the transfer service) and the staff's page (own password). MI gets the bank's addresses,
  id and secret file, and trusts the bank's certificate. No contract changed.
- **Closing the bank** means no new tokens (503) and the old one ended, so MXIP records NOT_SENT and retries. A closed port
  behind a proxy could look like an unclear answer.
- **Certificates:** MI checks chain and host name for transfers and for its sign-in (measured on MI 4.6.0, no setting needed).
  A refused certificate during a transfer is error 101500, which stays AMBIGUOUS on purpose (it can also mean a connection
  that broke while sending): nothing is paid twice, the payment is FAILED after the finality window (10 min).
- **The simulator stays:** `mocks/ngb` keeps the settlement files, reversals and fault cases that the e2e suite needs.
- **Costs:** no settlement files here, so these payments stay COMPLETED.
- **Proof:** `banks/northgate/test_server.py`; on real WSO2, `scripts/e2e/northgate.sh --check` (workflow `three-layers`).
- **Revisit trigger:** a second bank to host, or settlement from this bank.
