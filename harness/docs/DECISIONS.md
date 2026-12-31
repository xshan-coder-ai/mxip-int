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

### H-003 Trace from checkpoints and polling over the SUT's own records, not new instrumentation — Final (2026-12-19)
- **Problem:** a per-run event stream needs every hop of every payment, without changing the SUT (H-002).
- **Choice:** read what the SUT already records (ledger journal, mock journals and counters, fault proxy, broker) at
  checkpoints (before each oracle run, at stack end) and by polling, map records to one event schema in the target,
  and time cases from the drivers' streamed output.
- **Why not instrument the SUT** (an OpenTelemetry exporter or log shipper added for the harness): it would put harness
  code into MXIP and break the seam; the SUT's records are also the oracle's evidence, so the trace shows what the
  verdict rests on.
- **Costs:** journal rows appear at checkpoints, not live; a fault proxy change shorter than the poll interval (1 s) can
  be missed (the driver output and the oracle still judge it).

### H-004 Presets resolve in the harness and reach the SUT only through environment variables — Final (2026-12-19)
- **Problem:** stress runs need named, reviewable parameter sets that can be overridden per run, without the harness
  editing SUT files and without any way to raise a platform limit.
- **Choice:** the target declares parameters, limits and env templates; presets are YAML in the target; the core
  resolves defaults -> built-in -> saved -> `--set`, checks everything before a run, and exports only env variables.
  Built-ins are pinned by hash and gated by a PR label; a saved preset carries the config hash it was made on.
- **Why not pass values by rewriting SUT config or k6 scripts:** it would break H-002, and a run would no longer be
  reproducible from its manifest alone.
- **Costs:** a parameter has effect only where a SUT driver reads its variable; the rest is recorded but inert until
  the SUT's drivers read it (listed in STATUS).

### H-005 CI selects by change class computed from the diff; unknown paths run everything — Final (2026-12-19)
- **Problem:** PR CI should run what a change can break (D-CH57-1, TBL-CH57-06) without the author choosing, and the
  chaos drill must never run on a GitHub-hosted runner (H-001 option (a)).
- **Choice:** the class comes from the changed paths through `classes.yaml`; every matching class counts; a path no
  class matches is `unclassified` and selects every ci scenario. The job matrix (one job per stack) is computed from
  the catalogue. The drill profile is pinned to the `mx-dev` runner in `target.yaml` and refused elsewhere by the
  runner itself, behind the workflow's own runner check.
- **Why not a fixed workflow per suite or labels chosen by the author:** a hand-kept job list drifts from the catalogue,
  and an author could lower the class.
- **Costs:** the class map must keep up with new top-level paths (an unknown path costs a full ci run, not a missed
  test); the harness's run jobs duplicate MXIP's builds while both CIs run.

### H-006 The console is a stdlib server with one static page, fed by the trace and a live event file — Final (2026-12-19)
- **Problem:** the six console screens need replay of any run and a live view while `run.sh` runs, without adding
  dependencies to the harness or code to the SUT.
- **Choice:** `core/console.py` (Python standard library) serves a static page (`harness/console`, plain JavaScript)
  and a JSON API over the report directories; the tracer appends each kept event to `live.jsonl`, which the server
  streams as Server-Sent Events. Target labels, topology and metrics come from `target.yaml`.
- **Why not a JavaScript framework and a bundler, or WebSockets:** a build step and a package tree for one local tool,
  and a two-way channel the console does not need; SSE reconnects by itself and works with the stdlib server.
- **Costs:** the page is hand-written DOM code; charts are simple SVG; one run at a time from the console.

### H-007 P5 runs only on the mx-dev runner — Final (2026-12-20, the user's choice)
- **Problem:** the first nightly's p5-soak failed because a GitHub-hosted runner cannot carry 50 POST/s with a 70/s
  spike (payments left RECEIVED and webhooks pending after the drain, O9), not because of the harness or the platform.
- **Choice:** `preset_runners: {P5: mx-dev}` in `target.yaml`. The runner refuses P5 (and saved presets based on it)
  unless `HARNESS_RUNNER=mx-dev`; the nightly matrix leaves it out; the workflow's `lab` job (manual dispatch,
  `mode=lab`) runs it on `[self-hosted, mx-dev]` behind the same runner guard as the drill. P1 and P2 stay hosted.
- **Why:** CH-52 and CH-57 place the load profiles on LAB-5; a shared runner's limit is not the platform's.
- **Costs:** P5 runs only when someone dispatches it and the mx-dev runner is online; the job does not set up Docker,
  Java or the images on mx-dev.

