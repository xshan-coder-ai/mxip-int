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

## H3 Trace capture (2026-12-19)

- `core/tracer.py` (generic) and the MXIP sources in `targets/mxip/target.yaml`: ledger journal (DC1, and DC2 after the
  drill), NGB calls and in-flight samples, CPR calls, webhook attempts, fault-proxy changes (polled, diffed), broker
  queue depth (polled); runner events (stacks, groups, case starts from timed driver output, case failures, oracle
  breaks and verdicts). Events carry scenario, group and case by time window.
- Safety: whitelisted fields, redaction, 200-character cut, trace lint after every run (a failing trace fails the run);
  1-in-N payment sampling by stable hash; event and byte bounds with priority thinning and a `trace_truncated` event.
- Tests: 10 tracer self-tests (mapping, redaction, stable sampling, size bound, checkpoint de-duplication, source errors,
  polling diffs against a live HTTP endpoint, trace lint, runner end to end with attribution and `--no-trace`) and 5
  MXIP adapter tests that start MXIP's real NGB, CPR and Orbit Pay mocks (no Docker), send them real requests and read
  them through the adapter (bank call with e2e and transaction id and no body copied, inquiry, in-flight sample, CPR
  call, signed webhook), plus journal and proxy record shapes.

## H4 Presets (2026-12-19)

- `core/presets.py` (generic): parameters, read-only limits and env templates from the target; resolution defaults ->
  built-in base -> saved preset -> `--set` with per-value origins; type, range and option checks; limits refused by
  name and by driver variable; save (only differing keys, base, author, time, config hash); `list`, `show`, `save`,
  `lock`.
- MXIP: 35 parameters in six groups, 7 limits (L, C, R, backlog cap, timeout ladder), env templates onto the variables
  `soak.sh` reads; built-ins P1-P6 from CH-52 TBL-CH52-02 pinned in `builtin.lock`.
- Runner: `--preset`, `--set` (alone, `--preset` selects the scenarios that declare it); env exported only when a
  preset or `--set` is given; seed and trace sampling from the preset; VOID verdict (exit 3) when a saved preset's
  config hash differs from the run's.
- Guards: lint (built-ins against the lock, every preset resolves, no env template sets a limit); harness workflow
  fails a PR changing a built-in without the label `builtin-presets-approved`.
- Tests: 12 preset self-tests (order and origins, types, ranges, options, limits by name and env, env templates, save,
  lock, runner env and selection, driver defaults kept without a preset, VOID, errors before running, trace sampling)
  and 4 MXIP tests (P1-P6 present and clean, CH-52 values, env only onto variables soak.sh reads and never NGB_L,
  stress scenarios name existing presets).

## Limits

- The runner executes whole driver groups; a single case cannot run alone, and a later case needs its prerequisites.
- `then` is declarative: driver scripts assert outcomes; the runner judges their exit and output plus the oracle. The
  trace now holds the journal and mock evidence, so checking `then` against it is possible; it is not done yet.
- Trace sources are read at checkpoints and by polling, not streamed: a journal row appears at the next oracle run or
  at stack end; live streaming to the console (SSE) comes with H6. The journal, queue and DC2 sources need Docker and
  were exercised here only through their record shapes; the HTTP sources ran against the real mocks.
- `--seed` is recorded and exported as `HARNESS_SEED`, but MXIP's drivers still generate random keys and references,
  so a seed does not yet reproduce the same data set.
- Preset parameters reach MXIP only where its drivers read a variable (load rates, durations, counts, NGB latency).
  Ramp, step, warm-up, fault timing, mock fault shares, pass thresholds and environment choices are resolved,
  recorded and exported as `HARNESS_PARAM_*`, but no MXIP driver reads them yet; P3 and P6 injections are recorded,
  not injected by `soak.sh`. Wiring them means changing MXIP's drivers, which this work leaves untouched.
