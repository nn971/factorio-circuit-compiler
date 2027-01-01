# Documentation map

The repository keeps permanent documentation for current contracts and current implementation boundaries. Milestone diaries, branch handoffs, completed plans, and benchmark experiment logs belong in Git/PR history.

## Core source of truth

- [data-contract.md](data-contract.md) — logical Level/Event/clock/state semantics.
- [compiler-pipeline.md](compiler-pipeline.md) — compiler stages and ownership boundaries.
- [factorio-2-circuit-mechanics.md](factorio-2-circuit-mechanics.md) — verified Factorio 2.x mechanics that constrain architecture.
- [roadmap.md](roadmap.md) — current forward-looking engineering milestones and acceptance criteria.

Read the contract documents before changing semantics, lowering, or target-specific architecture; use the roadmap to coordinate future implementation work without turning temporary tuning notes into permanent contracts.

## Current subsystem references

- [Independent blueprint verification](blueprint-verification.md) — checks on serialized artifacts.
- [In-game acceptance testing](in-game-testing.md) — unattended Factorio 2.1.28 runner, timing convention, and J3 device evidence.
- [Autonomous worker contract](worker-contract.md) — worker cell, anonymous dispatch, completion Event bus, contents-aware exact remaining-need metering and safe stop/switch limits.
- [Autonomous mall controller](autonomous-controller.md) — compiled catalogue ROM, reverse-rank demand planning, bounded dispatch, settlement, independent audit and limits.
- [External sampling](external-sampling.md) — observation timing for external Level inputs.
- [Device simulation](devices.md#closed-loop-simulation) — physical feedback and replay.
- [Train stop interface](train-stop-interface.md) — station command and status signals.
- [Differential testing](milestone-g-differential-testing.md) — supported cases and reduction.
- [grant-protocol.md](grant-protocol.md) — Level arbitration, request timing, and held grants.
- [devices.md](devices.md) — external-device protocols and supported device abstractions.
- [device-anchoring.md](device-anchoring.md) — typed exact-overlap composition for independently generated devices.
- [component-seam-abi.md](component-seam-abi.md) — constrained rectangular component boundaries and ordered seam composition.
- [oracles.md](oracles.md) — external/non-deterministic oracle interfaces.
- [provider-composition.md](provider-composition.md) — unified rigid oracle-provider composition before final placement/routing.
- [state-cell-mapping.md](state-cell-mapping.md) — physical state-cell realization.
- [technology-mapping.md](technology-mapping.md) — target-aware temporal technology mapping.
- [temporal-alignment.md](temporal-alignment.md) — same-token reuse, fresh observation, and exact transport.
- [level-settling-lowering.md](level-settling-lowering.md) — Level settling/late-placement implementation details.
- [physical-layout.md](physical-layout.md) — physical-layout strategies, invariants, optimization, and acceptance.
- [safe-crossbar-layout.md](safe-crossbar-layout.md) — constructive linear correctness fallback.
- [safe-folded-crossbar-layout.md](safe-folded-crossbar-layout.md) — bounded folded constructive fallback.

## Experimental work

- [experimental-temporal-materialization.md](experimental-temporal-materialization.md) — opt-in phase-free temporal materialization research.
- [experimental-shared-transport.md](experimental-shared-transport.md) — current shared exact-transport/delay-bus contract and validation gate.
- [snake-temporal-optimization.md](snake-temporal-optimization.md) — Snake-specific temporal-hypergraph research context.

Experimental documents do not redefine the core data contract. Production modules must not depend on `factorio_circuit.experimental` merely because an experiment is documented here.

## Application notes

- [autonomous-market.md](autonomous-market.md) — autonomous-market controller/application notes.

Benchmark-specific operating instructions and accepted measurements belong with the benchmark itself, especially `benchmarks/snake/README.md` and `benchmarks/snake/baselines.json`.
