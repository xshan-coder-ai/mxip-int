# Harness status and limits

## H1 Scenario catalogue (2026-12-19)

- 119 scenarios for the MXIP target (sunny 16, rainy-edge 19, rainy-partner 59, stress 11, chaos 14). 102 wrap MXIP's
  existing drivers (every case of the `scripts/e2e` case scripts, the demo console selftests, the kind negatives
  NEG-1 to NEG-4, the soak, order-stress and finality jobs, the DR drill S0-S6 and three ledger integration tests),
  each keeping its old ID as an alias; 17 are planned, each with its gap reason.
- Maps: `groups.yaml` (driver group, stack, order, attribution), `classes.yaml` (D-CH57-1, TBL-CH57-06 adapted),
  `coverage.yaml` (49 handbook items: 30 implemented, 19 open gaps, mostly CH-52 LAB-5 items needing LE-P, two MI
  nodes or a three-member broker).
- Lint and coverage gate: schemas, unique IDs and aliases, driver group and case label present in the driver, oracle
  checks read from the target's oracle, classes, refs registered, gaps, lab-only hosts.

## H2 Runner and reports (2026-12-19)

- `run.sh`: selection by profile, suite, tag, id or alias and env; plan per stack (setup, driver groups in order with
  earlier groups as prerequisites, oracle groups, teardown); attribution (headers, selftest, whole; printed ranges
  expanded); verdict from driver results plus oracle breaks mapped to each scenario's checks; the D-CH57-1 re-run
  rule; `--repeat`, `--dry-run`, `--no-prereqs`, `--keep-stack`; reports (manifest, JUnit, oracle, results, summary,
  coverage matrix, baseline diff, logs).

## Separation (2026-12-19)

- Generic `core/` and the `targets/mxip/` adapter; reports under `harness/reports/`; the harness's CI in
  `.github/workflows/harness.yml` (declared as owned). MXIP's files are byte-identical to `main`: no workflow step,
  Make target, ignore rule or doc refers to the harness.
- `core/seam_check.py`: fails when an MXIP file names the harness (docs are notes only); the lint fails when the core
  names MXIP. Verified here: a copy of `harness/` outside the repository lints and plans against the repo with
  `HARNESS_SUT_ROOT`; a copy of the repository without `harness/` and `harness.yml` has no reference to it, its three
  workflows parse and its Make targets resolve.
- Tests: 42 core self-tests (lint 19 incl. SUT root override and core seam, runner 18 incl. SUT untouched, seam 5) and 3
  MXIP target tests (CI plan in e2e order, MXIP independent of the harness, catalogue clean).

## Limits

- The runner executes whole driver groups; a single case cannot run alone, and a later case needs its prerequisites.
- `then` is declarative: driver scripts assert outcomes; the runner judges their exit and output plus the oracle.
  Reading `then` against the journal and mock counters directly comes with trace capture (H3).
- `--seed` is recorded and exported as `HARNESS_SEED`, but MXIP's drivers still generate random keys and references,
  so a seed does not yet reproduce the same data set.
- No Docker in the build workspace: the runner has not executed MXIP's real stack yet. MXIP's own `ci.yml` keeps
  running its e2e scripts directly; the harness workflow runs the lint, self-tests and the planned CI run. H5 adds
  harness-driven execution in the harness workflow (never in MXIP's).
