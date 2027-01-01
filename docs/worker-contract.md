# Autonomous worker contract

Milestone L adds physical production execution to the compiler's reusable library. The
application still owns recipe choice, targets, batching and scheduling policy. The worker
cell, dispatcher, completion reporter and completion bus are ordinary compiled components
under `factorio_circuit.production`.

## Dispatch and accounting

One job is one sparse recipe vector with a single positive lane, `recipe:r = n`, where `n` is
the number of crafts. A zero, empty or negative-only vector is rejected at the worker boundary:
it never produces a capture receipt and never starts a craft.

The four-phase transport is the existing `hold_grant` / `capture_packet` implementation. The
dispatcher exposes anonymous readiness aggregate, receipt aggregate and selection; selection is
internal to transport. A worker holds `accepted` for exactly one capture, lowers local `ready`
while assigned and does not capture a second job while the first is active, even if the sender
holds `valid` through the complete craft. `ready` returns only after the receipt has cleared,
the previous assignment has stopped draining, its reports can no longer be retagged and the
worker state is safe for a recipe change. Readiness is independent of provider emptiness and
logistic-stock visibility. It does not wait for a provider chest to be empty, but it does not
declare a recipe change safe while old ingredients or products physically occupy the machine or
the feeder inserter hand.

The worker never contains a product table and does not receive an ingredient vector. It reads
the per-craft ingredient vector from the configured assembler. The job vector's single lane is
normalized to a one-lane identity with value one using only existing vector operations:

```text
identity = job - (job - 1).positive()
```

Completion reports are built in a separate Event module. On every native finish occurrence the
reporter emits `identity * finished`; the factor is the native count on that occurrence, so a
10-craft assignment reports one recipe lane value per actual craft, never ten per pulse. A
native count greater than one multiplies that occurrence once. Reports are summed through the
compiler's additive Event merge and a lossless accumulator. The shared `finished` Event bus
uses aligned payload/valid ports, and per-worker cumulative totals cross back to the periodic
cells as open Level vectors. Back-to-back and simultaneous finishes remain separate or summed
occurrences as required.

## Worker cell control

`build_worker_cell` exposes:

| Port | Direction | Contract |
| --- | --- | --- |
| `selected` | in | One-hot transport selection |
| `job` | in | Sparse recipe lane carrying the assigned craft count |
| `valid` | in | Stable offer flag held through receipt |
| `completed` | in | Cumulative additive recipe vector from this worker's completion total |
| `ingredients` | in | Current per-craft ingredient vector read from the assembler |
| `feeder_contents` | in | Requester-to-machine inserter held stack (Level vector, HOLD mode) |
| `working` | in | Assembler working Level |
| `remaining_count` | in | Scalar sum of the open remaining-work recipe vector |
| `accepted` | out | Held receipt for exactly one capture |
| `ready` | out | Slot safely accepts a new job |
| `recipe` | out | Machine recipe command; empty while a partial residual is evacuated |
| `report_recipe` | out | Latched one-hot recipe identity used by the completion reporter |
| `enable` | out | Assembler machine enable, low during recipe settling |
| `feeder_enable` | out | Requester-to-machine feeder enable |
| `demand` | out | Exact remaining-need requester setpoint |
| `remaining_work` | out | Open remaining-work recipe vector |

Remaining work is `(job - (completed - baseline)).positive()`. The baseline is captured when
the job is accepted, so the cumulative bus total is never confused with one assignment and
late finishes are counted against the assignment that caused them.

The pool derives `remaining_count` from that open recipe-lane vector with one `each + 0`
arithmetic stage whose output is a fixed scalar lane. Factorio 2.1.28 sums all vector lanes
for that form, which the mechanics tests verify. This scalar is the only cross-module scalar
derivation and it does not require a per-recipe table.

The worker latches the settled per-craft ingredient vector after the recipe-settle interval.
With `read_contents` enabled, the assembler's sanitized `ingredients` readback is the per-craft
recipe vector plus actual machine contents (input, in-craft, output and trash inventories).
The requester setpoint is therefore

```text
machine_contents   = ingredients_readback - per_craft
available_contents = machine_contents + feeder_contents
demand             = (per_craft * remaining_count - available_contents).positive()
```

The feeder is enabled only while `demand` is positive. Material already in the machine or in
the feeder hand counts against the remaining batch, so the controller does not request a
replacement for a held item and does not pull extra requester material into the machine once
the machine already covers the remaining work. A one-craft window preserved cadence for a
stocked machine but measured poorly against slow logistic delivery; tiered windows still left
hidden residual ingredients in the machine at batch boundaries. The contents-aware exact
remaining-need setpoint, extended to count the held feeder item, removes that residual in the
measured runs while preserving cadence.

