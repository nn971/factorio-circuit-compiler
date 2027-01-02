# Autonomous mall controller contract (Milestone M)

The autonomous mall controller is ordinary circuit source compiled by the existing Level/state
pipeline. It owns catalogue metadata, demand expansion, dispatch policy and settlement; it does
not add a controller FSM, ROM, queue or scheduling primitive to lowering or synthesis. Work
execution remains the L worker-pool contract in [worker-contract.md](worker-contract.md).

The physical composition is a rigid L worker pool, one compiled controller module and one shared
powered recipe-reader `AssemblerDevice`, joined through their existing Level ports. The composer
adds only wiring, public markers, power and logistic coverage; no offer sequence, target, stock
or case constant is embedded in generated hardware.

## Controller interface

`build_mall_controller(metadata, worker_count, ...)` exposes these Level ports:

| Direction | Port | Shape | Meaning |
| --- | --- | --- | --- |
| Input | `target` | vector | requested item counts |
| Input | `enable` | scalar | nonzero allows planning and dispatch |
| Input | `stock` | vector | public logistic stock (storage, requester and provider chests) |
| Input | `finished_total` | vector | cumulative completed crafts by recipe from the pool |
| Input | `ingredients` | vector | per-craft ingredient vector read from the shared reader |
| Input | `accepted` | scalar | whole-pool accepted-job count |
| Input | `available` | scalar | ready worker count |
| Input | `robots` | vector | logistic robot statistics (`signal-A` available, `signal-B` total) |
| Output | `request`, `valid` | scalar | four-phase sender request/valid |
| Output | `offer` | vector | exactly one recipe signal with a positive craft count |
| Output | `reader_recipe` | vector | one recipe selector for the shared reader |
| Output | `settled`, `blocked`, `fault` | scalar | status flags |
| Output | `phase` | vector | current mode code (one virtual lane) |
| Output | `pending_offer`, `budget`, `planned` | vector | dispatch-window accounting |
| Output | `accepted_crafts`, `actual_crafts`, `shortage` | vector | window and planning evidence |
| Output | `blocked_reason` | scalar | 0 normal, 1 raw shortage blocked, 2 blocked without a recorded raw shortage |

The pool observation ports `accepted`, `available`, `finished*`, `stock` and `robots` are the
only execution observations the controller consumes. The composed test harness additionally
taps controller input nets for an independent replay; those taps are not part of the control
algorithm and are not generated as controller ports.

## Catalogue ROM and metadata

`build_catalogue_metadata` validates the single-output recipe DAG and derives dense
prerequisite-first recipe ranks, item ranks, recipe yields, raw masks and supported-item masks.
The hardware ROM is a set of constant-combinator vectors:

- `recipe_to_rank` and `item_to_rank` resolve a dense rank to its recipe or item lane;
- `recipe_yield` is the product-yield ROM used by demand expansion;
- `raw_mask` bounds raw material and `supported_mask` rejects unsupported targets.

Ranks are prerequisite-first, with deterministic tie-breaking by depth and recipe name. The
metadata also computes a safe `max_target_count` bound for signed 32-bit demand arithmetic.
Invalid recipes, ambiguous producers, cycles, non-integral quantities and out-of-range bounds
are rejected before any hardware is generated.

## Planning

At the start of a window the controller snapshots `stock`, `target` and `finished_total`. It then
walks recipe ranks in reverse (finished products to raw inputs). For each rank it reads the
reader's per-craft ingredient vector, computes the whole-vector deficit after current stock and
already-planned production, rounds the craft count up, adds the recipe count to `planned`, and
adds the recipe's ingredient demand. The final raw shortage is the positive part of raw demand
minus raw stock. The plan uses whole vectors and per-craft rounding; it does not spend future
produced items until they are in public stock.

Planning reads the shared reader one recipe at a time. `PLAN_WAIT` and `PLAN_READ` allow the
assembler recipe command and ingredient readback to settle before the vector is consumed.

## Dispatch and handshake

The dispatcher walks recipe ranks forward and may issue multiple offers from one settled
window. For each recipe it combines:

- the remaining unissued planned count;
- the maximum batch cap;
- the current planning budget divided by each per-craft ingredient.

The resulting bound is issued as one offer vector with capping and missing-ingredient gates. A
job is only offered when the snapshot budget covers a complete craft set, so partial
ingredient offers cannot reach the worker. `D_PRESENT` establishes the offer payload at least
one tick before `D_REQUEST`; `D_REQUEST` holds the payload and request/valid until the pool
accepts it. The accepted receipt updates the window's accepted craft count and subtracts the
issued ingredients and recipe count from the window accounting. `D_RELEASE` and `D_DRAIN`
separate receipt release from the later settled snapshot so the next window cannot race a
completed-job return.

