# Test and stress harness

One catalogue of every sunny-day, rainy-day, stress, chaos and DR scenario for a system under test (SUT), judged by
the SUT's own oracle. Built in milestones (H1 catalogue, H2 runner and H3 trace capture done; H4 presets, H5 CI by
change class and H6 console next): see `docs/STATUS.md` and `docs/DECISIONS.md`.

## Separation from the system under test

The harness is a guest in this repository. It depends on the SUT; the SUT never depends on it.

- **`core/`** is generic: lint, runner, seam check, schemas. It contains no SUT names; the lint enforces that.
- **`targets/<name>/`** is the only place that knows a SUT: `target.yaml` (where the SUT is, its oracle's checks,
  config files, lab hosts, files the harness owns in the SUT repository) plus the catalogue (`scenarios/`,
  `groups.yaml`, `classes.yaml`, `coverage.yaml`) and the target's own tests. Driver commands are the SUT's existing
  scripts, run with the SUT root as working directory; the harness never writes into the SUT (reports go to
  `harness/reports/`).
- **The SUT never references `harness/`**: no workflow step, Make target, script, ignore rule or config. The harness's
  CI lives in `.github/workflows/harness.yml`, declared in `owned_files`. `core/seam_check.py` fails the build if any
  SUT file outside `harness/` and the owned files names the harness.

**Remove the harness:** delete `harness/` and `.github/workflows/harness.yml`. Nothing else changes.

**Move it to its own repository:** copy `harness/` (and the workflow, adjusted to check out the SUT) and point it at a
SUT checkout:

```bash
HARNESS_SUT_ROOT=/path/to/mxip-int ./run.sh --target mxip --profile ci
```

The `harness` workflow proves both on every PR: the seam check, and the lint plus a planned run from a copy of
`harness/` outside the repository.

## Running

```bash
./harness/run.sh --profile ci                    # one target here, so --target is optional
./harness/run.sh --suite rainy-partner --tag ngb # filters combine; --suite/--tag/--scenario take comma lists
./harness/run.sh --scenario RN-NGB-B --dry-run   # ids or old aliases ("Case B"); prints the plan and config hash
./harness/run.sh --profile nightly --repeat 3    # hunt flakes: a failure in any iteration stays a failure
python3 harness/core/lint.py                     # catalogue lint + coverage gate
python3 harness/core/seam_check.py               # the SUT does not depend on the harness
```

The runner executes **driver groups**, not single cases: a group runs its cases in order on a shared stack, and by
default every earlier group on that stack runs first, because later cases need the state earlier ones leave
(`--no-prereqs` skips them on a stack you prepared yourself). It runs each stack's setup and teardown (`--keep-stack`
keeps it) and the oracle groups.

**Verdict.** A scenario passes only if its case passed in the driver and no oracle break hit a check in its
`then.oracle`; any oracle break fails the run. A failed group is re-run once only if none of its scenarios is
`no_rerun` (a pass then is `flaky`); payment-path, Gate D and security scenarios fail on their first failure (D-CH57-1).

**Case attribution** (`report` in `groups.yaml`): `headers` (the script stops at the first failure: the last case named
in the output failed, earlier ones passed, later ones did not run; a printed range such as `R1-R4` names each case in
it), `selftest` (`== <title>: PASS|FAIL` lines) and `whole` (the group passes or fails as one).

**Reports** in `harness/reports/<run-id>/`: `manifest.json` (target, SUT, commit, config hash, seed, filters, plan,
trace stats), `trace.jsonl`, `junit.xml`, `oracle.json`, `results.json`, `summary.md` (verdict, suites, oracle, failures with a repro command,
groups), `coverage-matrix.md`, `baseline-diff.md` and `logs/`.

## Trace (`trace.jsonl`)

One JSON event per line (`core/schema/trace-event.schema.json`): `ts`, `run`, `iteration`, `stack`, `source`,
`component`, `kind` (state, call, fault, oracle, step, sample, meta), `event`, and where known `scenario`, `group`,
`case`, `txn`, `e2e`, `state`, `from`, `to`, `level`, `detail`.

