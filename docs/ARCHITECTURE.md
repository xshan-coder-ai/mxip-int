# MXIP — Architecture

> **Fictional case study.** Meridian Exchange (MX), Orbit Pay, Northgate Bank (NGB) and Civic Permits Registry are invented (handbook `CASE_STUDY_SPEC`). Nothing here describes Arcella or any real institution.

MXIP is an integration platform built on **WSO2 API Manager 4.7.0** and **WSO2 Integrator: MI 4.6.0** (D-001). The platform's first tenant flow is partner payments: Orbit Pay → MXIP → Northgate Bank. That flow is where correctness is hardest, so it is the reference for every later integration.

## 1. Design goals

| Goal | How the design meets it |
|---|---|
| **No duplicate debits** (BO2) | Scoped idempotency keys checked in one DB transaction; one `e2e_id` per payment, fixed at acceptance; version-fenced claim before every bank call |
| **Every payment reaches a provable final state** | Timeouts become `UNKNOWN`, never `FAILED`; resolved only by inquiry, a late response or reconciliation; append-only journal |
| **Partner never waits for the bank** | `POST /payments` returns 202 once persisted (D-015); dispatch is asynchronous through the outbox and the broker |
| **Onboard partners in weeks** (BO3) | Contracts first (OpenAPI/WSDL); reusable MI sequences and endpoints; APIOps with `apictl`; the same Helm chart for every environment |
| **Audit-ready** (BO4) | Journal rows are immutable (DB trigger); traces and logs carry IDs, never payloads |
| **Scale out, fail safe** | Stateless gateway/MI/MXTL replicas; competing consumers; PostgreSQL and RabbitMQ quorum replication; breakers on partner endpoints |

## 2. Context and zones

```mermaid
flowchart LR
  OP[Orbit Pay<br/>PSP]
  subgraph Z1["Z1 DMZ"]
    WAF[WAF / LB]
    GW["APIM Universal Gateway ×2<br/>OAuth2 + mTLS, quota, schema"]
  end
  subgraph Z2["Z2 Integration"]
    TM["APIM Traffic Manager ×2"]
    MI["WSO2 MI ×2<br/>accept relay · dispatch · inquiry"]
  end
  subgraph Z3["Z3 Core (admin only)"]
    ACP["APIM Control Plane ×2<br/>Publisher · DevPortal · Key Manager"]
    TL["MXTL ledger ×3<br/>idempotency · state machine · outbox"]
    PG[("PostgreSQL 18<br/>ledger")]
    MQ[["RabbitMQ 4<br/>quorum queues"]]
    V[("Vault → ESO")]
  end
  subgraph Z4["Z4 Partner networks"]
    NGB[Northgate Bank<br/>SOAP 1.2 / mTLS]
  end
  OP -->|HTTPS + mTLS + token| WAF --> GW
  GW -->|mTLS + backend JWT| MI
  GW -. throttling events .-> TM
  MI -->|Ledger API| TL --- PG
  TL -. outbox relay: payment.* .-> MQ
  MQ -. ngb-dispatch .-> MI
  MI -->|SubmitTransfer / GetTransferStatus| NGB
  MI -.-x|"no path (D-CH28-1)"| PG
```

Every arrow is an allowed network path; everything else is denied by the zone NetworkPolicies (`deploy/k8s/network-policies`). MI has **no route to the ledger database**: it changes payment state only through the Ledger API, and the CI lint (`tests/arch`) fails any MI artifact that touches a database.

## 3. Responsibilities (D-CH30-1)

| Layer | Owns | Must not |
|---|---|---|
| APIM Gateway | AuthN (OAuth2 client credentials + mTLS), subscription tiers, burst throttling, request schema, backend JWT | Mediate, retry POSTs, hold state |
| MI | Idempotency-Key form check, client-id resolution from the backend JWT, protocol mediation (REST↔SOAP), outcome *classification*, inquiry calls | Store payment state, decide final states, retry bank calls on its own, log payloads |
| MXTL | Idempotency records, state machine, `claim_version` fence, journal, outbox, re-drive, dispatch deadline, inquiry scheduling, NOT_SENT retry, webhook render / lease / delivery records | Call partners directly, hold signing keys |
| Webhook signer | Per-partner HMAC keys; signs exactly the bytes MXTL rendered | Accept calls from anything but MXTL |
| RabbitMQ | Durable delivery of triggers, delayed retry (DLX/TTL), parking | Be the system of record (replay comes from the outbox) |