- No Docker in the build workspace: the runner has not executed MXIP's real stack yet. MXIP's own `ci.yml` keeps
  running its e2e scripts directly; the harness workflow runs the lint, self-tests and the planned CI run. H5 adds
  harness-driven execution in the harness workflow (never in MXIP's).

## H5 CI by change class (2026-12-19)

- `core/classes.py` (generic): class of a change from its paths (`classes.yaml` globs), every matching class, unknown
  paths `unclassified` (every ci scenario); scenario and stack selection; `always` items with commands; lint that every
  `always` item has a command or is the lint. All 288 tracked MXIP files fall in a class (`.gitignore` and
  `tests/arch/` were added).
- Runner: `--changed-from REF` / `--files` (profile ci by default), `--stack`, an empty selection (docs-only change,
  nothing on a stack, only planned scenarios) is a PASS with reports saying why; profile runner guard and
  `exclude_profiles` from `target.yaml`.
- `core/ci_plan.py`: job matrix for PR (classes of the diff) and nightly (suites plus presets), timeouts per stack.
- `.github/workflows/harness.yml` only: `catalogue`, `plan`, `run` (matrix per stack: MXIP build steps as in
  `ci.yml`, harness run, job summary, `harness-report-<id>` artifact, compose logs on failure), `drill` on
  `[self-hosted, mx-dev]` with a runner guard. actionlint clean apart from the custom `mx-dev` label.
- Tests: 11 class and planner self-tests (globs, classify, decide incl. unclassified, docs-only empty pass, class
  selection run, stack filter, drill guard and exclusion, always items, nightly and PR plans on a real git diff).
- **Limits:**
  - Not run in GitHub yet: needs the PR or the push. The run jobs repeat MXIP's own `ci.yml` builds; a PR touching the
    payment path runs the e2e stack twice (MXIP's job and the harness's) until MXIP's e2e job is retired.
  - Classes `harness` and `pipeline` select no scenario: TBL-CH57-06 asks only for the drift suite (T57-02, not built)
    and the oracle self-test for mocks and harness, and has no pipeline row. A mock change therefore runs no e2e
    scenario in the harness job (MXIP's own `ci.yml` still runs them all).
  - Drill: every drill-only scenario is planned, so the drill job passes with nothing run until one is built; mx-dev's
    tools (Docker, Java) are not set up by the job.

## H6 Console (2026-12-19)

- `core/console.py` (stdlib server, loopback only) and `console/` (one page, no dependencies, no build): the six
  screens of the "MXIP test harness console" canvas (Overview, Live monitor, Stress setup, Failure injection,
  Lifecycle, Results). `run.sh --watch` serves it, alone or while running a selection.
- Live: `live.jsonl` written by the tracer as events arrive (scrubbed and sampled like the trace, bounded, removed at
  the end); early manifest with `state: running`; `run_started`, `run_finished` and `case_passed` runner events.
  Replay: any `reports/<run-id>/trace.jsonl`.
- MXIP: `console:` section in `target.yaml` (title, suite labels, 11-node topology, components, three metrics with
  `L` as the in-flight limit, four fault levels); linted.
- Tests: 8 console self-tests (static and meta, loopback and token guards, preset resolve and save refusals, run
  documents with JUnit and trace, SSE replay of a finished run, SSE live follow of a growing live file, starting a run
  and its validation) and a live-file test. Checked here in headless Chrome on reports made by the real runner with a
  fake executor plus synthetic payment events: all six screens draw with no script errors, transaction and fault
  drill-downs work, and a running run streams live and switches to its final report when it ends.
- **Limits:**
  - No live stack here: real MXIP events (journal, mocks, fault proxy, broker) have not been seen in the console;
    journal rows arrive at oracle checkpoints, so the Lifecycle of a live run fills in at each checkpoint.
  - The canvas's resource panel (CPU, memory, pools) and gateway latency percentiles are not shown: no trace source
    captures them yet. Live pass counts appear as each driver group finishes (the drivers report cases at the end of
    a group).
  - Failure injection runs the scenarios that own a fault; it has no free-form "inject now" control by design.

## First CI run and a local run against real components (2026-12-19)

- **CI:** `main` fast-forwarded to the harness branch (5f1ee4b). The harness workflow's `catalogue` job passed on
  GitHub (seam, core and target tests, console script, lint and coverage gate, oracle self-test, portable copy, plans).
  `plan`, `run` and `drill` are skipped on a push by design: the run jobs first execute on a pull request or the
  nightly schedule (00:43 UTC), so they are still unverified on GitHub. No PR existed, so there was no PR run to read.
- **Local run with Docker: not possible here.** The Docker daemon started, but every image of the compose stack failed
  to pull: Docker Hub answered 429 (anonymous pull limit on this network) and ghcr.io (the fault proxy image) is not
  reachable from this workspace. `./harness/run.sh --watch --profile ci --stack e2e-main` therefore has not run against
  the real stack; journal (Postgres), queue (RabbitMQ) and fault proxy events remain unconfirmed in the console.
- **What did run against real components:** the runner on the MXIP target, tracing on, with MXIP's real NGB, CPR and
  Orbit Pay mocks on their compose ports (8089, 8091, 8090) and the driver groups replaced by a stand-in that sends
  real requests to them (85 scenarios, 255 payments). Trace lint PASS; 306 NGB calls (SubmitTransfer and Inquiry),
  36 CPR calls, 255 signed webhooks and the NGB in-flight samples were captured with no bodies; journal, queues and
  faults reported their read errors. The console followed the run live and switched to the final report at the end.
- **Fixed from that run:**
  - Mock calls reached the console only at oracle checkpoints, so the live topology stayed dark during a group.
    Checkpoint sources can now set `live: true` and are also polled (every 5 s, de-duplicated by key); MXIP's
    `ngb-calls`, `cpr-calls` and `webhooks` do. The journal stays checkpoint-only (a full journal read per poll).
  - A source that could not be read looked like "nothing happened" (for example "No fault events captured" when the
    fault proxy was down). The Overview now has a Trace sources table (read mode, events, error), and the faults panel
    says when the fault source could not be read. A source error still never fails the run (H-003).
- **Readable from outside:** each `run` and `drill` job now writes GitHub annotations (`core/ci_annotate.py`): the
  verdict, events per trace source with the trace lint, and a warning naming every source that produced no events
  with its read error. The public check-runs API serves annotations without a token, unlike artifacts and logs.

## First nightly on GitHub (scheduled run 50586821886, 2026-12-20, commit 301c37a)

GitHub started the 00:43 UTC schedule at 05:36 UTC (about 5 h late; MXIP's own nightly soak was 2.5 h late the same
night). Job logs turned out to be readable without a token.

| Job | Result | Trace sources |
|---|---|---|
| catalogue, plan | pass | — |
| nightly-e2e-main (77 scenarios) | **PASS** | journal 6,031 · NGB calls 1,193 · webhooks 1,197 · CPR calls 31 · **fault proxy 8** · in-flight 604; **queues 0** |
| nightly-kind (5) | PASS | webhooks 52; compose sources read on a kind cluster (noise) |
| nightly-ledger-it (3) | PASS | none (Testcontainers; compose sources read for nothing) |
| nightly-finality (2) | **FAIL** | journal 218 · NGB calls 57 · webhooks 53 |
| p5-soak (P5: 50/s, spike 70) | **FAIL**, oracle 2,535 O9 breaks | journal 97,557 · NGB calls 23,807 · webhooks 21,116 |
| p1-soak (P1: 10/s for 60 min) | **FAIL**: open-model k6 thresholds after 62 min; oracle clean | journal 148,208 · NGB calls 37,052 · webhooks 37,052 · in-flight 1,856; queues 0 (vhost bug) |
| p2-soak (P2: 25/s, step to 120 %) | **FAIL**: spike phase error rate (open and ramp phases passed); oracle clean | journal 119,792 · NGB calls 29,948 · webhooks 29,948; queues 0 (vhost bug) |

Trace lint passed on every job. Journal, mock and fault proxy events are confirmed on the real stack.

**Harness defects found and fixed:**
- **Finality ran with the production window.** RN-NGB-N1 failed ("not FAILED within 270 s") because the harness
  started the finality stack without the variables MXIP's own finality job sets (`MXTL_INQUIRY_FINALITYWINDOW=90s`,
  first delay and back-off 20 s, `FINALITY_S=90`), so MXTL used its 10 min default. MXIP's own finality job passed the
  same night. Stacks now take `vars` (applied to that stack's setup, groups and teardown only; a preset's driver
  variables win on overlap), the finality stack carries those four, and a target test fails if they drift from
  `nightly-soak.yml`'s finality job.
- **Queue depth always empty.** `rabbitmqctl list_queues` listed vhost `/`; MXIP's seven queues live in vhost `mx`.
  The source now passes `-p mx`.
- **Compose sources read on every stack.** kind and Testcontainers jobs reported connection-refused warnings for
  compose services they never start. Sources take `envs`; MXIP's sources are limited to `compose` and `dr-compose`
  stacks, and a source a stack does not use no longer appears in its stats or annotations.

**Not a harness defect, needs a decision:** p5-soak drives P5 as CH-52 defines it (`RAMP_TARGET=50`, spike 70/s for
2 min). On a GitHub-hosted runner the platform fell behind: 5,988 ramp payments still RECEIVED and webhook deliveries
pending after the drain (O9). CH-52 and CH-57 place P1–P6 on LAB-5, not a shared runner; the run is honest and no
check, limit or drain time was changed.

**From p1-soak and p2-soak (08:05 UTC):**
- **Harness defect, fixed: P1 to P4 exported `SPIKE_RATE=0`.** `soak.sh` always runs its spike phase after the ramp and
  has no "no spike" value, so 0 meant a 0/s spike and k6 failed on errors; that is P2's failure. Env templates take
  `{value, omit_if}`; `SPIKE_RATE` is left unset when the preset has no spike, so `soak.sh` uses its own 2 × target.
  The harness cannot switch the spike phase off: that needs an MXIP change.
- **Driver output was not readable from outside.** The reason inside k6 lives in the run's logs, which only the
  artifact holds. The manifest now records each group run with its log file, and the annotation step prints the last
  80 lines of every failed group's log into the job log (collapsible), which the public API serves.
- **P1 open-model failure: cause not visible yet.** 10 POST/s + 10 GET/s for 60 min failed k6's thresholds (dropped
  iterations, latency or errors); MXIP's own soak runs the same model for 3 min. The preset's NGB latency only applies
  from the ramp phase on, so it did not cause it. The next nightly prints the k6 tail; no threshold was changed.
