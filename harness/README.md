# Test and stress harness

One catalogue of every sunny-day, rainy-day, stress, chaos and DR scenario for a system under test (SUT), judged by
the SUT's own oracle. Built in milestones (H1 catalogue, H2 runner, H3 trace capture and H4 presets done; H5 CI by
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

## Presets

Stress and load parameters, declared by the target (`parameters:` in `target.yaml`: type, range or options, default,
group, unit) with its read-only platform `limits:` and the `env:` templates that pass resolved values to its drivers.

```bash
python3 harness/core/presets.py list                         # P1-P6 built-in (CH-52 TBL-CH52-02) and saved presets
python3 harness/core/presets.py show P2 --set med=300        # every value with its origin, and the driver env
python3 harness/core/presets.py save "P2 · NGB 300 ms" --base P2 --set med=300 --description "faster bank"
./harness/run.sh --preset P2                                 # alone: runs the scenarios that declare P2
./harness/run.sh --preset "P2 · NGB 300 ms" --set post=30 --dry-run
```

- **Resolution:** parameter defaults, then the built-in base, then the saved preset's overrides, then `--set`. Each
  value records its origin (`default`, `base:P2`, `preset:<name>`, `set`) in the manifest.
- **Checks before anything runs:** unknown keys (with a suggestion), wrong types, out-of-range values and options; any
  platform limit, by name or by its driver variable (for MXIP `L` and `NGB_L`), is refused.
- **Drivers:** the env templates (MXIP: `OPEN_RATE`, `OPEN_GET_RATE`, `OPEN_DURATION`, `RAMP_TARGET`, `SPIKE_RATE`,
  `PAYMENTS`, `VUS`, `FEE_SAGAS`, `FAULT_ROUNDS`, `NGB_LATENCY`, `HARNESS_SEED`) plus `HARNESS_PARAM_<KEY>` for every
  parameter. Without `--preset` or `--set` nothing is exported, so drivers keep their own defaults.
- **Built-ins are read-only:** their hashes are pinned in `presets/builtin/builtin.lock`; the lint fails on any change
  that does not update it (`presets.py lock`), and the harness workflow fails a PR that changes a built-in without
  the label `builtin-presets-approved`.
- **Saved presets** keep only the keys that differ from their base, plus base, author, time and the config hash. A run
  of a preset saved on another configuration is **VOID** (exit 3), never PASS (D-CH52-1).
- `trace_sample_param` lets a parameter (MXIP: `trace`) set the trace's payment sampling.

## CI by change class (`.github/workflows/harness.yml`)