## 4. Payment flow

### 4.1 Accept (synchronous, ≤ 3 s)

```mermaid
sequenceDiagram
  autonumber
  participant OP as Orbit Pay
  participant GW as APIM Gateway
  participant MI as MI PaymentsAPI
  participant TL as MXTL
  participant DB as PostgreSQL
  OP->>GW: POST /payments/v1 (Idempotency-Key, token, mTLS)
  GW->>GW: auth, quota, schema (429/401 here: key not consumed)
  GW->>MI: + backend JWT
  MI->>MI: verify JWT → client_id · key is UUID · schema
  MI->>TL: POST /v1/accept (X-MX-Client-Id)
  TL->>DB: BEGIN · SET LOCAL lock_timeout=2s
  TL->>DB: INSERT mx_idempotency ON CONFLICT DO NOTHING
  alt key already committed
    TL-->>MI: stored 202/422 replayed byte-identically (or 422 key-reused)
  else new key
    TL->>DB: money checks → (422 stored, REJECTED row) or RECEIVED row
    TL->>DB: journal ACCEPTED + outbox payment.received · COMMIT
    TL-->>MI: 202 {mx_txn_id, status: PENDING}
  end
  MI-->>OP: ledger answer relayed unchanged
```

| Situation | Answer | Stored? | Partner action |
|---|---|---|---|
| Accepted | 202 PENDING | yes | Poll GET or wait for webhook |
| Same key, same body | stored answer, byte-identical | — | — |
| Same key, other body | 422 `idempotency-key-reused` | no | Fix the client |
| Same key still uncommitted after 2 s | 409 `in-flight` + `Retry-After` | no | Retry same key |
| Same `op_payment_ref`, new key | 409 `duplicate-reference` + existing `mx_txn_id` | no | Use the existing payment |
| Money rule broken (e.g. IQD with decimals) | 422 problem | yes | Fix the request, new key |
| Missing/invalid key, schema failure (MI) | 400 | no | Fix, new key |
| Ledger unreachable / timeout | 503 `ledger-unavailable` | no | Retry same key |

### 4.2 Dispatch and unknown outcomes

```mermaid
sequenceDiagram
  autonumber
  participant MQ as RabbitMQ ngb-dispatch
  participant MI as MI (consumer, prefetch 1)
  participant TL as MXTL
  participant NGB as NGB CoreBank
  MQ->>MI: payment.received {mx_txn_id}
  MI->>TL: POST /claim
  TL-->>MI: 200 {claim_version, e2e_id, amount} (journal ATTEMPT_STARTED committed)
  Note over MI,TL: 409 not-claimable → duplicate delivery → ack and stop
  MI->>NGB: SubmitTransfer(e2e_id)
  alt NgbRef returned
    MI->>TL: outcome COMPLETED
  else documented business fault
    MI->>TL: outcome REJECTED_BY_BANK (fault_code) → FAILED
  else connect refused / breaker open (nothing sent)
    MI->>TL: outcome NOT_SENT → RECEIVED; nack → DLX 5 s → redelivered
  else read timeout, reset, 5xx, garbage
    MI->>TL: outcome AMBIGUOUS → UNKNOWN
  end
  loop every 30 s (MI task, MXTL lease)
    MI->>TL: POST /inquiry/lease
    MI->>NGB: GetTransferStatus(e2e_id)
    MI->>TL: inquiry-result → COMPLETED / FAILED after finality window / backoff
  end
```

Safety nets inside MXTL: **re-drive** re-emits `payment.received` for RECEIVED payments older than 15 min (lost trigger); the **dispatch deadline** moves SUBMITTING older than 2 min to UNKNOWN (MI crashed after claiming), because the bank may already have the request.

### 4.3 State machine

