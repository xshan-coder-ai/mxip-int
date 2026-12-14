# PROJECT_CONTEXT

| Item | Value |
|---|---|
| Project | MXIP: reference integration platform on WSO2 (fictional Meridian Exchange case study) |
| Companion | "WS08 Prep" Claude Project: Arcella Integration Architect handbook (decisions D-xxx, CASE_STUDY_SPEC) |
| Repository | https://github.com/xshan-coder-ai/mxip-int (renamed from payx-int on 2026-12-14) |
| Local path | Cloud workspace clone `/home/claude/mxip-int`; your local path not yet recorded |
| Branch | `main` (auto-commit approved by the owner, 2026-12-14) |
| Stack | APIM 4.7.0 (Pattern 3) · webhook signer (JDK, HMAC-SHA256) · WSO2 Integrator: MI 4.6.0 · Java 21 / Spring Boot 4.0 · PostgreSQL 18 · RabbitMQ 4 (quorum) · Kubernetes + Helm · Vault + ESO · OpenTelemetry · GitHub Actions |
| Architecture | `docs/ARCHITECTURE.md` |
| Decisions | `docs/DECISIONS.md` (P-005 amends D-CH29-1 and needs approval) |
| Build / run | `docs/DEVELOPMENT.md` |
| Known issues / roadmap | `docs/KNOWN_ISSUES.md` |
| Current milestone | M4 APIM on Kubernetes: built, k8s-e2e partly verified; CI blocked on Actions billing (M1–M3 done; M2 soak pending) |
