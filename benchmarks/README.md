# Benchmarks

| Workload | Primary coverage |
| --- | --- |
| [Snake](snake/README.md) | Periodic state, mapping, display and end-to-end physical layout |
| [2048](game_2048/README.md) | Shared expression graphs, packing choices and [mapping diagnostics](game_2048/analyze_mapping.py) |
| [Langton’s Ant](langtons_ant/README.md) | Wide state, indexed updates and interactive controls |
| [Autonomous mall](#autonomous-mall) | Recipe dependency planning, reservations and concurrent dispatch |
| [Packet capture](#packet-capture) | Arbitration, independently delayed fields and receiver cost |

`benchmarks/` contains workloads whose primary purpose is measuring or stress-testing the compiler,
rather than teaching one small language feature.

## Generic physical-layout corpus

`benchmarks/layout_optimizer_corpus.py` and `benchmarks/layout_optimizer_topology_corpus.py` form the
opt-in structural corpus for the public routed-layout optimizer. Their cases are deliberately
synthetic so that placement/routing behavior can be studied without coupling the benchmark to one
compiler lowering strategy or application.

The current corpus covers:

- sparse independent implementation entities;
- many independent long relay chains;
- one high-degree shared net with a shared long trunk;
- one long routed span whose implementation endpoints are fixed anchors;
- a one-tile routing corridor enforced by forbidden regions;
- mixed 1x1 constant-combinator and 2x1 arithmetic-combinator footprints;
- an anchor-heavy perimeter interface with fixed public terminals around movable body logic;
- compact local clusters connected by a sparse inter-cluster cut net;
- crossing red/green mesh connectivity;
- an already-packed near-optimal starting embedding;
- an explicitly opt-in 1,200-object sparse compaction case.

Run the first structural tranche with one deterministic seed:

```bash
uv run python -m benchmarks.layout_optimizer_corpus --proposals 256 --seed 0
```

Run the topology tranche with one deterministic seed:

```bash
uv run python -m benchmarks.layout_optimizer_topology_corpus --proposals 256 --seed 0
```

Run consecutive seed sweeps with `--seeds`, for example:

```bash
uv run python -m benchmarks.layout_optimizer_corpus --proposals 256 --seed 0 --seeds 8
uv run python -m benchmarks.layout_optimizer_topology_corpus --proposals 256 --seed 0 --seeds 8
```

The 1,200-object case is excluded from the default topology tranche and must be requested explicitly:

```bash
uv run python -m benchmarks.layout_optimizer_topology_corpus \
  --proposals 256 --seed 0 --seeds 4 --include-scale
```

Every run validates the supplied layout, optimizes through the same public API, validates the returned
layout, and rejects any result whose lexicographic `(relay count, area, wire length)` objective is
worse than its valid input. Multi-seed runs report best/worst objectives and median physical metrics.

Cheap CI tests validate the nontrivial structural fixtures themselves and preserve exact zero-budget
pass-through behavior. The 1k+ scale case and full stochastic optimization sweeps remain opt-in.

## Annealer observability

`benchmarks/layout_optimizer_observability.py` runs representative corpus cases through the opt-in
observed optimizer while preserving the production optimizer's deterministic artifact. It reports
proposal acceptance/rejection categories, implementation-vs-relay move mix, swaps, topology rebuilds,
best-objective stagnation, relay simplification causes, and deterministic relay-routing search work.

Use at least 257 proposals when you specifically want the scheduled coarse-retopology path to execute;
512 is a convenient inspection budget:

```bash
uv run python -m benchmarks.layout_optimizer_observability --proposals 512 --seed 0
```

Routing work is reported as relay-path search calls and priority-queue pops rather than elapsed time,
so it is suitable for cross-machine regression comparisons. Runtime remains useful as an
informational benchmark measurement, but it is not an optimizer contract. Relay deletions are split
into isolated removals, leaf removals, and degree-two bypasses, with an aggregate consistency check.

The observed optimizer is intentionally opt-in. Routine physical synthesis continues to use the
production annealer directly; CI checks that a fixed seed and proposal budget produce the same final
optimization result through both paths.

## Heavyweight end-to-end benchmark

`benchmarks/snake/` is the canonical large application/layout benchmark. It exercises periodic state,
large vector expressions, physical lowering, physical synthesis, layout, blueprint generation, and
real in-game device integration. Full framebuffer/state semantic simulation and the full framebuffer
compile are intentionally **not** part of routine pytest/CI.

Use the cheapest validation tier that covers the change:

```bash
# Routine gameplay/state and cheap stateless renderer coverage.
uv run pytest tests/integration/test_snake.py

# Opt-in full framebuffer/state semantic acceptance.
uv run python -m benchmarks.snake.semantic_acceptance

# Full lowering census without placement/routing.
uv run python -m benchmarks.snake.census --deep-delays

# Full physical synthesis/layout/blueprint build.
uv run python -m benchmarks.snake.generate --output snake-blueprint.txt
```

Milestone C has an additional application-level physical acceptance command. It always starts from
the failproof safe-folded Snake seed and measures exact entity-footprint occupancy, implementation /
relay ratio, final relay fixed-point redundancy, routed wire length, and optimizer wall time:

```bash
# Optional strict run with the historical >80% stretch target.
uv run python -m benchmarks.snake.layout_acceptance \
  --proposals 4096 \
  --seed 0 \
  --json-report /tmp/snake-layout-acceptance.json \
  --output-blueprint /tmp/snake-layout-acceptance.txt

# Report measurements regardless of the stretch target.
uv run python -m benchmarks.snake.layout_acceptance \
  --proposals 4096 --seed 0 --measure-only
```

Occupancy divides total placed footprint area, including relays, by the bounding-box area.
[Milestone C](../docs/milestone-c-acceptance.md) was accepted at **65.12%**. The optional
strict command still requires greater than 80% by default. It checks for remaining
removable relays and applies a 600-second default optimizer runtime limit.
Use `--measure-only` for comparisons.

Accepted Snake milestones and their physical metrics are recorded in
`benchmarks/snake/baselines.json`. Historical entries are append-only: a new accepted optimization gets
a new named milestone rather than rewriting the previous measurement.

## Parameterized benchmark examples

Several smaller parameterized workloads remain under `examples/` because they are also useful readable
demonstrations:

- bitonic sorting networks from `examples/sorting_network.py`;
- Walsh-Hadamard transforms from `examples/walsh_hadamard.py`;
- stateful vector structures such as FIFO/stack and the autonomous-market controller when timing or
  state realization is under test.

`tests/integration/test_layout_benchmark_examples.py` verifies semantic results, representative-size
compilation, real blueprint serialization, and selected combinator-count regressions for those smaller
cases. Physical synthesis also exposes `placement_metrics(...)` for geometry-oriented comparisons.

## What to record

When comparing compiler strategies, record at least:

- physical combinator/entity count;
- physical net/group count;
- output phase / latency;
- inferred state-domain periods when applicable;
- realized relay and wire counts;
- realized width, height, and bounding-box area;
- layout-specific track/row/column counts when meaningful;
- compiler/synthesis runtime as informational machine-dependent data;
- whether the final blueprint was validated in game when the benchmark has a manual acceptance path.

Keep benchmark assertions focused. Exact counts are useful for deliberate stable regression guards, but
exploratory optimizer measurements should not turn every current heuristic into an architectural
contract. Heavy benchmarks should be opt-in unless their runtime becomes small enough for routine CI.

## Packet capture

Run `uv run python -m benchmarks.packet_capture` to compile the shared priority arbiter and
a single addressed receiver separately. The input size is the number of recipients for the
arbiter and the number of independent vector fields for the receiver. The receiver includes
the comparison against address 1. Each field has its own scalar valid input.

| Module | Size | Combinators | Relays | Total entities | State period | Output phases |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Arbiter | 1 | 31 | 0 | 34 | 4 | 4 |
| Arbiter | 2 | 44 | 0 | 48 | 4 | 7 |
| Arbiter | 4 | 79 | 0 | 85 | 4 | 13 |
| Receiver | 1 | 41 | 1 | 47 | 5 | 1, 2 |
| Receiver | 2 | 58 | 2 | 68 | 5 | 2, 2, 3 |
| Receiver | 3 | 79 | 6 | 96 | 5 | 3, 3, 3, 4 |

These measurements use the default compiler and placement settings. Periods and phases are
physical ticks. Receiver phases list stored fields in order followed by acknowledgement.
Total entities include markers and relays. For two recipients and two fields, the separate
modules use 44 + 2 × 58 = 160 implementation combinators. This subtotal excludes inter-module
wiring, sender logic and device hardware. Recheck timing after composition or changing settings.

### Connected recipients

Run `uv run python -m benchmarks.packet_array` to compile the standalone controls
and the addressed array with two shared vector fields. Each array is one routed
circuit including arbitration, fanout, per-slot observations and a summed reply.
The measurements use the same default settings as the separate modules above.
Compile times are sample wall times in seconds. Footprints include port markers
and relays. Phases give owner, stored fields, local receipt and summed receipt
in ticks. The connected state period is five ticks throughout.

| Slots | Separate logic | Connected logic | Relays | Wires | Entities | Tiles | Phases | Seconds |
| ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | ---: |
| 1 | 89 | 93 | 4 | 138 | 108 | 19 × 15 | 3 / 5 / 6 / 6 | 1.67 |
| 2 | 160 | 158 | 23 | 244 | 196 | 27 × 22 | 6 / 8 / 9 / 10 | 5.04 |
| 4 | 311 | 287 | 61 | 486 | 371 | 35 × 30 | 12 / 14 / 15 / 19 | 32.06 |

The second slot adds 65 implementation combinators, 19 relays and 106 wires,
including changes to shared control and routing. This measurement excludes
assemblers, consumers and sender policy. It does not imply a fixed tile pitch.

The default eight-slot run was stopped after more than seven minutes.
To compare all four sizes with the same smaller placement budget, run
`uv run python -m benchmarks.packet_array --quick --sizes 1 2 4 8`.
This uses one placement attempt with 256 iterations and a target fill of 0.48.
The standalone eight-way arbiter uses 185 implementation combinators.

| Slots | Separate logic | Connected logic | Relays | Wires | Entities | Tiles | Phases | Seconds |
| ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | ---: |
| 1 | 89 | 93 | 17 | 151 | 121 | 25 × 18 | 3 / 5 / 6 / 6 | 0.34 |
| 2 | 160 | 158 | 58 | 279 | 231 | 31 × 28 | 6 / 8 / 9 / 10 | 1.56 |
| 4 | 311 | 287 | 110 | 551 | 420 | 43 × 37 | 12 / 14 / 15 / 19 | 7.12 |
| 8 | 649 | 592 | 313 | 1240 | 944 | 59 × 49 | 24 / 26 / 27 / 35 | 54.66 |

The 1- and 2-slot checks run by default. For 4 and 8 slots with quick placement use
`uv run pytest -m benchmark tests/integration/test_packet_array.py`.

## Autonomous mall

Run `uv run python -m benchmarks.autonomous_mall.fast_splitter` for the offline
two-worker reference. It expands deficits through a single-output recipe DAG
and dispatches feasible jobs in prerequisite order. Missing producers represent
external inputs. Stock includes all reserved inputs until completion. Promised
products cover future demand but cannot be spent. A live roboport observation
can exclude materials already in transit and needs separate accounting.

Run `uv run pytest -s -m acceptance tests/benchmarks/autonomous_mall/test_dispatch.py`
to send recipe and ingredient vectors through a compiled two-slot dispatcher.
Python supplies the scheduler and workers. The fixed 83- and 31-tick service
times exercise overlapping jobs and out-of-order completion. They are synthetic.
With no bonuses or starting intermediates, five fast splitters consume 230 iron
plates and 113 copper plates over 268 single-craft jobs, leaving one cable.

## Autonomous workers

The worker pool is a tileable physical composition: one periodic worker cell per assembler, a
shared dispatcher, completion reporters, an additive completion bus and the logistic
infrastructure (roboports, storage, passive provider, requester and power). Each cell owns its
recipe identity, exact remaining-work metering, clean recipe-latch and local stop/rearm interlock.
The controller and its stock policy remain Python; the physical pool exposes `request`, `offer`,
`valid`, `accepted`, `available`, `finished`, `finished_valid`, `finished_total`, `stock` and
`robots`, plus per-cell diagnostic ports (`owner`, `completed_i`, `ready_i`, `accepted_i`,
`demand_i`, `recipe_i`, `enable_i`, `feeder_enable_i`, `working_i`, `remaining_work_i`).
Every substation has an energy source inside its measured nine-tile supply square; one source
can feed several substations, and half-tile source and substation sites keep the dense
four-worker layout feasible without inter-substation power wires.

Generate a pool and its public port map:

```bash
uv run python -m benchmarks.autonomous_mall.pool --workers 2 \
  --output worker-pool.txt --port-map worker-pool-ports.json
```

`benchmarks/autonomous_mall/worker_costs.py` reports per-cell, shared and composed physical cost:

```bash
uv run python -m benchmarks.autonomous_mall.worker_costs --output worker-costs.json
```

Measured on Factorio 2.1.28 with the committed layout:

| Pool | Workers | Entities | Wires | Relays | Compose adapters | Footprint (tiles) | Area (tiles²) | Build (s) |
| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: |
| `build_worker_pool` | 1 | 938 | 1,075 | 407 | 10 | 97.4 × 91.9 | 8,951.06 | 25.150 |
| `build_worker_pool` | 2 | 1,899 | 2,184 | 873 | 19 | 156.9 × 95.4 | 14,968.26 | 52.509 |
| `build_worker_pool` | 4 | 3,894 | 4,471 | 1,867 | 39 | 160.4 × 154.4 | 24,765.76 | 170.596 |

Per cell: 629 entities, 795 wires, 256 relays, 357 implementation combinators (260 functional,
97 phase-alignment), 16 port-marker entities, period 14 and 14.544 s compile. Output phases
(ticks): accepted 4, demand 9, enable 6, feeder_enable 10, ready 6, recipe 16, remaining_work 4,
report_recipe 0. Device per cell: 11 arithmetic conditioning combinators, 12 constant/port-marker
combinators, one assembling machine, two bulk inserters, one requester and one passive provider
chest (28 entities, 25 wires). Shared components, measured separately per worker count
(entities / wires / implementation combinators):

| Workers | Dispatcher | Reporters | Bus |
| ---: | --- | --- | --- |
| 1 | 50 / 53 / 32 | 9 / 8 / 4 | 16 / 20 / 10 |
| 2 | 66 / 72 / 47 | 18 / 16 / 8 | 35 / 44 / 25 |
| 4 | 121 / 132 / 92 | 40 / 36 / 16 | 64 / 81 / 48 |

The corrected cost baseline separates the measured categories below. Worker logic and the
shared modules are implementation combinators; timing alignment counts combinational phase
alignment nodes; signal adaptation counts compose adapters, module/device port markers and
device conditioning combinators; routing counts circuit relays and wires, split into module
and inter-module wiring. These are measured on the produced layouts; the pool totals also
include opaque device hardware, power/logistics infrastructure and other pool-added entities.

| Cost category | 1 worker | 2 workers | 4 workers |
| --- | ---: | ---: | ---: |
| Worker functional logic (combinators) | 260 | 520 | 1,040 |
| Dispatch functional logic (combinators) | 19 | 24 | 35 |
| Completion reporting functional logic (combinators) | 10 | 21 | 37 |
| Timing alignment (combinators) | 114 | 229 | 472 |
| Signal adaptation: compose / port markers / device conditioning | 10 / 51 / 11 | 19 / 90 / 22 | 39 / 168 / 44 |
| Routing: module relays + inter-module relays | 263 + 144 | 518 + 355 | 1,038 + 829 |
| Routing: module wires + inter-module wires | 902 + 173 | 1,773 + 411 | 3,530 + 941 |
| Assembler device hardware + stock reader | 5 + 1 | 10 + 1 | 20 + 1 |
| Pool infrastructure hardware | 50 | 91 | 174 |

Entity, wire, relay and combinator counts are deterministic for the committed layout; the
build and compile seconds above are sample wall times.

These are the current Milestone L baseline costs after the scalar-select lane-isolation
correctness fix; that fix increases worker-cell timing and relay overhead. No footprint, routing,
transport or throughput optimization has been applied for Milestone N.

The real-engine production acceptance is:

```bash
uv run pytest -m acceptance tests/in_game/test_autonomous_workers.py -v
```

It drives the lean five-fast-splitter reference through five offer rounds over two real workers,
40 logistic robots, requester/passive-provider chests, storage and real assembling machines. The
measured run executes exactly the reference crafts (`copper-cable` 113, `iron-gear-wheel` 60,
`electronic-circuit` 75, `transport-belt` 10, `splitter` 5, `fast-splitter` 5), ends with five
fast splitters and one cable in public stock, leaves no machine, requester, provider or inserter
inventory unaccounted for, and produces no per-assignment overshoot. The test repeats the run in
an independent fresh world, compares the public trace prefix and final result, and runs a surplus
stock trial that stops at target. The offline audit anchors every native finish in the machine
probe, attributes it to the accepted job, checks unique receipts, early release and unassigned
completions, and compares each finish with the public Event, the per-worker cumulative total and
the shared total at the measured completion-path offsets (one worker 6/8/8, two 8/8/10, four
10/8/12 ticks). Cleanup does not request missing old ingredients: once no complete old craft can
start and the feeder hand is empty, the worker clears the machine recipe and Factorio moves the
partial residual to the provider, after which the new recipe is latched. The feeder hand is
counted in the remaining-need setpoint. The same acceptance file re-executes the real
production controller and worker-feedback observations through a direct compiled dispatcher
fixture and compares every defined output with a fresh simulator tick by tick.

Worker capacity is measured separately by
`tests/in_game/test_worker_pool.py` (single worker batches 1, 2 and 10, recipe switch and rearm;
two workers overlap and reuse an idle slot while the first is stalled; four workers capture four
jobs before the first finishes, and the last accepted short job completes before the first long
job) and
`tests/in_game/test_worker_cadence.py` (a continuously supplied machine versus worker control,
comparing interior completion intervals and zero-progress gaps; its gear control explains the
48-tick cadence, and a bulk-inserter-fed copper-cable control has no interior zero-progress gap).
`tests/in_game/test_worker_corrections.py` adds blocked-output and partial-stack recipe switches,
same-recipe blocked output, lossless evacuation of a partial old-recipe stack, the device-level
recipe-clear/provider-delivery test, a late requester delivery after request clearing, and the
v5 feeder-hand probe. Its two-worker adversarial liveness run leaves a partial multi-ingredient
stack with no gear available and then offers feasible gear jobs; both workers clear their
residual without any cleanup ingredient demand and complete the gear round. The exact per-craft
ingredient latch, machine-contents and feeder-hand subtraction, clear-recipe cleanup, progress
assumptions and `each + 0` remaining-count sum are documented in
[the worker contract](../docs/worker-contract.md).

## Autonomous mall controller

The M controller is compiled by the ordinary Level/state pipeline and composed with the L worker
pool and one shared powered recipe-reader assembler. Its contract is
[the autonomous controller contract](../docs/autonomous-controller.md). The generator composes a
rigid pool module, a compiled controller module, a reader device, explicit power and logistic
coverage, and reach-safe inter-module wiring; no offer sequence, target, stock or case constant is
embedded in the hardware.

Generate a composed blueprint and its port map:

```bash
uv run python -m benchmarks.autonomous_mall.closed_loop --workers 2 \
  --output mall-closed-loop.txt --port-map mall-closed-loop-ports.json
```

The generator is deterministic for the committed compiler, pool and metadata. Controller and
composed builds are Python/layout work measured in minutes, not in-game actions. The independent
closed-loop audit is in `benchmarks/autonomous_mall/closed_loop_production.py`; engine acceptance
is in `tests/in_game/test_autonomous_mall.py`, with metadata, reference-policy and audit-mutation
tests in `tests/benchmarks/autonomous_mall/`.

### Controller, reader and composition costs

Measured on the committed implementation. The controller has the same measured cost for one,
two and four workers; worker count enters as an input-bound constant.

| Component | Entities | Implementation combinators | Relays | Wires | Notes |
| --- | ---: | ---: | ---: | ---: | --- |
| Controller | 2,269 | 688 (505 functional, 183 timing alignment) | 1,558 | 2,907 | 711 circuit entities = 688 implementation combinators + 23 port markers; 31 non-marker constant-combinator sources, 18 FreezeReg registers, period 15 |
| Recipe reader | 25 | 10 conditioning | 0 | 23 | 10 port markers, 1 assembler, 2 bulk inserters, 2 chests |

The 31 controller constant-combinator sources encode the catalogue item/recipe ranks, product
yields, raw/supported masks, mode constants and fixed accounting lanes. Controller compilation is
about 73 s per worker count on the measured machine; this is informational Python/layout time.

| Closed loop | Entities | Wires | Relays | Substations | Energy interfaces | Roboports | Logistic chests | Footprint (tiles) | Area (tiles²) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| 1 worker | 3,434 | 4,146 | 2,092 | 66 | 49 | 6 | 5 | 118.5 × 175.9 | 20,844.15 |
| 2 workers | 4,407 | 5,262 | 2,565 | 91 | 67 | 8 | 8 | 159.0 × 179.4 | 28,524.60 |
| 4 workers | 6,405 | 7,555 | 3,565 | 136 | 98 | 10 | 14 | 164.2 × 238.4 | 39,145.28 |

Composed totals include the L worker pool, controller, shared reader, inter-module wiring and
power/logistics infrastructure. Each composition was checked for serialized collision and
wire-reach structure, red/green connectivity, complete substation coverage of every non-power
entity, an in-range energy source for every substation, roboport coverage of every logistic chest
and a connected roboport network. Inter-module wiring adds relay constant combinators; the
generator therefore runs a power pass after that wiring as well as before it, so the relays are
powered rather than only the module hardware.

The real-engine acceptance includes the exact lean five-fast-splitter reference, surplus stock,
changed input, reused worker slots, zero and already-met targets, post-settlement target change,
raw-shortage blocking with controlled stock restoration, unsupported-target fault recovery, a full
four-worker first-window capture, controller-input replay through a fresh standalone controller
module, multi-cycle settled/blocked/fault stability with target reactivation, and every independent
conservation/protocol/policy check described in the controller contract.
`tests/in_game/test_autonomous_mall.py` is the permanent acceptance entry point.

### Production timing and scheduling history

Measured on the final two- and four-worker compositions in real Factorio 2.1.28 worlds. Elapsed
ticks span the recorded trace; worker occupation is the sum of each assignment's
`ready - accepted` interval divided by `workers × elapsed_ticks` and therefore includes
inter-assignment cleanup and idle time. Zero and already-met targets settle without dispatch.
Zero, already-met, target-change, restoration and fault rows include the multi-cycle settled
stability observation tail.

| Workload | Workers | Offers | Assigned crafts | Elapsed ticks | Peak concurrent | Worker occupation |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Lean five fast splitters | 2 | 6 | 268 | 26,652 | 2 | 54.8% |
| Surplus stock | 2 | 6 | 268 | 26,607 | 2 | 54.4% |
| Changed input | 2 | 7 | 50 | 13,932 | 2 | 36.1% |
| Worker-slot reuse | 2 | 3 | 102 | 6,612 | 2 | 66.3% |
| Zero target | 2 | 0 | 0 | 160 | 0 | 0.0% |
| Already-met target | 2 | 0 | 0 | 160 | 0 | 0.0% |
| Target change after settlement | 2 | 8 | 54 | 16,675 | 2 | 34.2% |
| Raw shortage and restoration | 2 | 9 | 54 | 19,600 | 2 | 30.1% |
| Target stability: met → zero → cable | 2 | 1 | 3 | 3,925 | 1 | 12.2% |
| Fault recovery | 2 | 6 | 268 | 27,235 | 2 | 53.6% |
| Four-worker changed input | 4 | 7 | 50 | 17,997 | 4 | 24.6% |

The measured lean and four-worker scheduling histories (window snapshot tick; offer payload;
receipt tick/worker) are:

| Case | Snapshot | Offers | Receipts |
| --- | ---: | --- | --- |
| Lean, 2 workers | 536 | cable × 113, gear × 60 | cable 579/w0, gear 817/w1 |
| Lean | 9,041 | circuit × 75, belt × 10 | circuit 9,077/w0, belt 9,315/w1 |
| Lean | 18,836 | splitter × 5 | splitter 18,877/w0 |
| Lean | 22,796 | fast-splitter × 5 | fast-splitter 22,839/w0 |
| Four workers | 536 | cable × 21, gear × 10, circuit × 1, belt × 2 | cable 579/w0, gear 817/w1, circuit 1,069/w2, belt 1,335/w3 |
| Four workers | 5,471 | circuit × 14 | circuit 5,521/w0 |
| Four workers | 9,386 | splitter × 1 | splitter 9,427/w0 |
| Four workers | 15,491 | fast-splitter × 1 | fast-splitter 15,531/w0 |

The four-worker first window captures all four workers before the short circuit and belt jobs
finish. The two-worker target-change case issues `gear × 1` from the initial window
(snapshot 596, receipt 635/w0), then after the target changes at tick 2,800 it replans to
`fast-splitter × 1` with windows at 3,326, 7,346, 11,786 and 14,501. These are measured
histories, not hard-coded gameplay contracts; the acceptance tests assert the reference policy
windows and the structural/conservation invariants. The target-stability case settles initially
with an already-met target, passes through a zero-target settled phase, then reactivates to
`copper-cable × 3` (window snapshot 1,736, receipt 1,783/w0) and settles again.
