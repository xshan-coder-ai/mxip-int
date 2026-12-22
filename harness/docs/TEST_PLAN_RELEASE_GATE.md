# MXIP test plan: the 10 most important scenarios

As of 2026-12-22 · harness plan `release-gate` (`harness/targets/mxip/plans.yaml`) · run it with `./harness/run.sh --plan release-gate`, or pick **Release gate (top 10)** as the test list in the console. The working copy, where the status column is kept up to date, is the Claude Doc https://claude.ai/artifact/QPryhLpeGGFQ6ikd6uGs87.

These 10 scenarios decide whether MXIP can be trusted with real money: if any one fails, the release stops. They are taken from the harness catalogue (119 implemented scenarios) and run with the harness in the lab, on synthetic data only.

## Purpose and scope

The plan covers the MXIP payment path end to end: the partner edge (APIM), the integration layer (MI), the MXTL ledger, the outbox and RabbitMQ, the NGB bank and its settlement file, partner receipts, disaster recovery, and a normal day’s load. The CPR permit flow, the operator dashboards and the remaining 109 scenarios stay in the full catalogue run; they are not repeated here.

Each scenario was scored on four questions, in this order:

1. **Money at risk:** could a failure pay someone twice, lose a payment or misstate one?
2. **Likelihood:** does the failure happen in normal operation (slow banks, retries, restarts), not only in rare disasters?
3. **Detection:** would anyone notice without this test? A silent failure ranks higher than a loud one.
4. **Coverage:** does the scenario guard money rules that no higher-ranked scenario already guards?

The 10 that scored highest together cover the money rules O1, O2, O4, O5, O9, O10, O12, O17, O20–O22, O24 and O32, the partner certificate check at the edge, and the capacity target of 10 payments a second.

## The top 10 at a glance

Ranked by money at risk; every one must pass for a release.

| # | Scenario | Risk it guards | Money rules | Stack |
| --- | --- | --- | --- | --- |
| 1 | SN-PAY-01 · A normal payment goes through | The core money path does not work | O1 O2 O4 O5 O10 | e2e-main |
| 2 | SN-IDEM-01 · The same request sent twice makes one payment | A customer is charged twice after a double click or retry | O1 O2 O4 O5 O10 | e2e-main |
| 3 | RN-NGB-B · The bank paid but its answer got lost | A resend pays twice; a guess marks a paid payment failed | O1 O2 O4 O5 O10 | e2e-main |
| 4 | CX-MXTL-RESTART · The notebook restarts in a rush | Payments in flight are lost or sent twice | O1 O2 O4 O5 O9 O10 O32 | e2e-main |
| 5 | SN-OUTBOX-01 · Every message leaves the notebook | A recorded payment never reaches the bank or the shop | O24 | e2e-main |
| 6 | RN-REC-R2 · The bank’s file shows a different amount | A wrong amount is settled without anyone noticing | O12 | e2e-main |
| 7 | RN-EDGE-OPERATOR · One person cannot approve their own action | One insider fixes, reverses or writes off money alone | O17 | e2e-main |
| 8 | RN-EDGE-401-NOCERT · A key without the right certificate is turned away | A stolen partner token is enough to send payments | edge check | kind |
| 9 | CX-DR-S6 · Starting payments again after a disaster | Payments are sent twice across the two data centres | O1 O20 O21 O22 O24 | e2e-main |
| 10 | ST-OPEN-10 · A normal day, 10 payments a second | The system drops or delays payments at normal volume | O1 O2 O4 O5 O10 | soak |

What the rules mean: O1 nobody is paid twice · O2 every answer to the shop matches what happened · O4 a payment is marked failed only with proof · O5 the bank and the ledger agree · O9 every receipt tells the truth · O10 every change is written down · O12 settled only when the bank file matches · O17 sensitive actions need a second person · O20–O22 after a disaster: no double payment across sites, receipts never go backwards, every step approved by two people · O24 no message is lost · O32 the bank is never asked more than 8 things at once.

