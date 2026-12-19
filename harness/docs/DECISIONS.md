# Harness decisions

### H-001 One catalogue over the SUT's existing drivers; where chaos and DR run — Final (owner auto-approved, 2026-12-19)
- **Problem:** about 100 MXIP cases live in bash scripts, demo selftests, kind negatives, nightly jobs and ledger ITs,
  each with its own IDs; nothing lists them together, ties them to the handbook, or says what a change must run.
- **Choice:** a declarative catalogue that wraps the existing drivers instead of rewriting them; the SUT's oracle stays
  the only verdict; coverage gaps are listed, never omitted.
- **Chaos and DR placement, option (a):** the DR drill and the MXTL restart keep running where MXIP runs them today (PR
  CI on GitHub-hosted runners) until the self-hosted `mx-dev` runner takes jobs (MXIP M30); new chaos scenarios (MI
  kill, broker loss, NGB down 30 min) run on `mx-dev` only. Rejected (b): move all chaos and DR to `mx-dev` now, which
  would leave no DR coverage until the runner works.
- **Revisit trigger:** the `mx-dev` runner takes jobs (MXIP runner-probe green).

### H-002 The harness is separable from the system under test — Final (owner request, 2026-12-19)
- **Problem:** the owner wants to be able to take the harness out of the MXIP repository without breaking anything.
- **Choice:** one-way dependency. A generic `core/` with no SUT names; everything SUT-specific in `targets/<name>/`;
  driver commands are SUT paths resolved against `sut_root` or `HARNESS_SUT_ROOT`; reports under `harness/reports/`;
  the harness's CI in its own workflow declared in `owned_files`; MXIP files carry no harness reference.
- **Enforcement:** `core/seam_check.py` (SUT never names the harness), the lint's core seam check (core never names the
  SUT), and the harness workflow running the harness from a copy outside the repository.
- **Consequence:** harness CI steps never go into MXIP's `ci.yml`; CI by change class (H5) and harness-driven runs live
  in `harness.yml`.
