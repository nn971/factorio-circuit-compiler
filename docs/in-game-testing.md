# In-game acceptance testing

The real-engine acceptance suite runs the pinned Factorio 2.1.28 headless binary against the
compiler's generated blueprints and the reusable `AssemblerDevice` probe. It needs no LLM, MCP,
RCON, interactive client, manual wiring, or network access once Python dependencies are installed.

## Prerequisites and one command

The suite expects exactly this local archive (the `~` is expanded by the launcher; the archive is
left intact):

```text
~/factorio/factorio-headless_linux_2.1.28.tar.xz
```

Run everything from the repository root:

```sh
uv sync --extra dev
uv run pytest -m acceptance tests/in_game -v
```

The explicit `-m acceptance` is required because ordinary `uv run pytest` excludes acceptance
tests. A missing archive, failed extraction, missing record, incomplete trace, engine timeout, or
skipped engine test is a failure, never a pass.

The launcher (`tools.factorio_test`) performs these prerequisite checks
before any case runs:

1. Locate the archive, compute its SHA-256, and extract it safely into a digest-keyed user cache
   directory under `~/.cache/factorio-circuit-compiler/factorio-headless/`. Archive member paths are
   validated and Python's `data` extraction filter is used; only a complete extraction with a
   digest marker is published. The archive is never modified and no download or privilege
   escalation is attempted.
2. Validate that `bin/x64/factorio --version` reports exactly `2.1.28` and that `--help` exposes
   `--test-scenario`, `--test-arg`, `--test-ticks`, `--config`, and `--mod-directory`.
3. Write a fresh isolated run directory with its own `config.ini`, `mods/`, scenario, logs, output,
   and unique run ID. `read-data` is the extracted data directory and `write-data` is the run
   directory; both paths are verified in `factorio-current.log`.
4. Use a fixed base-game profile: `base` enabled and every other shipped official mod (for example
   `space-age`, `quality`, `recycler`, and `elevated-rails`) explicitly disabled. The log's loaded
   mod names and versions are checked; unexpected mods fail the run.
5. Stage `scenarios/fcc/control.lua` and a scenario-local `fixture.lua` JSON module under the run's
   write-data tree. Bulk fixtures never travel on the command line. The scenario has a Lua tick
   deadline and fails explicitly; Python additionally enforces a wall-clock timeout and terminates
   the child process group.

Scenario discovery is checked first by a trivial fixture in `tests/in_game/conftest.py`. The full
run records the engine version, archive SHA-256, loaded mods, command, exit status, paths, trace,
and record.

## Required cases

| Case | Test | Independent check |
| --- | --- | --- |
| Scenario discovery | `test_trivial_scenario_is_discovered_and_completes` | Trivial fixture imports, builds, traces, records, and exits cleanly |
| Intentional failure | `test_intentional_failed_scenario_is_reported` | A deliberately short Lua deadline fails explicitly, exits nonzero, and writes a failed record with diagnostics |
| Calibration | `test_calibration_direct_and_cascaded_tick_offsets` | Direct tap and one/two arithmetic stages lag observed input by 0/1/2 ticks, including edges and return to zero |
| Compiled scalar | `test_compiled_scalar_matches_physical_simulator` | `y = x + 1` matches a fresh `PhysicalSimulator` tick by tick; declared phase checked separately; repeatability test runs twice |
| Vector and color | `test_vector_and_color_exact_maps_and_clear` | Red/green shared identity maps stay separate; 64-lane whole-vector map is exact and clears without stale lanes |
| Event crossing | `test_event_crossing_sum_into_interval_and_valid` | `SumInto` right-closed intervals: payloads 2+3+5 sum to 10, simultaneous pulse included, next empty interval is payload zero with valid high; raw trace matches `PhysicalSimulator` |
| J3 device | `tests/in_game/test_j3_device.py` | Real assembler probe, disabled control, and a fresh delayed-enable validation trial |
| Autonomous mall closed loop | `tests/in_game/test_autonomous_mall.py` | Compiled controller, shared recipe reader and L worker pool over real robots: exact crafts, conservation, policy-window and controller replay audits, multi-cycle status stability and target reactivation, power/logistics coverage and four-worker concurrency |

