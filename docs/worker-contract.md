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
logistic-stock visibility.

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
| `working` | in | Assembler working Level |
| `remaining_count` | in | Scalar sum of the open remaining-work recipe vector |
| `accepted` | out | Held receipt for exactly one capture |
| `ready` | out | Slot safely accepts a new job |
| `recipe` | out | Normalized one-hot recipe identity for the assembler and reporter |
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
contents = ingredients_readback - per_craft
demand   = (per_craft * remaining_count - contents).positive()
```

The feeder is enabled only while `demand` is positive. Material already in the machine counts
against the remaining batch, so the controller does not request surplus after the batch and
does not pull extra requester material into the machine once the machine already covers the
remaining work. A one-craft window preserved cadence for a stocked machine but measured poorly
against slow logistic delivery; tiered windows still left hidden residual ingredients in the
machine at batch boundaries. The contents-aware exact remaining-need setpoint removes that
residual in the measured two-worker runs while preserving cadence, so no further metering was
added.

The assembler device is configured with separate machine and feeder enables. The machine
remains enabled through a finite quiet drain so no craft is left paused mid-cycle. Measured
Factorio 2.1.28 behavior is that disabling a craft freezes progress and leaves the recipe in
place; re-enabling finishes that old craft even after the recipe signal has changed, and
switching a recipe with residual input inventory silently discards those ingredients. The
worker therefore keeps the old recipe identity until the machine is quiescent (no remaining
work, no working signal and a full quiet interval) and the contents-aware setpoint has kept
residual ingredients at zero before rearming. A late finish is reported under the old identity
and counted as an accepted overshoot, never retagged as the next recipe. The drain interval is
a finite settling deadline (default eight state steps), not a wait for provider chests or
network visibility.

## Module boundaries and limits

`build_completion_reporters` and `build_completion_bus` are Event-only modules. The worker cell
and dispatcher are periodic Level-only modules. This separation is deliberate: the current
physical Event lowerer supports Event state, periodic state and explicit crossings, but not
mixing periodic state operations with Event-triggered state inside one module. Open-vector
Level ports carry `recipe`, `completed` and the additive Event payloads between separately
compiled modules; scalar ports use explicit lane mapping in the pool composer.

Supported scope: deterministic item-only recipes, normal quality, integral quantities,
multiple ingredients, multi-unit yields and positive craft counts. Recipe craft counts and
accumulated totals must remain in Factorio's signed 32-bit circuit range; the worker does not
add saturating overflow arithmetic. Fluids, quality, cancellation, recovery from external
edits, speculative next-job requests and per-worker lookahead are outside L. The worker has one
active assignment and reuses only already-buffered material from that assignment.

Completion reporting and the scalar remaining-count adapter have different physical phases.
After the final native finish, the requester demand and feeder enable can therefore remain
asserted for a few ticks while the counted completion returns to the cell. This window is
bounded by the reporting pipeline; it moved no material and created no extra crafts in the
measured lean and surplus trials.

## Status and evidence

L owns the physical execution and its acceptance tests. M compiles the controller and its
product-yield ROM; N optimizes footprint, routing, transport and throughput. The pool
generator, port map and physical cost report are in `benchmarks/autonomous_mall/`; the
production acceptance is in `tests/in_game/test_autonomous_workers.py`.