## Each scenario in detail

Every scenario passes only when its own checks pass **and** the referee (the payment oracle) finds none of its money rules broken. A broken rule fails the run and can never be waived.

### 1. SN-PAY-01 · A normal payment goes through

- **Setup:** warm e2e-main stack (Prep); NGB mock answers normally.
- **Steps:** the partner posts one payment through APIM → MI sends it to NGB once → NGB accepts → the ledger marks it COMPLETED → a signed receipt goes to the partner.
- **Expected:** one payment COMPLETED; partner status COMPLETED; exactly one NGB submission for its e2e\_id.
- **Pass when:** all of the above and O1, O2, O4, O5, O10 clean.

### 2. SN-IDEM-01 · The same request sent twice makes one payment

- **Setup:** as 1.
- **Steps:** post a payment; post it again with the same Idempotency-Key and body; wait for NGB.
- **Expected:** the second post returns the first payment; one COMPLETED payment; one NGB submission; one receipt.
- **Pass when:** submissions per e2e\_id = 1 and O1, O2, O4, O5, O10 clean.

### 3. RN-NGB-B · The bank paid but its answer got lost

- **Setup:** NGB mock books the payment but drops its reply.
- **Steps:** post a payment → MI’s call to NGB gets no answer → the ledger records OUTCOME\_AMBIGUOUS (UNKNOWN) → MXIP asks NGB by inquiry → INQUIRY\_RESOLVED.
- **Expected:** journal shows OUTCOME\_AMBIGUOUS then INQUIRY\_RESOLVED; final state COMPLETED; the payment is never re-sent (one submission).
- **Pass when:** all of the above and O1, O2, O4, O5, O10 clean.

### 4. CX-MXTL-RESTART · The notebook restarts in a rush

- **Setup:** a burst of payments in flight.
- **Steps:** restart the MXTL ledger mid-burst; let it come back; lost triggers are re-driven.
- **Expected:** every payment COMPLETED within 60 s of the restart; no payment sent to NGB a second time; never more than 8 calls to NGB at once.
- **Pass when:** all COMPLETED, one submission each, and O1, O2, O4, O5, O9, O10, O32 clean.

### 5. SN-OUTBOX-01 · Every message leaves the notebook

- **Setup:** as 1.
- **Steps:** create payments; the outbox relay publishes every waiting payment.received row to RabbitMQ, in both confirm modes.
- **Expected:** every row published; throughput is reported, not judged.
- **Pass when:** no row left behind and O24 clean.

### 6. RN-REC-R2 · The bank’s file shows a different amount

- **Setup:** a COMPLETED payment; the NGB settlement file lists it with a different amount.
- **Steps:** load the settlement file over SFTP; reconciliation matches it.
- **Expected:** the payment goes to RECON\_EXCEPTION with a FIELD\_MISMATCH break for people to resolve; the partner still sees COMPLETED; nothing is settled.
- **Pass when:** state and break as above and O12 clean.

### 7. RN-EDGE-OPERATOR · One person cannot approve their own action

- **Setup:** an open break that needs acknowledging and revalidating.
- **Steps:** acknowledge with a missing, foreign or expired operator token; then revalidate with the same person on both tokens.
- **Expected:** bad tokens refused (401 or 403); same person on both tokens refused (422).
- **Pass when:** every refusal as above and O17 clean.

### 8. RN-EDGE-401-NOCERT · A key without the right certificate is turned away

- **Setup:** the kind cluster (production-style Kubernetes, partner mTLS and certificate-bound tokens), locked to the kind-mxip context.
- **Steps:** post a payment with a valid token but no client certificate; then with a forged certificate header.
- **Expected:** both refused at the edge with 401; nothing reaches MI or the ledger.
- **Pass when:** both 401s.

### 9. CX-DR-S6 · Starting payments again after a disaster

