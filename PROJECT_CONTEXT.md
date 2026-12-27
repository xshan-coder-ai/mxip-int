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

## Demo console

| Item | Value |
|---|---|
| Console | `tools/demo-console` (lab only), `make demo`, http://localhost:8095; 7 scenarios + "Prepare for the next audience" |
| Remote demo | ngrok to 8095 with `DEMO_ALLOWED_ORIGINS=<ngrok URL>` (M36, PR #1); checklist `tools/demo-console/REMOTE_DEMO.md` |
| Invitation | Final email and WhatsApp wording: `docs/demo/INVITATION.md` (2026-12-18; ngrok URL changes on restart) |
| Screenshots | `docs/demo/invitation/`: Step 1 Visit Site (ngrok notice), Step 2 payment flow, Step 3 transaction status (late bank); Steps 2–3 captured through ngrok on the live lab |
| Verified | Live through ngrok 2026-12-18: 7/7 scenarios "behaved exactly as designed", reset ready; CI 50286185086 on main |

## Three-tier demo (branch `demo/three-tier`)

| Item | Value |
|---|---|
| What | One payment through three separate tiers, step by step: client app, WSO2 and services, bank. `demo/three-tier`, `./start.sh`, http://localhost:8700 |
| Middle tier | The platform's own MI artifacts, ledger, signer and API contract; only the compose wiring, the gateway setup (REST, no apictl) and a read-only step viewer are new |
| Separation | Networks `mxdemo-front` (app, gate, MI for webhooks), `mxdemo-core` (middle tier), `mxdemo-bank` (MI, bank); the presenter's screen joins all three |
| Client registration | Branch `demo/client-registration`: registration desk (`gateway-setup/registry.py`, APIM DevPortal/Publisher APIs), per-client permissions through two owner roles, `console.py` as the client, 30 situations in `CLIENT_SCENARIOS` |
| Handbook | `demo/three-tier/HANDBOOK.md` |
| Checks | `tests/test_tiers.py` (no Docker), `tests/check_demo.py` (running demo); CI `.github/workflows/demo-three-tier.yml` |
| Verified | Real APIM 4.7.0 and MI 4.6.0 in CI, run 52130681359 (2026-12-27): six situations, tier separation, restart of the middle tier |
| Finding | MI waited 10 to 25 s for NGB instead of 10 s: Synapse checks timeouts only every 15 s by default. Fixed and measured at 10.1 to 10.9 s (P-019) |