- Both runs: trace lint PASS, oracle clean, trace capped by its size bound (about 167,000 events, payments kept).
- **P5 moved to mx-dev (H-007, the user's choice):** refused on other runners, out of the nightly matrix, run by
  the `lab` job (dispatch `mode=lab`). Not run yet: it needs the mx-dev runner online.

## Local run 2026-12-20T195348 (user's machine, WSL, commit 8e1e5dd): FAIL in 62 s

- **What failed:** the `baseline` group (MXIP's `scripts/e2e/run.sh`) exited 22 at "5. DevPortal app, subscription,
  token", 32 s in; the other 81 scenarios did not run. Exit 22 is `curl -f` on an HTTP error.
- **Why:** a compose stack from an earlier run was still up (run.sh finished steps 1 to 4, normally several minutes of
  waiting for MI and APIM, in seconds; the mocks held records from 90 min before). On that stack the DevPortal
  application `orbit-pay-e2e` already exists, so creating it returns no id and the subscription call with
  `applicationId: null` fails. MXIP's run.sh expects an empty Docker host; GitHub runners always start empty.
- **Harness fixes:**
  - Stacks take a `preflight` command, run before setup; a non-zero exit fails the stack with its output as every
    scenario's reason. MXIP's compose and kind stacks run `bin/no-stack-up.sh`, which refuses when containers of the
    compose project (or the `mxip` kind cluster) are already up and prints the command that clears them. It never
    deletes anything, and after a refusal the harness neither reads from nor tears down a stack it did not start.
  - Checkpoint sources were read at stack end only when the stack passed, so a failed run had no journal at all
    (that run: "journal 0 events" with no error). They are now read at the end of every stack the harness started.
  - Target helpers run through `HARNESS_TARGET_DIR`, so they work from a harness copied out of the repository.

## Local run 2026-12-20T200014 (commit cd207ad): FAIL, RabbitMQ exited at start

- Preflight passed (no stack up), then `docker compose up` in run.sh failed: `container mxip-rabbitmq-1 exited (1)`,
  so MXTL's migrations never ran (journal: `relation "mx_journal" does not exist`). The user's `rabbitmq.conf` and
  `definitions.json` are byte-identical to the repository (LF), so line endings are not the cause. The container's own
  log, which names the reason, was removed by the teardown.
- **Harness change:** stacks take `on_failure`, run after any failed group and before teardown; MXIP's compose stacks
  run `bin/stack-diagnostics.sh` (container states, host CPU, memory and disk, full logs of exited or unhealthy
  containers, tails of the rest) into `logs/<i>-<stack>-diagnostics.log`. The console lists a run's logs on the
  Results screen and serves them (`/api/runs/<id>/log/<name>`), and CI prints the diagnostics into the job log.

## Local run 2026-12-20T200604: stack starting normally; console showed stale errors

- RabbitMQ started this time (queue samples from 54 s on); run.sh was still waiting for MI and APIM after 3.5 min,
  which is normal. In the first 31 s, while containers were starting, the mock, fault proxy and broker sources failed
  to read (timeouts, connection resets, "rabbit app not running"); the console kept showing those first errors as
  "not readable" even after later reads succeeded, because a mock with no payments yet returns no records.
- **Harness change:** each source's stats count reads and failed reads and keep the latest outcome; a source that
  reads again after errors emits `source_ok`. The console decides a source's status by its latest read ("readable, no
  records yet", with a note that it failed while the stack was starting), counts only sources whose latest read
  failed as not readable, and says "not readable yet" while a run is live. CI annotations do the same.

## M7 plain-language console (2026-12-21)
- New main console from the approved v2 mockups; classic console at `/classic/`; plain words in
  `targets/mxip/plain.yaml` (32 rules, 119 scenarios, steps for 8) and `target.yaml` `console:`.
- Checked: core tests 93 passed; lint PASS; seam PASS; `node --check` on both consoles (CI now checks both).
- Browser check (headless Chrome, no page errors) on demo runs: finished with failures, all green, practice run, a run
  stopped by RabbitMQ exiting (stop hint matched, red part on the map, diagnostics shown), a live run followed over
  SSE (167 → 1006 events, then reloaded as PASS), Start a test practice run, map words toggle and part panel.
- Not checked: a live run against the real stack in this console (Docker run of the previous milestone used the
  classic console).


## M7 follow-up: plain steps and a run against real mocks (2026-12-21)
- Plain steps added for the 12 remaining everyday scenarios (SN-SMOKE-01, SN-GET-01, SN-FEE-02, SN-WH-01, SN-REC-01,
  SN-OUTBOX-01, SN-PROF-01, SN-OPS-01, SN-OPS-02, SN-RESET-01, SN-RESET-02, SN-K8S-01); 20 scenarios now have steps.
- **Docker stack not run here:** the Docker daemon starts in this workspace, but its network refuses Docker Hub's
  image downloads, so the e2e-main stack (postgres, rabbitmq, wso2am and the rest) cannot be pulled. The real-stack
  run is still to do on the user's machine (WSL) or mx-dev.
- Ran instead: the runner with tracing on the ci profile and e2e-main plan against MXIP's real NGB, CPR and Orbit Pay
  mocks (driver groups replaced by a fake executor, as before), followed live in the new console. PASS, 85 of 85,
  no page errors. Seen: progress and current-test panel live, mock events lighting the bank, receipt and permit
  office with moving payments, sentences in "what just happened", Follow a payment with numbered steps and path,
  Report card.
- Console fixes from it: the running test's timer uses the clock (was 0.00 s while live); a payment with no scenario
  is linked to the test running when its first event came; the rules tile is hidden, and the text says so, when a
  payment cannot be linked to a test.
- Stop hints: new target test matches the failure texts seen on real runs (leftover stack → referee, RabbitMQ exited
  or unhealthy → rabbitmq, port in use, disk full). The stopped screen was checked in the browser earlier on a run
  stopped by RabbitMQ.
- Checks: 107 tests passed (core and target), lint PASS, seam PASS, `node --check` on both consoles.

## Leftover stack on the user's machine (2026-12-21, console run of 16 checks)
- Seen: the new console's stopped screen, "Leftovers from an earlier test are still running, so 0 of 16 checks ran".
  The preflight did its job, but the hint said "Press Clean up" and the console had no such button, and "Try again"
  only opened Start a test, so the person had no way forward without a terminal.
- Likely cause of the leftover: the console's Stop sends SIGTERM to the run's process group, and the runner had no
  handler, so it died before its stack teardown. Ctrl-C did the same.
- Fixes:
  - Runner: the first SIGTERM or SIGINT during a run sets a stop flag. The current command (signalled too) ends,
    nothing more starts, the remaining scenarios are "not run" with the reason "stopped by the person running the
    test", diagnostics are skipped, and every started stack is torn down as usual. A second signal quits at once. The
    manifest records `stopped`.
  - Console: Clean up (with a confirmation step) runs the run's stacks' own teardown commands from groups.yaml, one at
    a time, never while a run is going, log in `logs/cleanup-<stack>.log`; then Start again repeats the run's choices
    (profile, suites, scenarios, preset). A run stopped on purpose says "You stopped the test…". The leftover hint no
    longer points at a part on the map, so the map is hidden for it.
- Checks: 109 tests passed (new: stop signal tears down and runs nothing more; clean-up runs the teardown), lint PASS,
  seam PASS, `node --check`. Browser check of the leftover screen: Clean up → confirm → cleaning → All clean, and the
  failure path (Docker not reachable) shows the clean-up log.


## Second nightly (scheduled run 50741564372, 2026-12-21 06:16 UTC, commit 2d00532)
GitHub started it about 5.5 hours after the 00:43 UTC cron.
- **finality: PASS** (2 scenarios). Sources: journal 225, ngb-calls 60, ngb-in-flight 98, **queues 238**, webhooks 55;
  trace 687 events, lint PASS.
- **kind: PASS** (5 scenarios), no compose source read (no source warnings). **ledger-it: PASS** (3), no source read.
- **e2e-main: FAIL**, harness worked as designed: preflight ok, then MXIP's `scripts/e2e/run.sh` (baseline) stopped
  with `dependency failed to start: container mxip-rabbitmq-1 exited (1)`; every scenario not run, diagnostics then
  teardown ran. Same failure as the user's local run 2026-12-20T200014. RabbitMQ started normally in the finality job
  of the same nightly on the same compose file, so it is not every start. The image is the floating
  `rabbitmq:4-management-alpine` tag (MXIP, not changed here).
- **Harness gap found:** the job log showed only the last 80 lines of the diagnostics log, which are healthy
  containers' tails; RabbitMQ's own log (written first) was cut off, so the cause is still not visible. Fixed:
  `ci_annotate` prints the head (first 400 lines) of a diagnostics log, where the stopped parts' logs are.
- **Noise fixed:** optional sources (journal-dc2 outside the DR drill) were listed as "trace sources without
  events" warnings; they are now a note ("optional, not on this stack").
- **p2-soak: PASS** (1 scenario, about an hour): cpr-calls 40, faults 20, journal 129968, ngb-calls 32497,
  ngb-in-flight 1728, queues 4347, webhooks 32487; trace 167104 events, lint PASS.
- **p1-soak: FAIL**, MXIP's k6 threshold, not the harness: `checks{scenario:post_payments}` must be `rate==1.0` and was
  99.96%: 12 of 36,000 POSTs did not get 202 PENDING (and 12 status reads not 200); `http_req_failed` 0.03% (24 of
  72,005), p95 20.7 ms, p99 90.8 ms; dropped iterations within their threshold. The threshold stays as it is; k6 does
  not print the status codes of the 12, so the next step is MXIP's (log the failed responses' status in the soak
  script) or a rerun on mx-dev.

## User's real-stack run 2026-12-21T061558-console (WSL, Docker Desktop, commit 2d00532): 14 of 16 passed
Console run of the 16 everyday checks (suite sunny, profile ci) on the real compose stack, 34 min. The e2e-main
stack came up and ran all 20 groups; the oracle was clean (no safety rule broken). Results:
- **SN-OUTBOX-01 failed:** MXIP's relay benchmark, k6 `checks` threshold crossed in batch mode ("400 accepts, 40 VUs");
  some requests got an unexpected answer. A product or machine-load finding, not a harness one; nothing changed.
- **SN-K8S-01 failed** (and 4 kind scenarios that run with it): `kind` is not installed on that machine, so MXIP's
  `scripts/k8s-e2e/run.sh` stopped with "command not found"; its diagnostics then listed the pods of Docker Desktop's
  own cluster, which became the failure reason.
- **Console problems found and fixed:**
  1. "77 of 16 checks passed": the console counted every result, including the 67 scenarios that ran only because
     they share a group or a prerequisite group with the chosen ones. Counts, progress, "Test N of 16" and the last
     test now use the chosen checks only; the others are told apart ("4 more checks that ran alongside yours also did
     not work") and listed on the report card with a "Ran alongside your checks" label.
  2. Unreadable reasons (a pod table) are shortened in plain view; the full text stays in Engineer details.
  3. "The notebook marked payment … as" with no state word: a sentence without its state now says the part updated
     the payment.
  4. Follow a payment repeated "settled" three times: repeated identical steps are shown once.
  5. Payments: "780 sent" next to "785 followed": one number (785 payments), with "780 reached the bank".
- **Runner and target fixes:** a failure reason prefers the error line ("command not found", "level=error",
  "No such file or directory") over the last lines of output; the stack preflight refuses a stack whose tools are not
  installed (kind stack: docker, kind, kubectl, helm, jq, curl, openssl; compose stacks: docker, curl, jq), naming
  them, with a stop hint in plain words.
- Checks: 110 tests passed, lint PASS, seam PASS, browser check of the console on this real run (copied read-only).

## RabbitMQ "exited (1)" at start: cause found (2026-12-21)
From the diagnostics logs of the user's runs 2026-12-21T055435-console and 061305-console (read-only):
`Error when reading /var/lib/rabbitmq/.erlang.cookie: eacces` then `BOOT FAILED`. The Erlang cookie file was not
readable by the broker. This is the known race when the container's health check (`rabbitmq-diagnostics`, running as
root) creates the cookie before the broker does; it explains why it comes and goes (CI nightly e2e-main, two local
runs) while other starts work. MXIP-side fix (not done here, MXIP untouched): give the service a fixed
`RABBITMQ_ERLANG_COOKIE`, or run the health check as the rabbitmq user, or add a `start_period`. Harness side: a stop
hint now names this cause in plain words and offers Clean up and Start again.

## Review items 1–5 (2026-12-21)
1. **Lab cluster lock.** A stack with `kube_context` (kind: `kind-mxip`) runs with a KUBECONFIG of its own in a private
   temporary directory (never in the reports: it holds the cluster's keys; removed after the stack). MXIP's scripts
   create the kind cluster into it, so a developer's Docker Desktop or cloud context is out of reach. Before every
   group after setup the file must name exactly `kind-mxip` and loopback API servers only, else the stack stops
   ("lab cluster lock: …").
2. **Console logic tests on saved real runs** (`targets/mxip/tests/console/`, `node --test`, no dependencies): trimmed
   copies of three of the user's lab runs (the 16-check run, the leftover-stack refusal, the RabbitMQ cookie stop),
   served by the real console server; app.js runs unchanged in a VM. They check counts (16, not 77), the
   "ran alongside" split, short reasons, whole sentences, no repeated steps, the leftover screen with Clean up, and
   the RabbitMQ hint with its part on the map. Shown to catch the 77-of-16 bug when the fix is reverted. In CI
   (catalogue job).
3. **Images.** A stack's `inventory` command (`bin/stack-images.sh`: compose services, or every container of the kind
   cluster) lists the images before diagnostics and teardown; the manifest records part, image and exact id (not in
   the config hash). Floating tags (`latest`, or a bare major such as `4-management-alpine`, `18-alpine`) are flagged
   in the summary, as a CI warning, and on the report card ("can change").
4. **Stop sent once.** The console sends the stop signal once; a second press answers "already stopping" and the
   button shows "Stopping… switching the system off", so the teardown is never cut.
5. **Nightly watchdog.** A second cron (08:37 UTC) runs only `watchdog`: `core/ci_watchdog.py` checks that a
   scheduled harness run was created in the last 26 h (late runs count; the watchdog's own run is told apart by its
   run name) and otherwise starts one by workflow dispatch (mode nightly), with a warning and a job summary line.
   The core's CI helpers are the only files allowed to name the CI API host (`api.github.com`); the host lint still
   refuses every other non-lab host.
- Checks: 115 Python tests and 5 console tests pass, lint PASS, seam PASS, `node --check` both consoles, the
  watchdog run read-only against the real repository ("a scheduled run was created in the last 26 h").
- Not checked here: a kind run with the lock and inventory on real Docker (kind is not installed on the user's
  machine and Docker Hub is not reachable in this workspace); the next CI nightly's kind job is the first.

## Landing page (v3, approved 2026-12-21)
- The console's Overview is now the approved landing layout: a status bar (headline, progress, Stop, Report card,
  Follow a payment); **Plan** (the chosen checks in run order with worked / did not work / running / to come and their
  time; click one); **Plan's step** (the selected check, why, its steps, its safety rules); **Live topology**;
  **Details** (the selected step: what should happen, what we saw or what went wrong, the payment under test with a
  link to follow it, a proof box; or the part clicked on the map); **Console** (live sentences, raw events, problems
  only, pause). While a run is live the selected check follows the running one until a check is picked.