```mermaid
stateDiagram-v2
  [*] --> RECEIVED: accept
  [*] --> REJECTED: accept (422)
  RECEIVED --> SUBMITTING: claim (claim_version+1)
  SUBMITTING --> COMPLETED: NgbRef
  SUBMITTING --> FAILED: business fault
  SUBMITTING --> RECEIVED: NOT_SENT
  SUBMITTING --> UNKNOWN: ambiguous / deadline
  UNKNOWN --> COMPLETED: inquiry POSTED
  UNKNOWN --> FAILED: NOT_FOUND after finality window
  UNKNOWN --> RECON_EXCEPTION
  UNKNOWN --> COMPLETED: settlement record matches (then SETTLED)
  RECEIVED --> FAILED: fee quote expired before dispatch (D-026)
  COMPLETED --> SETTLED: reconciliation (full match, D-CH40-2)
  COMPLETED --> RECON_EXCEPTION: break (mismatch, missing past tolerance)
  SETTLED --> RECON_EXCEPTION: later conflicting record
  FAILED --> RECON_EXCEPTION: found posted after FAILED
  COMPLETED --> REVERSAL_PENDING: REVERSAL_REQUESTED (four-eyes, mechanism known, no refund)
  SETTLED --> REVERSAL_PENDING: REVERSAL_REQUESTED
  REVERSAL_PENDING --> REVERSED: matched REV record (REVERSAL_CONFIRMED)
  REVERSAL_PENDING --> SETTLED: REVERSAL_REFUSED (back to the state before)
  REVERSAL_PENDING --> COMPLETED: REVERSAL_REFUSED (back to the state before)
  COMPLETED --> REVERSAL_PENDING
  REVERSAL_PENDING --> REVERSED
```

Encoded in `TxnState` and enforced in SQL by compare-and-set on `(state, claim_version)`. Under
`RECON_EXCEPTION` the partner keeps the status it had (`status_before_exception`); absence from a settlement
file never makes a payment FAILED.

**Permit-fee saga (M5, CH-45).** `mx_saga` (FEE_QUOTED → PAYMENT_PENDING → PAID → REGISTERED, with
LATE_REG_REQUESTED, CPR_UNKNOWN, MANUAL_REVIEW, COMPENSATING → REFUNDED, ABANDONED, CLOSED), one fenced
`mx_saga_step` row per CPR attempt, append-only `mx_saga_journal`. Payment-linked transitions run in the
payment's own transaction; MXTL publishes `saga.cpr_step` through the outbox and MI (`CprStepInbound` →
`CprStepSeq`) claims the step, validates against the CPR schema, records the attempt, calls CPR once and reports
the classified outcome. Only a listed refusal (or a four-eyes resolution) leads to COMPENSATING; a refund is a new
REFUND transaction released by two people. An unknown is never compensated (CH-13 rule 2). A payment correction
(RECON_EXCEPTION, REVERSAL_PENDING, REVERSED, FAILED after PAID) moves a live saga to MANUAL_REVIEW with its steps
held; it stays there when the payment comes back (a break resolved to COMPLETED or SETTLED, a refused reversal) until
people resolve it four-eyes on CPR's written answer (P-018).

**Settlement import (M5, CH-40).** `SettlementFileTask` lists NGB's folder over SFTP (File connector 7.x,
read-only, host key pinned), asks MXTL which marked file is next, reads marker and data and posts the raw bytes;
MXTL verifies the SHA-256 against the marker (a mismatch is a partial transfer: 422, nothing stored, MI pulls
again), parses TBL-CH40-03 strictly (quarantine on any parse or register error, HELD on a sequence gap), stages
records, and `ReconService.classify` (the handbook's `mx_recon_classify`, in Java) classifies each one and acts per
TBL-CH40-04. The second pass (COMPLETED rows missing from the file) waits while an earlier file is HELD, and while
an earlier QUARANTINED file is within the missing tolerance of the file's business date (a quarantined file has no
parsed business date, so its received date counts); past the tolerance the quarantined file no longer blocks it.

**Reversals (M6, CH-40 D-CH40-3).** A reversal undoes a posting that should not exist and needs NGB's evidence:
operations request it four-eyes (refused while the NGB profile's `reversal_mechanism` is `unknown`, or with a
linked refund), NGB's REV record confirms it (or operations confirm it four-eyes on NGB's letter or REV record),
NGB's written refusal returns the row to COMPLETED or SETTLED, as before the request. A refund and a reversal never
both: a REV for a refunded payment opens a P1 `REFUND_AND_REVERSAL` break. MI's settlement task ticks on a fixed
trigger and takes MXTL's poll slot with its environment's cadence (`ngb.sftp.poll.seconds`).

