"""End-to-end autonomous worker production acceptance (real robots and assemblers)."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from benchmarks.autonomous_mall.assembly import BlueprintBuilder, compiled_module
from benchmarks.autonomous_mall.fast_splitter import CATALOG
from benchmarks.autonomous_mall.pool import WorkerPoolBlueprint, build_worker_pool
from benchmarks.autonomous_mall.production import (
    DEFAULT_MAX_BATCH_CRAFTS,
    LEAN_STOCK,
    ROBOT_COUNT,
    SURPLUS_STOCK,
    ProductionAnalysis,
    ProductionDiscovery,
    analyze_production,
    audit_decisions,
    discover_production_plan,
    pool_ports_by_name,
    run_production,
)
from benchmarks.autonomous_mall.scheduler import DeterministicMallScheduler
from factorio_circuit import SignalId, compile_circuit
from factorio_circuit.devices._blueprint import encode_blueprint
from factorio_circuit.production import build_worker_dispatcher
from factorio_circuit.simulate.physical import PhysicalSimulator
from tools.factorio_test.archive import EngineEnvironment
from tools.factorio_test.blueprints import make_fixture
from tools.factorio_test.compare import normalized_trace, observed_port_map, scalar_value
from tools.factorio_test.launcher import RunOutcome, new_run_id, run_fixture

pytestmark = pytest.mark.acceptance

REFERENCE_CRAFTS = {
    "copper-cable": 113,
    "electronic-circuit": 75,
    "iron-gear-wheel": 60,
    "transport-belt": 10,
    "splitter": 5,
    "fast-splitter": 5,
}
MAX_ROWS = 60_000


@dataclass(frozen=True, slots=True)
class ProductionEvidence:
    pool: WorkerPoolBlueprint
    discovery: ProductionDiscovery
    second: RunOutcome
    surplus: RunOutcome
    lean: ProductionAnalysis
    second_analysis: ProductionAnalysis
    surplus_analysis: ProductionAnalysis


@pytest.fixture(scope="session")
def production_evidence(engine: EngineEnvironment) -> ProductionEvidence:
    pool = build_worker_pool(2)
    discovery = discover_production_plan(
        engine,
        pool,
        initial_stock=LEAN_STOCK,
        robots=ROBOT_COUNT,
        max_batch_crafts=DEFAULT_MAX_BATCH_CRAFTS,
        max_rows=MAX_ROWS,
    )
    second = run_production(
        engine,
        pool,
        rounds=discovery.rounds,
        initial_stock=LEAN_STOCK,
        robots=ROBOT_COUNT,
        record_rows=MAX_ROWS,
    )
    surplus = run_production(
        engine,
        pool,
        rounds=discovery.rounds,
        initial_stock=SURPLUS_STOCK,
        robots=ROBOT_COUNT,
        record_rows=MAX_ROWS,
        case="autonomous_mall_production_surplus",
    )
    lean = analyze_production(
        discovery.final.artifacts,
        discovery.rounds,
        initial_stock=LEAN_STOCK,
        pool=pool,
    )
    second_analysis = analyze_production(
        second.artifacts,
        discovery.rounds,
        initial_stock=LEAN_STOCK,
        pool=pool,
    )
    surplus_analysis = analyze_production(
        surplus.artifacts,
        discovery.rounds,
        initial_stock=SURPLUS_STOCK,
        pool=pool,
    )
    scheduler = DeterministicMallScheduler(
        CATALOG,
        worker_count=2,
        max_batch_crafts=DEFAULT_MAX_BATCH_CRAFTS,
    )
    audit_decisions(lean, scheduler=scheduler, initial_stock=LEAN_STOCK)
    audit_decisions(second_analysis, scheduler=scheduler, initial_stock=LEAN_STOCK)
    return ProductionEvidence(
        pool=pool,
        discovery=discovery,
        second=second,
        surplus=surplus,
        lean=lean,
        second_analysis=second_analysis,
        surplus_analysis=surplus_analysis,
    )


def test_five_fast_splitters_from_lean_stock(production_evidence: ProductionEvidence) -> None:
    lean = production_evidence.lean
    assert lean.missing_target == 0, f"lean target shortfall: {lean.final_public_stock}"
    assert lean.final_target_count >= 5
    assert lean.actual_crafts == REFERENCE_CRAFTS
    assert lean.accepted_crafts == REFERENCE_CRAFTS
    assert dict(lean.reconciliation) == {}
    assert lean.robots_total == ROBOT_COUNT
    assert lean.robots_available == ROBOT_COUNT
    assert lean.peak_concurrent_workers == 2
    assert all(not extra for extra in lean.per_assignment_extra)
    assert all(
        isinstance(meta, dict) and meta.get("trash_not_requested") is True
        for meta in lean.final_requester_trash
    )
    # The declared lean stock leaves five target items and the reference spare cable.
    assert lean.final_public_stock.get("fast-splitter") == 5
    assert lean.final_public_stock.get("copper-cable") == 1
    assert {item: count for item, count in lean.final_public_stock.items() if count} == {
        "fast-splitter": 5,
        "copper-cable": 1,
    }


def test_production_run_is_repeatable_across_independent_fresh_worlds(
    production_evidence: ProductionEvidence,
) -> None:
    first = production_evidence.discovery.final.artifacts.trace
    second = production_evidence.second.artifacts.trace
    assert normalized_trace(first) == normalized_trace(second)
    assert production_evidence.second_analysis.actual_crafts == REFERENCE_CRAFTS
    assert dict(production_evidence.second_analysis.reconciliation) == {}


def test_surplus_stock_trial_stops_at_target_and_reconciles(
    production_evidence: ProductionEvidence,
) -> None:
    surplus = production_evidence.surplus_analysis
    assert surplus.missing_target == 0
    assert surplus.final_target_count >= 5
    assert dict(surplus.reconciliation) == {}
    assert surplus.robots_available == surplus.robots_total == ROBOT_COUNT
    # Surplus raw material remains in the public logistic stock after the target settles.
    assert surplus.final_public_stock.get("fast-splitter", 0) >= 5
    assert surplus.final_public_stock.get("iron-plate", 0) > 0
    assert surplus.final_public_stock.get("copper-plate", 0) > 0
    # The lean and surplus trials are deliberately separate artifacts and worlds.
    assert production_evidence.surplus.run_id != production_evidence.second.run_id
    assert production_evidence.surplus.run_id != production_evidence.discovery.final.run_id


def _production_dispatcher_schedule(rows, pool, worker_count: int):
    ports = pool_ports_by_name(pool)
    schedule = []
    for row in rows:
        entry: dict[str, object] = {
            "request": scalar_value(
                observed_port_map(row, "input", ports["request"]), ports["request"]
            ),
            "valid": scalar_value(observed_port_map(row, "input", ports["valid"]), ports["valid"]),
            "offer": observed_port_map(row, "input", ports["offer"]),
        }
        for worker in range(worker_count):
            entry[f"ready_{worker}"] = scalar_value(
                observed_port_map(row, "output", ports[f"ready_{worker}"]),
                ports[f"ready_{worker}"],
            )
            entry[f"accepted_{worker}"] = scalar_value(
                observed_port_map(row, "output", ports[f"accepted_{worker}"]),
                ports[f"accepted_{worker}"],
            )
        schedule.append(entry)
    return schedule


def _dispatcher_replay_fixture(
    engine: EngineEnvironment,
    schedule,
    worker_count: int,
):
    result = compile_circuit(build_worker_dispatcher(worker_count))
    module = compiled_module("dispatcher", result)
    builder = BlueprintBuilder()
    builder.add_module(module, (0.0, 0.0))
    ports = tuple(builder.port("dispatcher", name).ref() for name in module.ports)
    input_names = [port.name for port in ports if port.direction == "input"]
    fixture = make_fixture(
        case="production_controller_replay",
        run_id=new_run_id("production_controller_replay"),
        engine_version=engine.version,
        blueprint=encode_blueprint(builder.blueprint("Production controller replay")),
        ports=ports,
        driven_ports=input_names,
        schedule=schedule,
        record_rows=len(schedule) + 1,
        deadline_ticks=len(schedule) + 300,
        power=True,
    )
    return result, {port.name: port for port in ports}, input_names, fixture


def _logical_input(row, port):
    observed = observed_port_map(row, "input", port)
    if port.signal is not None:
        return scalar_value(observed, port)
    return observed


def _sim_input(row, port):
    observed = observed_port_map(row, "input", port)
    if port.signal is not None:
        return scalar_value(observed, port)
    values = {}
    for key, count in observed.items():
        kind, name, _quality = key.split(":")
        values[SignalId(kind, name)] = int(count)
    return values


def _sim_vector_output(value):
    if not isinstance(value, dict):
        return {}
    return {
        f"{signal.kind}:{signal.name}:normal": int(count)
        for signal, count in value.items()
        if isinstance(signal, SignalId)
    }


def test_real_production_controller_inputs_replay_through_compiled_dispatcher(
    engine: EngineEnvironment,
    production_evidence: ProductionEvidence,
) -> None:
    """Replay real controller/feedback rows through a direct compiled dispatcher fixture.

    The schedule is taken row-for-row from the audited production trace. The fixture's
    drive-before-observe convention records each applied row one tick later. Every recorded
    input row is checked against that schedule, then the fixture's recorded inputs are
    replayed through a fresh simulator of the same compiled dispatcher and every defined
    output is compared tick by tick. This is a module-level hardware/simulator replay, not a
    second execution of the full worker pool.
    """

    rows = production_evidence.discovery.final.artifacts.trace.rows
    worker_count = len(production_evidence.pool.machine_entities)
    schedule = _production_dispatcher_schedule(rows, production_evidence.pool, worker_count)
    assert worker_count == 2
    assert any(entry["request"] for entry in schedule)
    assert any(entry[f"accepted_{worker}"] for entry in schedule for worker in range(worker_count))

    result, ports, input_names, fixture = _dispatcher_replay_fixture(engine, schedule, worker_count)
    outcome = run_fixture(fixture, engine=engine, timeout_seconds=900)
    engine_rows = outcome.artifacts.trace.rows
    assert len(engine_rows) == len(schedule) + 1
    for index, expected in enumerate(schedule):
        row = engine_rows[index + 1]
        for name in input_names:
            port = ports[name]
            actual = _logical_input(row, port)
            assert actual == expected[name], (index, name, expected[name], actual)

    simulator = PhysicalSimulator(result.physical_circuit)
    output_names = [port.name for port in result.physical_circuit.outputs]
    for index, row in enumerate(engine_rows):
        inputs = {name: _sim_input(row, ports[name]) for name in input_names}
        simulated = dict(zip(output_names, simulator.step(inputs), strict=True))
        for name in output_names:
            port = ports.get(name)
            if port is None or port.direction != "output":
                continue
            observed = observed_port_map(row, "output", port)
            if port.signal is not None:
                actual = scalar_value(observed, port)
                expected = int(simulated.get(name, 0) or 0)
            else:
                actual = observed
                expected = _sim_vector_output(simulated.get(name, {}))
            assert actual == expected, (index, name, expected, actual)