- **Topology** (all screens): the hub layout from the target (`x` columns may be fractional; `badge: true` draws the
  trouble maker as a badge on the road to the bank), straight lines in a row or column and soft curves between rows,
  no arrows, a plain label on every link. Live links glow and carry dots: indigo out (request), green back (answer).
  A clicked part keeps its own links bright and fades the rest. Parts on a live path count as working.
- Steps of a running check stay the plan (drivers report at the end of a check); live progress is in "what we see
  now", on the map and in the console.
- Checks: 115 Python tests and 6 console tests (new: landing has the 16-check plan, every map part, no arrows, Details
  follows a picked check and part, console filters), lint PASS, seam PASS, browser check on the saved real runs and on
  a live run against the real mocks (dots moving, no page errors).

## Landing page fixes after the first real use (2026-12-21)
- **"This screen could not be drawn: Cannot read properties of undefined (reading '4')"** on a run started from the
  console: the page opened the new run before the runner had written its manifest, so no checks were known and the
  landing read the state of a check that did not exist. The same run then never went live (it was read as finished
  with no trace). Fixed: a run without a manifest shows "Getting the test ready…" and is opened again every second
  until the plan exists (then it switches to the live view by itself); a run with no checks (an empty change class)
  says "Nothing needed to run" instead of an empty landing.