## Timing convention

The scenario drives input constant combinators in `on_tick` and observes circuit networks in the
same `on_tick` callback. The fixed convention measured by the calibration case is:

- a write applied at tick `t` becomes visible on the input network at the next observation,
  tick `t + 1`;
- a direct tap lags the observed input by 0 ticks;
- one arithmetic stage lags the observed input by 1 tick;
- two cascaded stages lag the observed input by 2 ticks.

Trace rows contain both the absolute engine tick and the relative sample index. Row `k` observes the
write applied at row `k - 1` (rows before the first write observe zero/empty input). For compiled
cases the trace's observed input rows are fed directly to a fresh `PhysicalSimulator`; every defined
physical output must match at every tick without adding a second phase adjustment. The compiler's
declared output phase is applied only when comparing against logical expectations.

Trace rows record full replaced input values, observed red/green networks, and explicit
`connected` versus missing-connector state. Event payload and `__valid` stay separate. Missing or
extra live wires, leftover ghosts, ambiguous entity placement, and unpowered consumers fail during
scenario setup or run.

## Runner self-tests

The routine suite keeps the pure-Python runner tests independent of Factorio:

```sh
uv run pytest tests/in_game/test_runner_unit.py tests/in_game/test_j3_model_unit.py -v
```

They cover missing, stale, truncated, duplicated, and out-of-order records; wrong engine
version/schema; zero exit without completion; Python timeout termination; a one-tick-shifted
comparison reporting the correct first mismatch; a removed expected wire detected by the
independent blueprint connectivity verifier; fixture drive validation; safe Lua string encoding;
archive traversal/symlink rejection; and the frozen J3 model rules.

## J3 device trial

The generated probe (`examples/assembler_device_probe.py`) keeps the iron-gear recipe, two-plate
requester demand, disabled enable dock, lamps, and the five green READ marker outputs. Each case
starts fresh and powered, with empty inventories, no logistics coverage, and exactly two iron
plates inserted into the requester once. The trace records the device docks (`recipe`, `enable`,
`requester_demand`, `ingredients`, `requester_contents`, `provider_contents`, `working`,
`finished`), the five green READ outputs, machine recipe/status/crafting progress/products finished,
requester/provider inventory, and the requester chest's actual logistic request filters.

J3 tick zero is the first observed high `signal-E` at the green enable dock. Relative to that tick,
the clean calibration trial measured:

| Reading | Frozen value |
| --- | --- |
| `working_tick` | 40 |
| `working_total` | 24 |
| `finished_tick` | 64 |
| `finished_total` | 1 |
| `provider_contents_tick` | 77 |

The measured delays and readings are stored in `tests/in_game/j3_measured_timing.json`. The small
deterministic model in `tests/in_game/j3_model.py` uses those frozen timing parameters to predict
requester stock drops, working interval, completion pulse, and provider delivery from input stock,
enable, and recipe. It deliberately supports only the single-craft protocol (exactly two plates and
at most one sustained enable interval) and rejects interrupted enable schedules or different stock
explicitly. The disabled control keeps two plates untouched with no work, pulse, or gear. The
held-out validation trial delays enable by 17 ticks: model validation starts after the initial
requester stock is observable at the dock, includes the whole disabled prefix, and then checks all
transitions and counts relative to the observed enable; the model is not refitted. Dock rows are
also fed into a fresh Python recorder from `build_recorder` via `simulate_closed_loop` and
`replay_trace`; its outputs must equal the real recorder's settled READ values.


## Autonomous worker acceptance (L)