- **Setup:** the DR drill S0–S5 has run: DC1 fenced, DC2 promoted, in-doubt payments resolved by inquiry under two-person approval.
- **Steps:** resume dispatch on DC2.
- **Expected:** every e2e\_id is posted to NGB exactly once across both data centres; the DC2 referee is clean.
- **Pass when:** O1, O20, O21, O22, O24 clean.

### 10. ST-OPEN-10 · A normal day, 10 payments a second

- **Setup:** the soak stack; the built-in P1 preset (open model 10 POST/s and 5 GET/s for 60 minutes).
- **Steps:** k6 drives the open model; afterwards every accepted payment is counted in the ledger.
- **Expected:** no dropped iteration; achieved rate within 2 % of target; p95/p99 within their thresholds; every accepted payment COMPLETED; 100 % of posts accepted.
- **Pass when:** all of the above and O1, O2, O4, O5, O10 clean.

## Environment, data and how to run

All 10 run in the lab on synthetic data; nothing may target a production partner host (the harness lint refuses any non-lab host).

| Stack | Scenarios | What it is |
| --- | --- | --- |
| e2e-main | 1–7, 9 | Docker Compose: APIM 4.7, MI 4.6, MXTL ledger (PostgreSQL), RabbitMQ, NGB and partner mocks, fault proxy, DC2 replica |
| kind | 8 | Kubernetes in Docker, partner mTLS and certificate-bound tokens; runs only against the kind-mxip context |
| soak | 10 | The compose stack sized for load, k6 open model |

**In the console (Lab tab):**

1. Press **Prep** and wait for **Ready** (clean-up, then the stack starts and its set-up checks pass).
2. Select a scenario and press **▶ Play**; one plays at a time, the rest are greyed out.
3. When it ends, open **Evidence** on the check; **Evidence report** collects every check played in the session.
4. For scenario 9, play the DR drill S0–S6 in order (Run all on a list that holds them), since S6 needs S0–S5 first.

**From the command line:**

```
./harness/run.sh --plan release-gate --seed 4711          # all 10 (scenario 10 at its short default length)
./harness/run.sh --scenario SN-PAY-01,SN-IDEM-01,RN-NGB-B,CX-MXTL-RESTART,SN-OUTBOX-01,RN-REC-R2,RN-EDGE-OPERATOR,CX-DR-S6 --seed 4711
./harness/run.sh --scenario RN-EDGE-401-NOCERT --seed 4711
./harness/run.sh --preset P1 --seed 4711
```

The runner adds each scenario’s prerequisites (earlier groups, stack set-up and teardown). Record the seed and commit of every run; a run whose config hash differs from the recorded one is void.

## Entry and exit criteria, known gaps and risks

**Entry:** the lab shows **Ready** after Prep; harness lint, seam check and self-tests pass on the commit under test; the images recorded in the run manifest are the ones intended (floating tags flagged).

**Exit (release can go):** all 10 scenarios **Passed** in one session on the same commit, the referee clean for every one, and the evidence report attached to the release.

**Known gaps and risks:**

- **Scenario 10 fails today for a test-script reason.** MXIP’s soak script mints one partner token for the whole 60-minute run, and tokens live one hour, so the last second of requests is refused (11 of 36,001 in the 2026-12-22 nightly; latency p99 25 ms, nothing lost). Fix: refresh the token in `tests/k6/payments-open.js`. Until then, mark it **Blocked**, not Passed.
- **Played alone vs. in order.** A scenario played on its own on a warm stack skips the groups a full run goes through first. A pass alone is confirmed by a full run before release.
- **DR (scenario 9) needs S0–S5 first**, so it cannot be played as a single check.
- **Kind (scenario 8)** needs the kind-mxip cluster on the machine; the harness refuses any other cluster.
- **Lab only.** These results prove behaviour against the NGB and partner mocks, not the real bank’s timings; the bank’s real-world timeouts and file formats are confirmed separately in partner testing.