- **Sources** come from the target (`trace:` in `target.yaml`): a command that prints JSON (run in the SUT root) or a
  lab-only URL. `when: checkpoint` sources are read before every oracle run and at the end of each stack (so data
  from a site that a later step stops is captured first) and de-duplicated by `key`; `when: poll` sources are read
  while groups run, either as samples or, with `diff: true`, as change events (a fault added or removed).
- **Runner events:** stack and group start and finish, `case_started` (from the driver's output, timed per line),
  `case_failed`/`case_flaky`, and each oracle break and verdict.
- **Attribution:** an event inside a case's time window gets that case's scenario; inside a group, its group.
- **Safety:** only the fields a map names are kept (bodies never copied, only values a regex pulls out of them);
  secret-like keys and values (tokens, JWTs, PEM blocks, long base64, signatures, passwords, `Bearer` values) are
  redacted; strings are cut to 200 characters. `core/tracer.py lint` checks the schema and scans for secrets after
  every run; a failing trace fails the run.
- **Sampling and size:** `--trace-sample N` (or `trace.sample`) keeps payment events for 1 in N transactions (stable
  hash); faults, oracle results, steps and meta events are always kept. Over `max_events` or `max_bytes` the trace is
  thinned (samples first, then payment events) and ends with a `trace_truncated` event. `--no-trace` keeps runner
  events only. The summary reports events, bytes, sampling, thinning and per-source counts and errors.

## Layout

| Path | What it holds |
|---|---|
| `run.sh` | Entry point (`core/runner.py`) |
| `core/lint.py` | Target loading, catalogue lint, coverage gate, core seam |
| `core/runner.py` | Runner, verdict, reports |
| `core/tracer.py` | Trace collector, redaction, sampling, size bound, trace lint |
| `core/seam_check.py` | SUT-independence check |
| `core/schema/` | JSON Schemas: scenario, trace event; target (incl. trace sources), groups, classes, coverage |
| `core/tests/` | Core self-tests on fake targets and SUTs (no SUT names) |
| `targets/mxip/` | The MXIP adapter: `target.yaml`, `scenarios/<suite>/<ID>.yaml`, `groups.yaml`, `classes.yaml`, `coverage.yaml`, `tests/` |
| `docs/` | Status, limits and decisions of the harness |

## Scenario file

```yaml
id: RN-NGB-B
suite: rainy-partner            # sunny | rainy-edge | rainy-partner | stress | chaos
title: 'Posted, reply lost: UNKNOWN, COMPLETED by inquiry, never re-sent'
aliases: [B, Case B]            # old case IDs from the SUT scripts
tags: [ngb, case-b]
classes: [mi-flow, ledger, platform]
env: compose                    # compose | kind | dr-compose | testcontainers
implemented: true               # false: planned, needs `gap:` and no driver
driver: { group: fault, case: B }
profiles: [ci, nightly]         # ci | nightly | drill
fault_level: tcp                # app | http | tcp | platform
then:
  journal: [OUTCOME_AMBIGUOUS, INQUIRY_RESOLVED]
  final_states: { COMPLETED: 1 }
  counters: { ngb.submissions_per_e2e: 1 }
  oracle: [O1, O2, O4, O5, O10]
no_rerun: true
refs: { handbook: [CH-38 Case B], decisions: [D-CH38-2] }
timeout_s: 300
```

## Adding a scenario or a target

- Scenario: add the case to its driver script in the SUT (or write it as planned with a `gap:`); add
  `targets/<name>/scenarios/<suite>/<ID>.yaml`; register any new handbook ref in `coverage.yaml`; run the lint.
- Target: create `targets/<name>/target.yaml` (`name`, `sut_root`, `checks`, `config_files`, `lab_hosts`,
  `owned_files`, `sut_terms`), its `groups.yaml`, `classes.yaml`, `coverage.yaml` and scenarios. The core needs no change.