- **Lists jumped back to the top** every live update (the screen is redrawn twice a second): the Plan, the steps and
  the Console keep their scroll position now.
- Sweep: every screen (Overview with clicks on a check, a part, both Details tabs, console filters, words switch;
  Report card; Follow a payment; Start a test) on 17 saved runs (finished, failed, stopped by leftovers and by the
  RabbitMQ cookie, practice, live, just started, empty): no page errors. A run going from "starting" to live was
  checked too.
- New console test: a just-started run (fixture with no manifest) shows as starting on every screen (7 console tests).
- Still MXIP-side: the user's runs at 09:42 UTC again stopped on RabbitMQ's `.erlang.cookie: eacces`.


## MXIP change, approved by the user: RabbitMQ gets a fixed lab cookie (2026-12-21, corrected)
- First attempt (bc25508) set only `RABBITMQ_ERLANG_COOKIE`. It did **not** fix the race: the local run
  `2026-12-21T122454` (commit b8d6c8f) failed again with "`.erlang.cookie: eacces`". Both Erlang VMs (broker and the
  health check's CLI) start distribution, which reads or creates the cookie file, before they apply that variable.
- Fix: the same lab value passed as `-setcookie` to both VMs (`RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS`,
  `RABBITMQ_CTL_ERL_ARGS`; docker exec inherits them), so no VM touches the file.
- Proof: a scratch workflow (branch `scratch/rabbit-cookie-race`, run 50801151928) runs the health check as root
  every 0.2 s from the container's first second: no setting 0/3 up, `RABBITMQ_ERLANG_COOKIE` only 0/3 up (eacces
  every time), `-setcookie` 3/3 up.

