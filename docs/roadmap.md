# Compiler roadmap

The compiler and reusable circuit components are the deliverables. Applications such as
the autonomous mall supply integration tests. Keep recipe selection, inventory targets
and economic policy in the application.

## Current work

| Milestone | Status | Evidence and next decision |
| --- | --- | --- |
| J1–J2 · Physical stepping and device feedback | Complete | [Simulation contract](devices.md#closed-loop-simulation) and [compiled device tests](../tests/integration/test_device_feedback.py) |
| J3 · In-game device validation | Complete | [In-game testing](in-game-testing.md) and [J3 device tests](../tests/in_game/test_j3_device.py): real-engine calibration, held-out delayed-enable validation, disabled control, and recorder replay. |
| K1 · Arbitration and held grants | Complete | [Four-phase protocol](grant-protocol.md) and [grant tests](../tests/integration/test_grant_protocol.py) |
| K2 · Packet capture | Complete | [Independent field timing](grant-protocol.md#capturing-a-packet) and [packet tests](../tests/integration/test_packet_capture.py) |
| K3 · Periodic state cost | Complete | [Snapshot timing](temporal-alignment.md#periodic-vector-writes) and [component measurements](../benchmarks/README.md#packet-capture) |
| K4 · Repeated recipients | Complete | [Connected addressed array](../benchmarks/README.md#connected-recipients) and [physical protocol tests](../tests/integration/test_packet_array.py). |
| L · Autonomous workers | Complete | [Worker contract](worker-contract.md), [pool generator and cost report](../benchmarks/README.md#autonomous-workers), and [production acceptance](../tests/in_game/test_autonomous_workers.py): one-, two- and four-worker physical pools, real robots, lossless clear-recipe cleanup and feeder-hand readback, independent completion audit, exact lean five-fast-splitter run, surplus trial, cadence controls, late-delivery/trash and adversarial cleanup-liveness regressions, and real controller-input dispatcher replay. |
| M · Controller and product-yield ROM | Complete | [Controller contract](autonomous-controller.md), [closed-loop generator and cost report](../benchmarks/README.md#autonomous-mall-controller), and [closed-loop acceptance](../tests/in_game/test_autonomous_mall.py): compiled catalogue/product-yield ROM, reverse-rank planning, bounded dispatch, settled windows, real two- and four-worker closed-loop runs, independent conservation/policy audits and controller replay. |
| N · Mall optimization | Planned | Optimize footprint, routing, transport and throughput for the tileable worker pool. |
| H · Further physical optimization | Optional | Reopen when a measured workload justifies the work. |

### J3 acceptance

Complete. The unattended Factorio 2.1.28 suite records the request, working signal,
completion pulse, provider dock and five READ outputs by tick for the controlled iron-gear
trial. Measured calibration readings are frozen in `tests/in_game/j3_measured_timing.json`;
the model in `tests/in_game/j3_model.py` predicts the held-out 17-tick delayed-enable trial
without refitting, and the disabled control leaves both plates untouched. Dock rows replay
through a fresh Python recorder. See [in-game testing](in-game-testing.md) for the timing
convention, measured values and reproduction commands.

### Next mall milestones

L fixes the physical execution contract in [worker-contract.md](worker-contract.md). The
[autonomous mall reference](../benchmarks/README.md#autonomous-mall) keeps schedule policy in
Python: the worker pool executes anonymous recipe-craft batches, reports actual completions on
an additive Event bus, meters exact remaining ingredients against machine contents and a held
feeder item, and keeps a trusted reporting recipe through cleanup; a partial old-recipe stack
is evacuated through the provider rather than topped up. M compiles the controller and
product-yield ROM; N optimizes footprint, routing, transport and throughput. Keep those
responsibilities out of lowering, placement and routing.

## Established compiler capabilities

| Milestones | Coverage | Reference |
| --- | --- | --- |
| A–B | Layout reliability corpus and optimizer diagnostics | [Layout benchmarks](../benchmarks/README.md#generic-physical-layout-corpus) and [observability](../benchmarks/README.md#annealer-observability) |
| C | Multilevel placement and routing | [Acceptance criteria](milestone-c-acceptance.md) and [results](milestone-c-results.md) |
| D | Rigid components and public interfaces | [Translation](milestone-d-rigid-translation.md) and [anchored routing](milestone-d3-anchored-interface-routing.md) |
| E | Physical composition of oracle providers | [Provider contracts](provider-composition.md) |
| F | External devices | [Device library](devices.md) and [train stops](train-stop-interface.md) |
| G | Seeded differential tests and shrinking | [Coverage and limits](milestone-g-differential-testing.md) |
| I | Independent verification of ordinary blueprints | [Structure, wiring, geometry and opaque devices](blueprint-verification.md) |

Milestone C was accepted at 65.12% Snake occupancy. The optional strict benchmark still
tests for greater than 80%. Keep feasible routing, exact geometry and fixed anchors
throughout any future density work. Blueprint books remain outside the ordinary
blueprint verifier's scope.

## Application follow-ups

Use the [autonomous market](autonomous-market.md) as a reference for recursive demand.
Recover the deterministic scheduling model separately from old compiler experiments.
Test reservations and promised production against delayed stock visibility before adding
batching or quality policy. Evaluate indexed vector lookup and scheduling helpers against
existing operations and give shared abstractions independent tests.

See the [documentation map](README.md) for current contracts and the
[previous roadmap](https://github.com/nn971/factorio-circuit-compiler/blob/2bb4645bfcb58bed5d0deec701b6a712b18b946d/docs/roadmap.md)
for detailed milestone history and earlier acceptance runs.