**Break workflow (M7, CH-40 §6).** Every break is owned, timed and evidenced in `mx_recon_break` with an
append-only `mx_break_event` trail. A payment leaves RECON_EXCEPTION only through `mx_resolve` (`BreakService.resolve`, in Java): a four-eyes
MANUAL_RESOLUTION applied when a proposal is approved (write-offs need two finance approvers), to the state the
payment's own evidence proves (NGB's posting, REV record or letter). TIMING breaks close themselves when a later
record matches; overdue breaks escalate. MI reports settlement-pull faults to MXTL, which exposes them as metrics.

**Corrections and approver identity (M8, CH-40 §4.3, CH-47 G-02).** NGB's labelled correction (`replaces`) is
staged after its original and outside the sequence: identical records repeat, changed ones open CORRECTION, dropped
ones open WITHDRAWN_IN_CORRECTION with SETTLEMENT_BREAK on their row; nothing is undone automatically. A quarantined
file is re-validated four-eyes from its stored bytes. Every approval (break closure, write-off, reversal action,
refund release, saga resolution, revalidation) carries a separate RS256 token from the operations IdP; MXTL verifies
it and records its single use (`mx_approval_use`) before acting, so the approver is authenticated, not asserted.

**Operator identity and lost settlement windows (M9).** The operator presents its own signed token too
(`X-MX-Operator`, `use=operator`), so both names on every four-eyes action are verified subjects. A detector opens a
P1 LOST_WINDOW break for each NGB business day without a reconciled file past its 06:00 deadline and for each
sequence gap within a business year; it escalates like any break and closes itself when the file is reconciled.
NGB's sequence restarts every business year; one regular file per (year, sequence).

**DR lost-window register (M10, CH-40 §6.3).** After a full-mode failover, Orbit Pay's list is loaded as entries
holding their mx_txn_id, partner reference and, when listed, idempotency key. Reconciliation proposes (a record with the derived e2e_id: MATCHED;
one unmatched record of equal amount and creditor: CANDIDATE; nothing by T+1 10:00: ESCALATED); people decide,
four-eyes with verified tokens: Present citing the record, or Absent after the finality window on NGB's letter. The
holds end with their entry. NGB holidays are part of the calendar used by both registers.

**DR failover (M11, CH-33).** DC2 runs a streaming replica; on disaster DC1 is fenced, DC2 promoted and MXTL starts on
it with the site hold on (no claims) when `mxtl.dr.site-hold-on-start` is true (default false: the DR site must
set it: `deploy/compose/dr-site.yml` in the lab, the Helm overlay `deploy/environments/values-dr-site.yaml`
(`mxtl.dr.siteHoldOnStart`) on Kubernetes). The runbook (four-eyes, logged) declares the recovery mode, applies DR_EPOCH
(claim versions, webhook sequence floor and outbox identity past E), gives every pre-hold RECEIVED/SUBMITTING row a
DR attempt resolved by inquiry, recreates Present lost-window entries under their mx_txn_id, and resumes dispatch.
Held references and keys get `409 dr-hold`; held rows are never claimed (P-010).

**Webhook operations and CPR windows (M13).** An undelivered webhook can be re-delivered four-eyes (operator and
approver tokens): the record returns to PENDING with its original event_id and sequence and the only trigger is a
`payment.webhook-retry` message to `webhook-dispatch`. A partner's long `Retry-After` parks the delivery ("not
before") without spending retries; a sweep re-triggers it. CPR operating windows (four-eyes calendar) close CPR from
the drain margin to the window end: no step event, claims refused, waiting saga clocks paused; at the end the paused
time is added to the step clock and held steps are released once. Only steps whose saga can claim (PAID,
LATE_REG_REQUESTED) are released: a held step whose saga went to MANUAL_REVIEW meanwhile is kept HELD
(`SAGA_NOT_RUNNABLE`, journal `STEP_KEPT_HELD`) for the four-eyes `resolve` to retire (P-018, M38).