The active-worker acceptance uses the same isolated launcher and real engine. The worker pool
is generated by `benchmarks/autonomous_mall/pool.py` from compiled periodic cells, a shared
dispatcher and Event completion modules, plus typed split-feed assembler devices, a roboport
stock reader, a public robot-statistics roboport, storage chests, roboports and embedded power.
Every generated substation has an energy source inside the measured nine-tile supply square;
one source may feed several substations, and sources and substations may sit on the half-tile
grid so the dense four-worker layout still has room. The pool blueprint is independently
structure/connectivity checked with explicit prototype specs. Generate one and its public port map with:

```sh
uv run python -m benchmarks.autonomous_mall.pool \
  --workers 2 --output worker-pool.txt --port-map worker-pool-ports.json
```

The production acceptance drives the reference five-fast-splitter workload from 230 iron plates
and 113 copper plates using two real workers, real logistic robots (40 default, 20 per cell and
cargo capacity 4), requester and passive-provider chests, storage and a roboport. Each worker
latches its per-craft ingredient readback, subtracts actual machine contents (the assembler is
built with `read_contents=True` plus recipe readback) and the held feeder-insertion item, and
meters its requester against the exact remaining crafts; the worker pool derives the remaining
craft count with one `each + 0` scalar stage. A different recipe is only latched after the
machine and feeder hand have been clean for two consecutive worker observations. A complete
old-recipe set may finish as an extra old craft under the old identity; a partial residual is
not topped up. Once no old craft can start and the feeder hand is empty, the worker clears the
machine recipe; Factorio moves the residual input to the output path/provider, and the worker
then commands and latches the new recipe. Cleanup also runs autonomously at the end of an
assignment: a worker that still holds residual material after its quiet drain clears the recipe
without waiting for another offer, requires two clean observations before rearming, and forces a
fresh clean latch on the next offer even when it repeats the recipe. Cleanup issues no new
ingredient demand, so all workers can clean concurrently without mutual ingredient dependencies.
The headless regression `test_idle_residual_is_evacuated_without_offers_then_gear_round_delivers`
injects one partial iron plate into each of two belt machines during the drain and proves both
plates become public, no extra belt is made, and the later gear round delivers from the recovered
material. It runs an anonymously
scheduled round, closes only after every compiled worker is ready, no receipt or completion
Event is in flight, public stock is stable and every logistic robot is idle, and plans the next
round from that settled public state. The harness uses deterministic prefix replay: Python serializes
anonymous offers, Lua performs only the generic four-phase sender handshake and records the
trace, and the final uninterrupted run is audited offline against Python's decisions. Two
independent fresh worlds are compared by normalized trace. A separate surplus-stock trial
exercises the stopping path without changing the lean result.

The production audit does not trust the cumulative grand total. It anchors every native
`products_finished` count and the machine's recipe, assigns each finish to the accepted job for
that worker, checks unique receipt edges, a captured recipe/count witness, busy evidence, receipt
release, enough independent native completions, readiness before the next receipt or settlement
boundary, and no unassigned completion, and separately reports shortages and excess. Missing
release or readiness witnesses, stuck local or aggregate receipts, premature readiness,
overlapping assignment windows and unresolved final assignments fail closed; partial-trace
diagnostics are distinct from success. The audit uses measured capture-ready skew and aggregate
receipt lag constants and does not trust the Lua round markers. It compares each native batch
against the public completion Event, the per-worker cumulative total and the shared total at the
measured completion-path offsets in [the worker
contract](worker-contract.md). The offsets are 6, 8 and 8 ticks for one worker, 8, 8 and 10
for two, and 10, 8 and 12 for four.

The generic fixture gained fields used by this acceptance and its pure-Python tests:

- `research` applies a fixed technology list during setup;
- `rounds` serializes guarded anonymous job offers, with `worker_count`, `early_finish` and
  `round_settle_ticks`; Lua drives only `request`/`offer`/`valid` and observes `accepted` and
  `available`, while still recording every input/output/probe row;