## Performance review (2026-12-21)
Measured on a run the size of the P2 soak (167,130 events, 62 MB trace) and on live runs against the real mocks.

| # | Issue | Before | After |
|---|---|---|---|
| 1 | Live tail re-read the whole live file twice a second for every open page | 1.8 s server CPU per 10 s per page (60 MB file) | ~0 s (reads from where it stopped) |
| 2 | Catalogue, plain words and coverage rebuilt on every request | 0.14-0.37 s per page load / run opened | < 10 ms (cached until a target file changes) |
| 3 | `/trace` parsed and re-encoded every event, sent uncompressed, and **stopped at the first 50,000 events** (a soak showed its first 30 %) | 1.0 s, 63 MB, 50k events | 0.2 s, 0.7 MB gzip, all 167k (latest kept past 500k) |
| 4 | Opening a live run replayed every event over SSE, one message each | 4.6 s to show 167k | 1.4 s (one trace request, then follow from its end) |
| 5 | Tracer attribution tried every window for every event | 2.7 s (167k x 330) | 0.06 s (binary search, same result, tested against the old loop) |
| 6 | Live mock logs were fetched and re-keyed whole on every 5 s poll (grows with the run) | ~0.2 s per poll at 32k calls | 0.001 s (`append_only`: only new records) |
| 7 | Console recomputed everything from all events on every redraw; the map ran a path search per event; Details described every event of a check | redraw 43-320 ms | redraw 15-55 ms; live redraw median 12-19 ms at 50 events/s |

- Same results: event counts of a real-mock run equal the earlier run (ngb 306, cpr 36, webhooks 255); the console sweep
  over 17 saved runs has no errors; 119 Python and 7 console tests pass (new: trace whole + gzip + SSE from an offset,
  catalogue cache, attribution equivalence, append-only reads with a reset).
- Not changed: the journal source still reads the whole ledger table at each checkpoint (a few times a run); the mocks
  ignore a `since` filter, so incremental reads there would need an MXIP change.

## MXIP change, approved by the user: compose e2e uses the shared apictl retries (2026-12-21)
- Local run `2026-12-21T130110` (commit d72dd5f): RabbitMQ healthy (the -setcookie fix holds), but step 4 of
  `scripts/e2e/run.sh` stopped the baseline: the first `apictl import` timed out on the client while APIM was still
  creating PaymentsAPI (it went live seconds later), and the plain fallback import got 409 "The API already exists".
- Fix: `scripts/e2e/run.sh` now sources `scripts/ci/apictl-retry.sh` (M35, already used by k8s-e2e and dev-deploy) and
  calls `apim_import` / `apim_publish`; a retry imports with `--update`, so it updates instead of colliding.
- Checked: `bash -n`, `tests/ci/test_apictl_retry.sh` all pass. Full compose run: MXIP CI e2e job, then a local run.

## Live topology: boundaries, and interaction while checks run (2026-12-21)
- Boundaries: `console.topology.zones` (new, generic; checked by `validate_console`: known nodes, one zone each) draws a
  soft box around Callers | Our system (MXIP) | NGB & CPR. Test tools stay outside; the fault proxy sits on the
  crossing to the bank. Nodes moved to give each zone its own columns.