**CPR window completion (M14).** New fee quotes get 503 `cpr-window` with Retry-After as soon as a CPR window
falls within the quote's validity plus the payment's resolution bound, so the cut-off starts before CPR closes. After a window MXTL
asks for a test-permit call (MI's probe task calls CPR QuoteFee for the CPR test permit); held steps are released and
clocks resumed only after an OK call completed after the window's end; past the end plus a grace the overrun resumes
clocks and escalates while steps stay held. Windows can be cancelled or shortened four-eyes, never extended.

**CPR WS-Security (M16).** MI signs every CPR request right before the call (WS-Security X.509 token, Timestamp and
Body signed with RSA-SHA256 / exclusive C14N) using the policy key `cprWsSecPolicy`; the key and certificate are
mounted from the secret store. In the step flow signing precedes the attempt record, so a signing failure sends
nothing; a security fault from CPR after the attempt is ambiguous (CPR_UNKNOWN), never a refund.

## 5. Deployment view

| Component | Zone / namespace | Replicas | Scaling rule | HA mechanism |
|---|---|---|---|---|
| APIM Universal Gateway | Z1 `mx-z1-dmz` | ≥2 | HPA on CPU/RPS | Stateless; official `wso2/helm-apim` charts, Pattern 3 |
| APIM Traffic Manager | Z2 | 2 | fixed | Active-active |
| APIM Control Plane | Z3 | 2 | fixed | Active-active, shared APIM DBs |
| MI | Z2 `mx-z2-int` | 2 | **fixed on purpose**: consumers × prefetch bounds concurrent NGB calls (limit L) | Competing consumers; coordination DB for the task |
| MXTL | Z3 `mx-z3-core` | 3–8 | HPA on CPU | Stateless; PDB allows one voluntary disruption (minAvailable = replica floor − 1, M37); spread across AZs |
| PostgreSQL 18 | Z3 | 1 primary + sync standby | vertical | Synchronous replication (D-CH32-2) |
| RabbitMQ 4 | Z3 | 3 | — | Quorum queues (Raft), one member per failure domain (D-023) |

Rollouts are `maxUnavailable: 0`; migrations are expand-only and run as a pre-install/pre-upgrade Job with the owner role, so old and new pods share one schema during the roll. The Job's `mxtl-owner` Secret comes from an ExternalSecret that is itself a hook with a lower weight, so it exists before the Job on a first install too (P-016).

## 6. Security

- **Edge:** OAuth2 client credentials + partner mTLS at the gateway; per-tier throttling; schema validation before any backend call.
- **Gateway → MI:** mTLS (`verify_client = require`) plus the backend JWT, verified in MI by `BackendJwtHandler` (RS256 only, issuer, expiry, top-level claim). A caller that reaches MI directly cannot forge `client_id`.
- **Data ownership:** MI cannot reach the ledger DB (NetworkPolicy + CI lint). The app role has no DDL; journal is append-only by trigger.
- **Secrets:** HashiCorp Vault → External Secrets Operator → Kubernetes Secrets → env vars. Nothing secret in images, Git or Helm values.
- **Supply chain:** pinned base images (Renovate digests), SBOM + provenance, Trivy gate, keyless cosign signatures; WSO2 production images come from the subscription registry with WSO2 Updates.
- **Telemetry:** IDs only; the collector strips payload-like attributes as a second line.

## 7. Observability

| Signal | Source | Key items |
|---|---|---|
| Traces | MXTL (Micrometer → OTLP), MI (`[opentelemetry]`), gateway | Correlation ID from the edge through MI and MXTL |
| Metrics | Actuator/Prometheus (incl. ledger gauges, P-015), MI metric handler, RabbitMQ | `mx_unknown_oldest_age_seconds` (NFR p99 < 15 min), RECEIVED age, outbox lag, parked messages, ledger 5xx |
| Logs | ECS JSON (MXTL), MI logs | Event names, `mx_txn_id`, `correlation_id`; never bodies |

Alert rules: `deploy/observability/alerts.yml`.

## 8. Repository map

```
apim/payments-api/          apictl project: OpenAPI contract, api.yaml, per-env params
integration/mi/             WSO2 MI 4.6 project (APIs, sequences, endpoints, inbound, task, schema)
integration/mi-extensions/  Java API handler (backend JWT verification) + tests
services/mxtl-ledger/       Java 21 / Spring Boot ledger: domain, SQL, outbox relay, tests
deploy/compose/             local stack (APIM, MI, MXTL, PostgreSQL, RabbitMQ, NGB mock, OTel)
deploy/helm/mxip/           Kubernetes workloads per zone, ExternalSecrets, PDB, HPA, migration Job
deploy/k8s/network-policies zone default-deny + allowed crossings
deploy/observability/       collector, Prometheus, alerts (dashboards: deploy/helm/mxip/dashboards)
mocks/ngb/                  WireMock NGB: success, business fault, post-then-timeout (Case B)
tests/                      architecture lint, k6 smoke with idempotency invariants
```