- `round_slot_reuse` lets that sender return to a freed worker while another worker is still
  occupied; the offer is presented payload-before-valid, the valid low interval and
  multi-acknowledgement rejection are checked, and normal rounds keep the conservative settled
  scheduler. A `clear_inventory` fault action supports controlled blocked-output recovery;
- round traces record a `sequence` object (round, offer, phase and round-complete marker);
- the runner flattens terrain to a dry tile over the actual placed footprint before blueprint
  import, so random map seeds cannot invalidate large placements; pool blueprints embed their
  own power infrastructure (with shared in-range sources and half-tile fallback sites) and use
  `power=False` to keep power placement deterministic.

The device mechanics probes in `tests/in_game/test_device_mechanics.py` freeze the assumptions
used by the worker stop logic: a recipe command changes the machine recipe two ticks after the
observed command and the ingredient readback two ticks after that; disabling mid-craft freezes
progress and drops `working`, while re-enabling finishes the old craft before a switched recipe
is applied; continuous enable emits single-tick native finish pulses with value 1. The live
requester trash flag is verified through the `logistic_sections_meta` field. The `each + 0`
reduction is checked in the engine against empty, single-lane, multi-lane, negative and
cancelling vectors. A fifth assembler protocol exposes the feeder hand in HOLD mode; a
circuit-disabled inserter can still drop a held item, and production traces account for machine
input/output buffers, inserter `held_stack` and requester contents. Public stock includes
provider and storage chests, and the public robot-statistics port proves all logistic robots are
idle. A separate assembler-device regression verifies that clearing the recipe moves residual
input into the provider rather than destroying it; that measured behavior is the basis for the
lossless cleanup path.

Run the real-engine acceptance (the production case is session-scoped and may take several
minutes):

```sh
uv run pytest -m acceptance tests/in_game/test_device_mechanics.py -v
uv run pytest -m acceptance tests/in_game/test_worker_pool.py -v
uv run pytest -m acceptance tests/in_game/test_worker_corrections.py -v
uv run pytest -m acceptance tests/in_game/test_worker_cadence.py -v
uv run pytest -m acceptance tests/in_game/test_autonomous_workers.py -v
uv run pytest -m acceptance tests/in_game/test_autonomous_mall.py -v
```

The pool layout generation and independent verification for one, two and four workers are in
`tests/benchmarks/autonomous_mall/test_dispatch.py`, including the in-range source and
substation-coverage checks; the physical cost report is
`uv run python -m benchmarks.autonomous_mall.worker_costs --output worker-costs.json`.
`tests/in_game/test_autonomous_mall.py` composes the compiled controller, one shared recipe
reader and the L worker pool into a powered and logistics-covered layout. It runs the lean,
surplus, changed-input, worker-slot reuse, zero-target, already-met, post-settlement target-change,
target-stability and four-worker workloads, and replays the real controller input nets through a
fresh standalone controller module. Stability cases observe the controller across multiple
15-tick state periods after settled, blocked or fault rises and verify continuous status, no
unnecessary dispatch while settled, reactivation after a target change, and recovery from
blocked or fault state. Independent native-completion, recipe-balance, offer-protocol and settled
policy-window audits are in `benchmarks/autonomous_mall/closed_loop_production.py`; Python-level
metadata, reference-policy and audit-mutation tests are in `tests/benchmarks/autonomous_mall/`.
The composed layout check verifies serialized collision/wire-reach structure, red/green
connectivity, every non-power entity inside substation supply coverage, every substation with an
in-range energy source, every logistic chest inside roboport coverage and a connected roboport
network. The power pass runs after inter-module wiring so the relay combinators added by that
wiring are covered too.

