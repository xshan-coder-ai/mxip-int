# Test and stress harness (M38, in progress)

One catalogue of every sunny-day, rainy-day, stress, chaos and DR scenario, judged by the payment-invariant oracle
(`tests/oracle/check_invariants.py`) and D-CH52-1. Built in milestones from `HARNESS_BUILD_PROMPT.md` (WS08 Prep
project): **H1 catalogue (done)**, **H2 runner and reports (done)**, H3 trace capture, H4 presets, H5 CI by change
class, H6 console.

## Running

```bash
./harness/run.sh --profile ci                    # what a PR runs (compose e2e, kind, ledger ITs)
./harness/run.sh --suite rainy-partner --tag ngb # filters combine; --suite/--tag/--scenario take comma lists
./harness/run.sh --scenario RN-NGB-B --dry-run   # ids or old aliases ("Case B"); prints the plan and config hash
./harness/run.sh --profile nightly --repeat 3    # hunt flakes: a failure in any iteration stays a failure
make harness PROFILE=ci SUITES=sunny SEED=4711
```

The runner executes **driver groups**, not single cases: a group runs its cases in order on a shared stack, and by
default every earlier group on that stack runs first, because later cases need the state earlier ones leave
(`--no-prereqs` skips them on a stack you prepared yourself). It runs the stack's setup and teardown
(`--keep-stack` keeps it) and the oracle groups (`oracle-dc1` before the DR drill, `oracle-dc2` after it).

**Verdict.** A scenario passes only if its case passed in the driver and no oracle break hit a check in its
`then.oracle`; any oracle break fails the run. A failed group is re-run once only if none of its scenarios is
`no_rerun` (a pass then is `flaky`); payment-path, Gate D and security scenarios fail on their first failure.

**Case attribution** (`report` in `groups.yaml`): `headers` (the script stops at the first failure: the last case named
in the output failed, earlier ones passed, later ones did not run; a printed range such as `R1-R4` names each case in
it), `selftest` (demo console `== <title>: PASS|FAIL` lines) and `whole` (the group passes or fails as one).

**Reports** in `reports/<run-id>/`: `manifest.json` (commit, config hash, seed, filters, plan), `junit.xml` (one test
case per scenario; the failure names the broken oracle checks or `driver`), `oracle.json`, `results.json`,
`summary.md` (verdict, suites, oracle, failures with a repro command, groups), `coverage-matrix.md`, `baseline-diff.md`
(status changes against the last green run of the same profile) and `logs/`.

## Layout

| Path | What it holds |
|---|---|
| `scenarios/<suite>/<ID>.yaml` | One scenario per file. Suites: `sunny`, `rainy-edge`, `rainy-partner`, `stress`, `chaos`. IDs start `SN-`, `RN-`, `ST-`, `CX-` |
| `groups.yaml` | Driver groups: the existing script (or demo selftest, or the ledger ITs) that runs each case, its stack and its order on that stack |
| `classes.yaml` | Change classes (D-CH57-1, TBL-CH57-06 adapted): path globs per class; H5 selects scenarios by them |
| `coverage.yaml` | Handbook items (T-IDs, C-IDs, chapter cases) registered, with `gap:` reasons for those no implemented scenario covers |
| `schema/` | JSON Schemas for scenarios and the three maps |
| `lint/lint.py` | The lint and coverage gate (CI job `contracts`; `make harness-lint`) |
| `run.sh`, `runner/runner.py` | The runner (H2) and its self-test `runner/test_runner.py` |

## Scenario file

```yaml
id: RN-NGB-B
suite: rainy-partner
title: 'Posted, reply lost: UNKNOWN, COMPLETED by inquiry, never re-sent'
aliases: [B, Case B]            # old case IDs from the scripts
tags: [ngb, case-b]
classes: [mi-flow, ledger, platform]
env: compose                    # compose | kind | dr-compose | testcontainers
implemented: true               # false: planned, needs `gap:` and no driver
driver: { group: fault, case: B }
profiles: [ci, nightly]         # ci | nightly | drill
fault_level: tcp                # app | http | tcp | platform
then:                           # expected outcome; `oracle` lists checks the oracle must hold
  journal: [OUTCOME_AMBIGUOUS, INQUIRY_RESOLVED]
  final_states: { COMPLETED: 1 }
  counters: { ngb.submissions_per_e2e: 1 }
  oracle: [O1, O2, O4, O5, O10]
no_rerun: true                  # payment-path, Gate D and security: a first failure fails the run (D-CH57-1)
refs: { handbook: [CH-38 Case B], decisions: [D-CH38-2] }
timeout_s: 300
```

Wrapped scenarios keep their existing driver: the script still does the work and asserts the journal and mock
counters; `then` states what the scenario proves so the runner (H2) and console (H6) can show and check it.

## Rules the lint enforces

- Schemas; unique IDs and aliases; file at `scenarios/<suite>/<id>.yaml`.
- An implemented scenario names a driver group that exists, on a stack whose env matches, and a case label that its
  script (or selftest command, or ledger test sources) really contains; a planned one has a `gap:` and no driver.
- Every `then.oracle` check is implemented by the oracle (read from its docstring, ranges such as O20-O22 expanded).
- Every class exists; every `refs.handbook` item is registered in `coverage.yaml`.
- **Coverage gate:** every registered item has an implemented scenario or a `gap:` reason; a gap left on an item that
  an implemented scenario now covers is an error too.
- **Lab hosts only:** any URL under `harness/` must be localhost, a compose service or a kind service.

## Adding a scenario

1. Add the case to its driver script (or write the scenario as planned with a `gap:`).
2. Add `scenarios/<suite>/<ID>.yaml`; register any new handbook ref in `coverage.yaml` (drop its `gap:` once covered).
3. `make harness-lint`.