The assembler device is configured with separate machine and feeder enables. The machine
remains enabled through a finite quiet drain so no craft is left paused mid-cycle. Measured
Factorio 2.1.28 behavior is that disabling a craft freezes progress and leaves the recipe in
place, while re-enabling finishes that old craft even after the recipe signal has changed. A
recipe change or clear does not destroy residual input inventory: Factorio moves the residual
items out of the machine through its output path, and with the output inserter and provider
intact they reach the provider chest. The assembler device test in
`tests/in_game/test_worker_corrections.py` verifies this lossless evacuation.

The worker therefore separates the machine recipe command (`recipe`) from the trusted reporting
identity (`report_recipe`). The reporting identity remains the old recipe until the new per-craft
vector has latched; the machine recipe may be cleared during cleanup. When a different recipe is
offered while the machine still has contents or the feeder hand still holds an item, the worker
enters cleanup:

- the trusted recipe and per-craft vectors remain old, and `report_recipe` stays on the old
  identity;
- the machine remains enabled while any complete old-recipe set or in-progress old craft is
  present. Such a craft may complete as a correctly attributed extra craft of the previous
  assignment;
- a partial old-recipe stack is **not** topped up. Once `working` is low and no complete old set
  can start, and the feeder hand is empty, the worker clears the machine recipe (`recipe` is
  empty). Factorio then moves the residual input material to the output path and provider. This
  cleanup path issues no ingredient demand, so it cannot require another worker to produce a
  missing ingredient;
- the worker waits for the machine ingredients readback and the feeder hand to be empty for two
  consecutive observations, then commands the new recipe, waits the settle interval and latches
  the new per-craft vector. Until that latch it never enables normal demand for the new job.

The feeder-hand observation is required because a circuit-disabled inserter can still drop an
item it already picked up; cleanup waits for that hand to empty so an old ingredient cannot cross
the recipe boundary. A complete old-recipe set may still finish as an extra old craft and is
reported under the old identity. A partial old-recipe stack is evacuated instead, never retagged
and never silently discarded. Finished output products stay in the output path while they drain;
the worker does not latch the next recipe until the machine contents and hand are clean. The
quiet drain interval is a finite settling deadline (default eight state steps, each one worker
clock period), not a wait for provider chests or network visibility.

### Autonomous end-of-assignment evacuation

Cleanup is not coupled to acceptance of a different recipe. After the finite quiet drain, a
worker whose machine still holds residual material (or a held feeder item) clears the recipe on
its own and evacuates the partial stack through the provider path without any new offer. The
recipe-clear step requires the feeder hand to be empty, so an item already picked up cannot cross
the recipe boundary. The trusted reporting identity stays on the old recipe through the clear, the
clean observations and the rearmed interval; no ingredient demand is issued while the recipe is
cleared. With the recipe cleared, the assembler readback is content-only, and the worker reads
that raw vector without subtracting the old per-craft ingredient vector. Two consecutive clean
machine and hand observations are required before the slot re-arms. The cleanup register keeps a
distinct autonomously-cleared value so readiness can return with the recipe command empty; the
next offer, **including an offer for the repeated recipe**, commands the recipe and latches a
fresh per-craft vector only after its clean settle. An idle clean worker still takes the old fast
path: the drain completes with no contents and no held item, the already-latched recipe remains
commanded and the slot re-arms without an extra clear or settle.

The cleanup register encoding is `0` normal, `1` switch cleanup with the old recipe still
commanded, `2` autonomously cleared and awaiting a clean re-latch, and `3` switch evacuation with
the recipe cleared. The latch register carries a pending re-latch across an autonomously cleared
interval but cannot commit while the recipe is cleared.

### Cleanup progress and environmental assumptions

During an active assignment the worker can wait indefinitely for the ingredients its requested
recipe needs. That is ordinary ingredient starvation: the controller, logistic stock or other
workers must eventually supply those ingredients. Cleanup after the assigned crafts complete is
different: it issues no new ingredient demand. Its waits are local physical waits only:

- an old craft already in progress may finish (the worker does not switch recipes mid-craft);
- the feeder hand must be able to drop its held item into the old-recipe machine;
- the recipe clear must be accepted and the game must move residual input to the output path;
- the output path/provider must accept ejected residual material and finished products.

If those local paths are permanently blocked, the worker preserves the material and stays busy
rather than discarding it; that is output/hand capacity blocking, not a cleanup ingredient
dependency. Under those local assumptions, any number of workers may be in cleanup at once:
each worker evacuates its own residual and can rearm without another worker producing a missing
old ingredient. A same-recipe reassignment does not enter cleanup; its residual material counts
as content of the new job, so waiting for new ingredients there is ordinary active-job starvation.
No external inventory edit is used by the cleanup mechanism.

### Finding: cleanup ingredient dependency was a reachable liveness failure