- No interaction while tests ran (user's live run `2026-12-21T141911`): groups reported `whole` or `selftest`
  (baseline, demo-basic, demo-reset-wait) never emitted `case_started`, only their results at the end, so for the
  first ~5 minutes no check was "running" and the map showed every part "Not used" with no moving lines.
  - Runner: `whole` groups start all their checks with the group; `selftest` starts the first with the group and each
    next one at the previous "== <title>: PASS|FAIL" line; `case_started` is emitted per scenario; `group_started`
    lists its scenarios. Trace attribution windows unchanged. Tests: two new runner tests.
  - Console: while a run goes and no check is known to be running (start-up, between groups), the map shows live
    traffic instead of a blank map.
  - Replayed the user's real run at 14:21:30 (mid-baseline): old console 0 moving lines, all "Not used"; new 5 lit
    paths with moving dots (both with old and with new runner events).

## Replay a failed check (2026-12-21)
- A failed check in the plan has a "↻ Replay" button, and its panel a "Replay this check" button. It starts a run of
  only that check with the run's seed (and preset, if any), the same as the report's
  `./harness/run.sh --scenario <id> --seed <seed>`; the runner adds its prerequisites (stack setup, teardown).
- Not offered while the run is still going; the server still refuses a second run (409). Browser-checked on the saved
  run real-16-checks: the button posts `{"scenarios":["SN-OUTBOX-01"],"seed":4711}`.

## Step by step, replay all failed, clean-up, evidence, run names (2026-12-21)
- **Step by step / auto-play:** `run.sh --step` (console default; choose "Auto-play" on Start a test) waits before each
  batch until `<run dir>/next` (console: ▶ Run next) and plays the rest on `<run dir>/auto` (⏩ Auto-play the rest).
  A batch is one driver group: its script runs its checks together, so the runner cannot pause inside it. Stop works
  while waiting; 30 minutes without an answer stops the run (`step_wait_expired`) and its stack is torn down.
  Timeouts per group are unchanged (the wait is outside the group). Events: `waiting_next`, `next_go`, `auto_play`.
- **Replay all failed:** one button in the plan header starts one run of every failed check (same seed/preset).
- **Clean up:** a Clean up button on every finished run; and the console cleans up by itself when a run it started
  ends, however it ends (stopped, failed, refused, passed), with the stacks' own idempotent teardowns. The CLI runner
  still tears down only stacks it started.
- **Evidence:** `core/evidence.py` writes `evidence/<ID>.html` (+ `.json`) per check and `evidence-report.html` with all
  of them: what the check expects, result, reason, timing, events attributed to it and payment paths, the referee's
  rules, the check's part of the driver log, versions and images, and the reproduce command. Log lines are scrubbed
  like the trace plus password arguments/variables (tested). Console: "Evidence report" on the run, a small
  "Evidence" button on each finished check in the plan, and "Evidence for this check" in its panel.
  A fault while writing evidence is recorded in `manifest.evidence.error`, never hidden.
- **Run names:** `manifest.name`, e.g. "Full check · Mellow Crane" or "Replay: A normal payment goes through · Swift
  Otter"; `--name` / the console's "Name this test" wins. Run folders keep their timestamp ids.
- **Stop hints:** the failure's own reason is matched first, the diagnostics only after; the waiting-line hint no
  longer matches RabbitMQ's normal "0 servers failed to start", the disk hint no longer matches the free-space line,
  and a new hint explains an APIM API upload that did not finish (run 2026-12-21T130110 had been shown as a
  RabbitMQ failure).
- Checked: 126 Python tests (new: step mode in runner and console, auto clean-up, evidence and names, log scrubbing),
  7 console tests, lint, seam; browser on saved and replayed real runs (evidence pages 200, bad check id 404, step
  banner posts `next`, replay-all posts the failed ids, start posts `step` and `name`).

## The lab: Prep, play one check at a time (2026-12-21)
- **On launch nothing runs.** The console only looks for leftovers (the stack preflight) and says "Prep cleans them up".
- **Header:** the lab's state — Not ready · Cleaning up · Warming up (with a clock) · Ready (· playing) · Problem
  (with the cause, matched to a plain hint) — and Prep / Prep again, Clean up, Stop.
- **Prep** = clean up (the stack's teardown), then the stack setup with its own checks (`run.sh --prep --keep-stack`).
  Ready only when the setup's checks passed and the new stack `health` command (bin/stack-health.sh) says so.
- **Play / Replay** a check: `run.sh --warm --no-prereqs --keep-stack --stack S --scenario <id>` on the warm stack (no
  preflight, setup or teardown). Not warm → it preps first. A check of the setup group is played by preparing again.
  A check runs with the other checks of its group (one script); the page says so. **Run all** = prep, play every
  check of the list in order, clean up after.
- **One at a time:** one lab job; while it runs every other Play/Replay/Run all is disabled (greyed), Stop stays.
  The old POST /api/runs refuses while the lab is warm (practice runs still allowed).
- **Clean-up:** after Run all, Clean up, 20 min without a play (`LAB_IDLE_S`), and when the console closes. A Ready
  lab checks health every 30 s; a stopped system shows as a Problem. A stopped play asks for Prep again.
- **Screen:** the Lab tab: top panel (Run all · Stop · Replay N failed · Evidence report for the session); each check
  has ▶/↻, ■ while running, and Evidence; its panel has Play/Replay/Stop/Evidence. Steps and the map are linked:
  a step lights the parts it names (tags under each step), a clicked part marks the steps that use it. History
  (the run picker) opens a past run's own page.
- **Evidence for the session:** GET /api/lab/evidence: the latest evidence of every check played, from all its runs.
- **Note:** playing a group alone on a warm stack skips the earlier groups that a full run goes through first. If a
  check fails alone but passes in Run all, it depends on an earlier group; that is worth a finding, not a weaker check.
- Checked: 129 Python tests (new: lab launch, warm-up first, warm reuse, one job at a time, Run all cleans up, idle
  clean-up, failed warm-up with its reason), 8 console tests (new: the lab on launch, everything greyed while busy),
  lint, seam; browser walk-through on a delayed fake lab (warming → playing → ready → a failed check → evidence).
  Not yet run against MXIP's real Docker stack: Docker Hub is not reachable from the build workspace.

## Fix: the lab page stayed on "Loading…" (user, Windows, 2026-12-21)
- Cause: each `/api/lab` asked for the target's fingerprint ~108 times (`default_stack` called `catalogue()` once per
  scenario), and each fingerprint walks ~185 files. Cheap on Linux (0.2 s), tens of seconds on Windows; the page asks
  every 1-5 s, so requests piled up and the page waited for the lab before drawing anything (no tabs, no lab bar).
- Fix: the default stack is cached with the catalogue; the fingerprint is taken at most every 2 s (`STAMP_TTL_S`) and
  no longer walks the fixtures folder; the page draws at once and fills the lab state in when it arrives. Test: three
  lab requests take at most one walk.
- Also: a run started outside the lab (`run.sh --watch` with a selection, as the user did) is noticed (`outside`): the
  lab shows it with a "Watch it live" link and refuses Prep, Play and Clean up until it ends, so it never tears a
  stack down under a running test. A stale live file (older than 2 min) does not block.

## Nightly check 2026-12-22 (harness.yml run 50995639005, scheduled 00:43 UTC, started 07:00 UTC, commit 94190b0)
- **nightly-kind: PASS** (5 scenarios) with the cluster lock: no "lab cluster lock" refusal, no kube_context_refused.
- **Images:** every compose and kind stack printed its "## Images (<stack>)" table with floating tags flagged
  (e2e-main 6, soak 4, finality 4, kind 2) and the "these images can change between runs" warning.
  **ledger-it had none**: the stack had no `inventory` (Testcontainers starts and removes its containers inside Maven).
  Fixed: `stack-images.sh testcontainers <src>` reads the image names from the test sources and the exact ids from the
  images the build left on the runner (postgres:18-alpine, rabbitmq:4-management-alpine, ryuk).
- **p1-soak: FAIL**, the same in the last three nightlies: ST-OPEN-10 `checks{scenario:post_payments}` 99.96% (11 of
  36,001 POSTs and 11 GETs refused), latency fine (p99 25 ms), nothing dropped. Cause: MXIP's `scripts/e2e/soak.sh`
  mints one partner token for the open-model k6 run ("the run's tokens live one hour") and P1 runs it for 60 min, so
  the last second runs on an expired token (APIM `JWTValidator Invalid JWT token` at 08:07:44, one hour after start).
  A test-driver problem in MXIP's script, not a payment fault. **Not changed**: the fix is in MXIP (refresh the token
  during runs longer than ~50 min, e.g. in tests/k6/payments-open.js, or mint per segment), which needs the user's
  approval; shortening P1 would weaken the soak.
