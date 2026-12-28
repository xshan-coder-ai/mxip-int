# PROJECT_CONTEXT

| Item | Value |
|---|---|
| Project | MXIP: reference integration platform on WSO2 (fictional Meridian Exchange case study) |
| Companion | "WS08 Prep" Claude Project: Arcella Integration Architect handbook (decisions D-xxx, CASE_STUDY_SPEC) |
| Repository | https://github.com/xshan-coder-ai/mxip-int (renamed from payx-int on 2026-12-14) |
| Local path | Cloud workspace clone `/home/claude/mxip-int`; your local path not yet recorded |
| Branch | `main` (auto-commit approved by the owner, 2026-12-14) |
| Stack | APIM 4.7.0 (Pattern 3) · webhook signer (JDK, HMAC-SHA256) · WSO2 Integrator: MI 4.6.0 · Java 21 / Spring Boot 4.2.1 · PostgreSQL 18 · RabbitMQ 4 (quorum) · Kubernetes + Helm · Vault + ESO · OpenTelemetry · GitHub Actions |
| Architecture | `docs/ARCHITECTURE.md` |
| Decisions | `docs/DECISIONS.md` (P-005 amends D-CH29-1 and needs approval) |
| Build / run | `docs/DEVELOPMENT.md` |
| Known issues / roadmap | `docs/KNOWN_ISSUES.md` |
| Current milestone | M38 closed (2026-12-22, `docs/KNOWN_ISSUES.md` M38): second pass waits for a quarantined file only within the missing tolerance (P-017); DR site hold settable in the Helm chart (`mxtl.dr.siteHoldOnStart`, overlay `deploy/environments/values-dr-site.yaml`); a refused reversal leaves the fee saga in MANUAL_REVIEW (P-018) and `resolve` retires held steps so such a saga can leave review; CPR-window holds of sagas that cannot claim are kept for `resolve`, `mx_cpr_held_steps` counts only releasable holds; Tomcat CVE-2026-118028 fixed by moving MXTL to Spring Boot 4.2.1; docs aligned with the code walkthrough. All `ci` jobs green on `0012374` (run 51076373468). Before: M37 first-install migration trap fixed in the chart (P-016, Final; PR #2 merged), Dev dry run now renders and checks the chart (PR #3), replica-following PDB, every alert unit-tested (2026-12-18); M30 first Dev deploy still blocked: no runner matching `self-hosted, mx-dev` takes the job (`docs/KNOWN_ISSUES.md` roadmap) |

## Client app and bank

| Item | Value |
|---|---|
| Orbit Pay | `clients/orbit-pay` (P-021): hosted on its own, own image, settings and data; `make client`, http://localhost:8096 |
| Registration | `scripts/partners/register-orbit-pay.sh` (application, subscriptions, webhook address) |
| Northgate Bank | `banks/northgate` (P-022): hosted on its own; `make bank`, http://localhost:8097 (staff), https://localhost:8447 (MXIP only) |
| Hosting plan | Client app, middleware and bank are each hosted separately (2026-12-28) |

## Demo console

| Item | Value |
|---|---|
| Console | `tools/demo-console` (lab only), `make demo`, http://localhost:8095; 7 scenarios + "Prepare for the next audience" |
| Remote demo | ngrok to 8095 with `DEMO_ALLOWED_ORIGINS=<ngrok URL>` (M36, PR #1); checklist `tools/demo-console/REMOTE_DEMO.md` |
| Invitation | Final email and WhatsApp wording: `docs/demo/INVITATION.md` (2026-12-18; ngrok URL changes on restart) |
| Screenshots | `docs/demo/invitation/`: Step 1 Visit Site (ngrok notice), Step 2 payment flow, Step 3 transaction status (late bank); Steps 2–3 captured through ngrok on the live lab |
| Verified | Live through ngrok 2026-12-18: 7/7 scenarios "behaved exactly as designed", reset ready; CI 50286185086 on main |

## One-screen demo (branch `demo/three-apps`)

| Item | Value |
|---|---|
| What | One screen, http://localhost:8700, over separately running apps: Orbit Pay (client), MXIP on WSO2, and three banks (Northgate `NGB`, Eastbridge `EBB`, Cedar Valley `CVB`). Any token, any payload, 53 prepared cases. `demo/three-apps`, `./start.sh` |
| Replaces | The earlier `demo/three-tier` (PR #4) and `demo/client-registration`; both stay on their own branches |
| Alone | Every app has its own `start.sh` and `stop.sh`, project, data and address. Networks: `psp-to-mxip`, `mxip-core`, `mxip-to-bank` |
| Evidence | The path is built from the apps' own records (`screen/story.py`): Orbit Pay's calls, MI's log, the ledger's journal, the bank's messages |
| New in the platform | P-020: MI signs in to each bank and routes by account number (off by default). V15: a payment of "0" is refused with 422, not 500; V16 checks the older rows without stopping payments |
| Handbook | `demo/three-apps/HANDBOOK.md` |
| Checks | `tests/test_apps.py`, `run_cases.py` (all cases in a browser), `check_alone.py`, `measure_bank_wait.py`; CI `.github/workflows/demo-three-apps.yml` |
| Verified | Commit `d3b9c1f`, 2026-12-28: all 53 cases, separate start and stop, and the bank wait on real WSO2 (run 52173608511); platform `ci`, compose and Kubernetes e2e included (run 52173607872) |
| Work on the page | `python3 tests/local_demo.py`: the real apps with a stand-in for MXIP, no Docker |