The earlier cleanup policy topped up a partial old-recipe stack with missing ingredients. With
two transport-belt jobs finishing with one residual iron plate each, no gear in stock, and the
next eligible jobs being the gear jobs that could produce that missing ingredient, both workers
could be occupied in cleanup while no worker could accept a gear job. Raw iron was sufficient,
so the production demand was feasible; the workers were blocked solely by cleanup's new
ingredient demand. This was reachable, not merely a starvation of an active job. The current
policy removes that demand: both workers clear their old recipes, return the iron plates to the
provider, and then accept and complete the gear jobs. The two-worker adversarial regression in
`tests/in_game/test_worker_corrections.py` constructs exactly that state, asserts that no gear
exists before the next round, that neither cleanup window requests an ingredient, that both
workers are concurrently in cleanup, and that the round completes with conserved material. The
device-level regression in the same file proves that the recipe clear delivers residual input to
the provider rather than discarding it.

## Module boundaries and limits

`build_completion_reporters` and `build_completion_bus` are Event-only modules. The worker cell
and dispatcher are periodic Level-only modules. This separation is deliberate: the current
physical Event lowerer supports Event state, periodic state and explicit crossings, but not
mixing periodic state operations with Event-triggered state inside one module. Open-vector
Level ports carry `recipe`, `report_recipe`, `completed` and the additive Event payloads between
separately compiled modules; scalar ports use explicit lane mapping in the pool composer.

Supported scope: deterministic item-only recipes, normal quality, integral quantities,
multiple ingredients, multi-unit yields and positive craft counts. Recipe craft counts and
accumulated totals must remain in Factorio's signed 32-bit circuit range; the worker does not
add saturating overflow arithmetic. Fluids, quality, cancellation, recovery from external
edits, speculative next-job requests and per-worker lookahead are outside L. The worker has one
active assignment and reuses only already-buffered material from that assignment.

Completion reporting and the scalar remaining-count adapter have different physical phases.
After the final native finish, the requester demand and feeder enable can therefore remain
asserted for a few ticks while the counted completion returns to the cell. This window is
bounded by the reporting pipeline. Because the feeder hand is counted with the machine contents,
an item already picked up does not cause a replacement request; in the measured lean, surplus
and four-worker runs that window produced no per-assignment overshoot. A complete old-recipe
set that finishes during cleanup is reported under the old identity as an extra of the previous
assignment; a partial old-recipe stack is evacuated to the provider instead of being completed.
The separate `report_recipe` output keeps the reporting identity on the old recipe throughout
recipe clearing and settling, so evacuation cannot retag a completion.

Measured Factorio 2.1.28 completion path offsets from the native finish tick to the public
completion Event, the per-worker cumulative `completed_i`, and the shared `finished_total` are
ticks, not state steps:

| Workers | Event | Local | Shared |
| ---: | ---: | ---: | ---: |
| 1 | 6 | 8 | 8 |
| 2 | 8 | 8 | 10 |
| 4 | 10 | 8 | 12 |

The production audit in `benchmarks/autonomous_mall/production.py` uses exactly these offsets
to check every native craft against all three completion streams. The audit is fail-closed: every
accepted assignment needs a unique owner and receipt edge, a captured recipe/count witness,
evidence of going busy, a receipt release, enough independent native completions and a readiness
return before the next receipt on that worker or the final settlement boundary. It rejects
missing release or readiness witnesses, stuck local or aggregate receipts, premature readiness,
overlapping assignment windows and unresolved final assignments, and keeps partial-trace
diagnostics distinct from success. Capture-ready skew and the aggregate-receipt lag are measured
constants rather than assumptions that a found row proves its own range. The worker cell's
physical state period is fourteen ticks after the cleanup-state changes; the phase-sensitive
worker regressions sweep every phase of that period. Measured cell, device and pool costs,
separated into functional logic, timing alignment, signal adaptation, dispatch, completion
reporting and routing overhead, are in
[the worker benchmark](../benchmarks/README.md#autonomous-workers).

## Status and evidence

L owns the physical execution and its acceptance tests: one-, two- and four-worker pools, the
lossless clear-recipe cleanup and recipe-latch rules, held feeder-hand readback, independent
completion auditing, blocked-output and adversarial all-worker cleanup-liveness recovery,
late-delivery/trash handling, cadence controls, the guarded slot-reuse sender and real
controller/worker-feedback replay through the compiled dispatcher. M compiles the controller and
its product-yield ROM on this contract; see
[the controller contract](autonomous-controller.md). N optimizes footprint, routing, transport
and throughput. The pool generator, port map and categorized physical cost report are in
`benchmarks/autonomous_mall/`; the worker production acceptance is in
`tests/in_game/test_autonomous_workers.py`, the closed-loop controller acceptance is in
`tests/in_game/test_autonomous_mall.py`, and pool, correction, cadence and device coverage are in
the rest of `tests/in_game/` and `tests/benchmarks/autonomous_mall/`.