- **Watchdog:** the 2026-12-21 08:37 watchdog started at 18:09 UTC (GitHub delays schedules by hours) and logged "a
  scheduled harness.yml run was created in the last 26 h; nothing to do"; no workflow_dispatch nightly was created.
  The 2026-12-22 08:37 watchdog had **not started by 13:23 UTC** (checked 09:15, 10:20, 11:21, 12:22, 13:23); no
  workflow_dispatch nightly was created. Not a harness fault: GitHub queues scheduled runs late (the 00:43 nightly
  started at 07:00, yesterday's watchdog at 18:09). Its result is not known; the next nightly check should read it.
- The `## Images (ledger-it)` table can only appear in the next scheduled nightly (push runs do not run ledger-it).
- **Flaky self-test fixed:** push run 51065473034 (MXIP commit 2a8a1da) failed on
  `test_step_mode_runs_a_batch_per_press_then_plays_the_rest`: its last practice start raced the finished run's
  automatic clean-up, which rightly refuses new starts (409) while it goes. The test now waits for the clean-up;
  5 repeated runs and the full suite (131) pass. The next push run (51066589339) had passed already.
- **Actions list:** push runs show their commit messages; the scheduled watchdog keeps "harness nightly watchdog".

## Test plans: release gate, the top 10 (2026-12-22)
- New `harness/targets/mxip/plans.yaml` (generic: schema `plans` in maps.schema.json): named, ordered scenario lists.
  `release-gate` = SN-PAY-01, SN-IDEM-01, RN-NGB-B, CX-MXTL-RESTART, SN-OUTBOX-01, RN-REC-R2, RN-EDGE-OPERATOR,
  RN-EDGE-401-NOCERT, CX-DR-S6, ST-OPEN-10; the plan and its reasons: `harness/docs/TEST_PLAN_RELEASE_GATE.md`
  (exported from the Claude Doc, which keeps the run status).
- `run.sh --plan release-gate` (adds the plan's scenarios to any --scenario; unknown plan refused); the manifest records
  `filters.plan` and names the run after the plan. Lint: unknown, planned-only or repeated ids, and a missing doc fail.
- Console: each plan is a test list ("Release gate (top 10)") in the Lab and on Start a test, in the plan's order.
- `--plan` runs ST-OPEN-10 at the soak group's default length; the full hour is `--preset P1` (still blocked by the
  one-hour soak token in MXIP's soak script, see the 2026-12-22 nightly check).
- Checked: 133 Python tests (new: a plan runs its scenarios and the lint checks it; plans are console test lists),
  8 console tests, lint, seam; practice run of the plan selects the 10 across e2e-main, kind and soak; browser: the
  Lab lists the 10 in order.

## Authorization lab group (2027-01-01)
- New env `native` (generic: processes on the host, no containers) and stack `authz-lab`, which wraps `labs/authz/lab.sh`:
  setup `up`, group `test` (report `selftest`), teardown `down`. Scenarios RN-AUTHZ-01 to 06, class `authz-lab`
  (`labs/authz/**`), profile ci; on a pull request that touches only the lab, only this stack runs.
- Checked: run `authz-1` 6/6 PASS (setup 72 s, group 93 s, teardown 23 s). With the OPA default set to allow and the
  write scope removed from the MI definition, exactly RN-AUTHZ-05 and 06 fail. 133 Python tests, 8 console tests, lint, seam.
- Limits: runs on Linux x86-64 only; no oracle or trace sources (the payment platform is not involved); a hosted runner
  downloads about 800 MB of release zips per run. Not yet run on GitHub Actions.