### H-008 A plain-language console; the engineer console moves to /classic/ — Final (2026-12-21, approved mockups)
- **Problem:** the M6 console spoke in scenario ids, check numbers and component names; people outside the team could
  not tell what a run was doing or why it stopped.
- **Choice:** a new main console (What's happening, Start a test, Follow a payment, Report card) whose every word about
  the system comes from the target: `plain.yaml` for rules and scenarios, and `states`, `say`, `stop_hints`, `kinds`
  and `days` in `target.yaml`. The six-screen console stays unchanged at `/classic/`. The lint checks the plain words
  against the catalogue, oracle checks, suites, presets and nodes; the seam check keeps SUT names out of the code.
- **Why:** the approved v2 mockups; plain words in target files keep `core/` and `console/` generic.
- **Costs:** a test's steps are a plan, not live progress, because a driver group reports only when it ends; the
  "what we saw" list and the map carry the live part. Scenarios without written steps show three generic phases.

### H-009 A stop tears the stack down; leftovers are cleared only when the person asks — Final (2026-12-21)
- **Problem:** a stopped run left its compose stack up, and the preflight (which never deletes) then refused every
  later run, with no way out from the console.
- **Choice:** the runner turns SIGTERM and SIGINT during a run into an orderly stop that still tears down every stack
  it started. The preflight still never deletes. The console's Clean up runs the target's own teardown command for
  the stacks of the refused run, only after the person confirms, never during a run.
- **Why:** a person in front of the console should not need a terminal; deleting a stack the harness did not start
  stays a human decision.
- **Costs:** Clean up removes the stack's volumes (`down -v`), as the run's own teardown does; a second stop signal
  still quits without teardown.

### H-010 Kind runs are locked to the lab cluster; images are recorded; a watchdog covers missed nightlies — Final (2026-12-21)
- **Problem:** on a developer machine MXIP's kind script reached the Docker Desktop cluster through the default
  kubeconfig; floating image tags made a failure hard to pin to an image; GitHub skipped or delayed the nightly.
- **Choice:** `kube_context` gives a kind stack a private kubeconfig checked before each group; `inventory` records the
  images of each stack in the manifest and flags floating tags; a second cron runs a watchdog that dispatches a
  missed nightly. The CI API host is allowed only in the core's `ci_*.py` helpers.
- **Why:** "lab and staging only" covers clusters as much as web hosts; reproducibility needs the exact image; the
  nightly is the only full run.
- **Costs:** a script that sets its own KUBECONFIG or `--context` bypasses the private file (MXIP's do not); a nightly
  delayed past 08:37 UTC runs twice (the dispatched one and the late one); images are recorded, not pinned.

### H-011 The landing page: plan, steps, live map, details, console on one screen — Final (2026-12-21, approved mockup v3)
- **Choice:** Overview shows everything about a run at once, in the user's layout; the map uses a hub layout set in
  the target, curved links without arrows, and request/answer dots on live links.
- **Why:** one screen answers "what is running, what should happen, what is the system doing, what went wrong".
- **Costs:** the page is denser than v2; on narrow screens the columns stack.

### H-012 Performance: incremental everywhere a run grows — Final (2026-12-21)
- **Choice:** the server tails live files from an offset, caches target-derived documents by file fingerprint, sends
  traces as raw lines with gzip; the browser loads a live run once and follows from its end, and derives state
  incrementally; the tracer attributes by binary search and reads append-only mock logs from where it stopped
  (`append_only` on a source, declared per target).
- **Why:** soaks run for an hour and produce ~170k events; costs that grow with the run must not be paid per tick.
- **Costs:** `append_only` trusts the target's statement that a log only grows (a shrink is read as a reset).

### H-013 The console is a lab with a warm stack — Final (2026-12-21)
- **Choice:** Prep warms one stack; plays run single groups on it (`--warm --no-prereqs --keep-stack`); one job at a
  time; clean-up after Run all, on Clean up, after 20 idle minutes and on exit. Supersedes "clean up after every run"
  for lab runs (runs started outside the lab keep it).
- **Why:** the person plays checks one by one; starting the stack (minutes) for every check would make that unusable.
- **Costs:** a group played alone does not go through the earlier groups first (see STATUS).

### H-014 A native stack for the authorization lab — Final (2027-01-01)
- **Choice:** env `native` in the core; the lab brings its own servers from pinned release zips on a stack of its own.
- **Why:** it changes gateway-wide settings (application scopes, certificate header) that the e2e stack must not inherit.
- **Costs:** another CI job for changes to the lab and in the nightly rainy suite.