| Trigger | Jobs |
|---|---|
| Pull request | `catalogue` (seam, self-tests, lint and coverage gate, the `always` items, the PR's change class, plans), then one `run` job per stack for the ci scenarios of the change classes (D-CH57-1, TBL-CH57-06) |
| Push to `main` | `catalogue` |
| Nightly (05:43 PKT) | `catalogue`, then the full sunny and rainy suites (every profile, one job per stack) and one job each for P1 and P2 |
| Manual: `mode=nightly` / `drill` / `lab` / `plan` | the nightly set; the chaos drill on `[self-hosted, mx-dev]` only; P5 (presets pinned in `preset_runners`) on `[self-hosted, mx-dev]` only; `catalogue` only |

```bash
python3 harness/core/classes.py --base origin/main           # classes of a diff and the scenarios they select
python3 harness/core/classes.py --files docs/a.md            # docs only: nothing beyond the catalogue job
python3 harness/core/classes.py --run-always                 # the always items with commands (MXIP: oracle self-test)
./harness/run.sh --changed-from origin/main --stack e2e-main # what one PR job runs
python3 harness/core/ci_plan.py nightly --suite sunny,rainy-edge,rainy-partner --preset P1 --preset P2 --preset P5
```

- **Class from paths only:** `classes.yaml` globs (`**` any depth, `*` one segment); a change takes every class it
  touches, and the author cannot lower it. A path no class matches is `unclassified` and runs every ci scenario.
- **Always:** the catalogue lint and the `always` items run on every PR whatever the class (MXIP: `lint` and
  `oracle-self-test`, T57-01). A class that selects no scenario (docs, harness, pipeline) stops there.
- **Jobs:** `ci_plan.py` turns the selection into a job matrix (one job per stack, with its timeout from the scenario
  timeouts and, for presets, the run length from `duration_params`). Each job uploads `harness-report-<id>` (JUnit,
  summary, oracle, trace, logs) and writes the summary as its job summary.
- **Drill guard (H-001 option (a)):** the drill profile is pinned in `target.yaml` (`profiles.drill.runner: mx-dev`,
  `exclude_profiles: [ci]`): `run.sh --profile drill` refuses to run unless `HARNESS_RUNNER=mx-dev`, which only the
  drill job sets after checking it is on a self-hosted runner from a manual dispatch. The DR drill and MXTL restart,
  also in the ci profile, stay in PR CI.

## Console

```bash
./harness/run.sh --watch                         # console only: browse and replay every run under harness/reports
./harness/run.sh --watch --profile ci            # run now and follow it live; the console keeps serving afterwards
python3 harness/core/console.py --port 8765      # the same server on its own
```

A dependency-free browser console served by `core/console.py` (Python standard library) on loopback only. The
main console (`harness/console/`) is written so anyone can follow a test; the earlier engineer console stays at
`/classic/` with its six screens (overview, live monitor, stress setup, failure injection, lifecycle, results).

| Screen | What it shows |
|---|---|
| What's happening | one sentence on where the run stands, progress (passed, did not work, running, still to go); the test running now with its plain title, why it matters, its steps (click a step for what should happen and what we saw) and the safety rules it checks; key numbers; the journey map; "what just happened" in sentences; what comes next. A run that stopped before testing shows the plain reason, why it usually happens, what to try, the red part on the map and the diagnostics log |
| Start a test | two questions (what to check, how busy the day is), a summary, practice run by default; parameters folded for engineers, limits read-only |
| Follow a payment | one payment's numbered steps with the part of the system and time of each, its path on the map, and the rules of its test |
| Report card | outcome ring, verdict sentence, things to look at with "money safe?", each kind of check, every safety rule kept or broken, coverage, files and logs |

- **Journey map:** the target's parts on a grid, each with a plain name, what it does and a longer note; status
  (working, busy, stopped, waiting, done) from recent events; payments moving on active paths; click a part for its
  panel; simple or engineer words. Moving dots stop with `prefers-reduced-motion`.
- **Plain words:** `targets/<name>/plain.yaml` gives each safety rule and scenario a plain sentence (scenarios can add
  steps as `[title, what should happen]`); `target.yaml` `console:` gives state words, sentence rules for events
  (`say`), stop hints (a regex on the failure reason or diagnostics log, the part, why and what to try), kinds of test
  and busy days. The lint checks that every word refers to a real scenario, check, suite, preset and node.
- **Tests:** `node --test harness/targets/mxip/tests/console/console.test.mjs` runs the console on saved real runs.
- **Stop and clean up:** Stop (or Ctrl-C) ends the current step, runs nothing more and still tears the stack down;
  a second signal quits at once. When a stack left up by an earlier run makes the preflight refuse, the stopped screen
  offers Clean up (after a confirmation it runs the stack's teardown from `groups.yaml`) and Start again.
- **Replay and live:** a finished run is read from `trace.jsonl`. While `run.sh` runs, the runner appends every kept
  event (same scrubbing and sampling as the trace) to `reports/<run-id>/live.jsonl` and writes the manifest with
  `state: running`; the console follows that file over Server-Sent Events and reloads the run when it finishes. The
  live file is deleted at the end, so only the linted `trace.jsonl` stays.
- **Generic:** title, suite labels, topology (nodes, edges, which event component lights which node), metrics,
  fault levels and every plain word come from the target's `console:` section in `target.yaml`; the lint checks it, and the core seam check
  covers `harness/console` too. An event with `from` and `to` lights the shortest path between them.
- **Safety:** loopback addresses only; requests with a non-loopback `Host` header are refused (DNS rebinding); every
  POST needs the per-start token from `/api/meta`; runs are started only with validated options (known profile,
  suites, scenario ids, a preset that resolves, no limit) and one at a time; the drill profile still needs its runner.
  Presets are saved through `core/presets.py`, which refuses built-in names and limits.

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
| `core/presets.py` | Preset engine: resolution, checks, env, save, built-in lock |
| `core/classes.py` | Change classes from paths, scenario selection, always items |
| `core/ci_plan.py` | CI job matrix (PR by class, nightly suites and presets) |
| `core/console.py` | Console server: API, SSE live follow, preset save, run start |
| `console/` | The browser console (`index.html`, `app.js`, `app.css`), generic |
| `core/seam_check.py` | SUT-independence check |
| `core/schema/` | JSON Schemas: scenario, trace event; target (incl. trace sources), groups, classes, coverage |
| `core/tests/` | Core self-tests on fake targets and SUTs (no SUT names) |
| `targets/mxip/` | The MXIP adapter: `target.yaml`, `scenarios/<suite>/<ID>.yaml`, `groups.yaml`, `classes.yaml`, `coverage.yaml`, `presets/`, `tests/` |
| `docs/` | Status, limits and decisions of the harness |

## Scenario file

```yaml
id: RN-NGB-B
suite: rainy-partner            # sunny | rainy-edge | rainy-partner | stress | chaos
title: 'Posted, reply lost: UNKNOWN, COMPLETED by inquiry, never re-sent'
aliases: [B, Case B]            # old case IDs from the SUT scripts
tags: [ngb, case-b]
classes: [mi-flow, ledger, platform]
env: compose                    # compose | kind | dr-compose | testcontainers | native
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