`tests/in_game/test_worker_cadence.py` compares a continuously supplied machine with the
worker-controlled machine, checking interior completion intervals and zero-progress gaps so the
control path is not adding idle ticks. Its gear control measures the 30-gear, 48-tick cadence;
its feed-sufficient copper-cable control uses matched bulk-inserter research and has no
interior zero-progress gap. `tests/in_game/test_worker_pool.py` also runs the four-worker pool
with four concurrent jobs and checks that the last accepted short job completes before the
first long job. `tests/in_game/test_worker_corrections.py` adds the adversarial two-worker
cleanup-liveness run (partial multi-ingredient residual, unavailable gear, feasible gear jobs),
late requester delivery/trash, partial-residual evacuation, blocked output and the v5
feeder-hand probe. `tests/in_game/test_autonomous_workers.py` also replays the real production
controller and worker-feedback observations through a direct compiled dispatcher fixture and
compares every defined output with a fresh simulator tick by tick; the fixture's applied inputs
are checked against the production schedule at the drive-before-observe offset.

## Artifacts and reproducing a failure

The last runs are kept in an ignored directory, one subdirectory per unique run ID:

```text
.factorio-test/runs/<run-id>/
    config.ini
    mods/mod-list.json
    scenarios/fcc/control.lua
    scenarios/fcc/fixture.lua
    factorio-current.log
    process.stdout.log
    process.stderr.log
    script-output/<run-id>.trace.json
    script-output/<run-id>.record.json
    report.json
```

`report.json` includes case, run ID, engine version, archive SHA-256/path, base/tested revisions,
seed, blueprint SHA-256, fixture path, command, exit code, duration, loaded mods, verified paths,
record/trace files, row count, and diagnostics. Failure records and the partial trace are preserved;
route-level comparison failures call `write_mismatch_artifact` to persist the first differing index,
tick, port, expected/actual values, and neighbouring rows. No saves, archives, engine binaries, or
generated traces are committed.

Rerun one case with its pytest node ID, for example:

```sh
uv run pytest -m acceptance tests/in_game/test_j3_device.py::test_j3_validation_run_with_enable_delayed_17_ticks -v
```

Repeatability is checked by running two independent acceptance invocations and comparing normalized
traces (relative sample index, inputs, outputs, probes, applied values; excluding run IDs, absolute
ticks, and wall-clock metadata). The committed comparator also compares failed-run evidence such as
the intentional deadline failure. The suite additionally runs the compiled scalar case twice and
compares `normalized_trace` directly.

```sh
rm -rf .factorio-test/repeat/inv1 .factorio-test/repeat/inv2
FCC_FACTORIO_ARTIFACTS=.factorio-test/repeat/inv1 uv run pytest -m acceptance tests/in_game -v
FCC_FACTORIO_ARTIFACTS=.factorio-test/repeat/inv2 uv run pytest -m acceptance tests/in_game -v
uv run python -m tools.factorio_test.repeatability \
    .factorio-test/repeat/inv1 .factorio-test/repeat/inv2 \
    --output .factorio-test/repeat/repeatability.json
```

The comparison command exits nonzero on any case/run-count/trace/failed-evidence difference.

## Troubleshooting

- **Archive missing or wrong version**: the error names the expected path and exact `2.1.28`
  requirement. Provide that local archive; no download fallback is attempted.
- **Cache**: extraction is keyed by archive digest under
  `~/.cache/factorio-circuit-compiler/factorio-headless/`. A failed extraction never publishes a
  partial cache entry.
- **Incomplete run**: inspect `report.json` and `factorio-current.log`. A nonzero engine exit, a
  failed record status, a missing record, a missing or false `complete` flag in either a passing
  final record or its trace, or a trace shorter than `expected_rows` fails the test.
- **Deadline or timeout**: the scenario fails explicitly at its Lua tick deadline; a hung process
  is terminated by the Python wall-clock timeout and its run directory is reported.
- **J3 mismatch**: compare the trace's dock rows with the frozen model predictions; preserve the
  discrepancy rather than fitting parameters to the failing run.