The controller rejects zero, empty, multi-recipe and non-positive offers before they reach the
worker. It holds the payload and request/valid until the pool presents a receipt and never starts
a second job for an unacknowledged offer. Consequently an ambiguous or lost acceptance stalls the
sender rather than risking duplicate work; the compiled controller has no self-timeout watchdog
for that condition (see Limits).

## Settlement

A window settles only when all of the following hold for the configured settle window:

- `accepted` and every worker's occupancy are zero;
- all workers are available;
- logistic robots are present and idle;
- stock, finished total and target observations are unchanged;
- accepted window crafts equal completed crafts since the window started.

`settled` is raised only when the plan reports no missing work and no raw shortage. Entering the
settled state directly from idle also captures the target and stock snapshot with that state, so
an already-met target, or an empty target with non-empty stock, does not look like a fresh input
change on the next state period. The settled flag therefore stays continuous across state periods
until the target or stock actually changes; a real target change still invalidates the snapshot
and reactivates planning, or retires to idle when the new target is empty. If the plan has raw
shortage or the window drains against an unmet target, `blocked` is raised and `shortage` retains
the raw deficit. `shortage` is cleared at the start of the next plan. When a
plan has raw shortage but still has work, the controller may execute the feasible prefix and
then reports blocked at drain. A later snapshot change (for example stock restoration or a
target change) starts a new plan; invalid inputs enter `fault` and recover only after the
input vectors become valid and the window is ready again.

## State machine and timing

All modes share one virtual mode lane and are decoded by equality comparisons in logic. The
compiled controller has a uniform state period of 15 ticks. Modes are:

`IDLE`, `PLAN_SELECT`, `PLAN_WAIT`, `PLAN_READ`, `PLAN_APPLY`, `PLAN_DONE`,
`D_SELECT`, `D_WAIT`, `D_READ`, `D_DECIDE`, `D_PRESENT`, `D_REQUEST`, `D_RELEASE`, `D_DRAIN`,
`WAIT_MET`, `WAIT_BLOCKED`, `FAULT`.

The mode code is selected deterministically by the transition equations, not by a bit-packed
state counter. The controller has 18 logical FreezeReg registers: mode, rank, pending, timer,
planning snapshot/target, demand, planned, budget, unissued, accepted window, shortage, three
settlement observations, completion offset, craft count and batch value. Scalar values use
explicit lanes or whole-vector `each+0` reductions where a vector total is required.

## Independent audit

The acceptance harness in `benchmarks/autonomous_mall/closed_loop_production.py` does not trust
the controller's status outputs for conservation. It:

1. validates the four-phase offer protocol, payload stability, request/valid hold and receipt
   matching for every offer;
2. anchors every native assembler completion in a final-capable machine probe and reconciles
   accepted, assigned and completed crafts per worker;
3. reconstructs final inventory from public stock plus worker machine, requester and inserter
   probes and compares it with the expected recipe balance;
4. derives settled snapshots from public observations and compares the complete offer sequence
   with the independent forward-rank reference policy;
5. replays the real controller input nets through a fresh standalone controller module and
   compares every defined controller output tick by tick with both the closed-loop trace and a
   fresh `PhysicalSimulator`.

Engine acceptance is in `tests/in_game/test_autonomous_mall.py`. It covers the lean five-fast-
splitter reference, surplus stock, changed input, reused worker slots while a long job runs,
zero and already-met targets, an intermediate target changed after settlement, a met → zero →
reactivated target sequence, multi-cycle settled/blocked/fault status stability, controller replay
and a four-worker run that captures a full first window concurrently. The test also validates
the composed layout's collision and wire-reach structure, public connectivity, power coverage,
substation sources, logistic chest coverage and roboport connectivity. Python-level metadata,
policy and audit mutation tests are in `tests/benchmarks/autonomous_mall/`.

## Limits

M is deterministic item-only normal-quality control over one canonical recipe per product. It
does not support fluids, quality, cancellation, externally edited stock during an active window,
speculative next-job planning, per-worker lookahead, variable clock rates or multiple shared
readers. The compiled controller has no receipt-timeout watchdog: a lost acceptance stalls
dispatch instead of blind-retrying, and no self-timeout fault is generated for that case. The target and stock vectors and accumulated crafts must stay in Factorio's signed
32-bit circuit range; the hardware does not add saturating overflow arithmetic. Input vectors
outside the supported bounded domain raise `fault` instead of clipping. The controller uses the
real L worker lifecycle and its clean-machine fast path; stale residual material is still
evacuated by the worker contract, and M does not optimize footprint, routing, transport or
throughput beyond the generated composition.
