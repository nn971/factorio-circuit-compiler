"""End-to-end closed-loop autonomous mall acceptance on the real Factorio engine."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import pytest

from benchmarks.autonomous_mall.closed_loop import (
    ClosedLoopBlueprint,
    build_closed_loop_blueprint,
    build_controller_compiled,
)
from benchmarks.autonomous_mall.closed_loop_production import (
    ClosedLoopAnalysis,
    PolicyWindow,
    analyze_closed_loop,
    audit_closed_loop_policy,
    build_closed_loop_fixture,
    build_controller_replay_fixture,
    closed_loop_audit_ports,
    closed_loop_trace_ports,
    compare_controller_outputs,
    controller_replay_schedule,
)
from benchmarks.autonomous_mall.controller import build_catalogue_metadata
from benchmarks.autonomous_mall.fast_splitter import CATALOG
from benchmarks.autonomous_mall.pool import LINK_DISTANCE, ROBOPORT_COVERAGE, pool_prototype_specs
from benchmarks.autonomous_mall.production import LEAN_STOCK, ROBOT_COUNT, SURPLUS_STOCK
from factorio_circuit.blueprint.connectivity_verify import verify_blueprint_connectivity
from factorio_circuit.blueprint.verify import verify_blueprint_structure
from tools.factorio_test.archive import EngineEnvironment
from tools.factorio_test.blueprints import blueprint_metadata
from tools.factorio_test.compare import (
    compare_trace_to_simulator,
    observed_port_map,
    scalar_value,
)
from tools.factorio_test.fixture import FixtureAction, validate_fixture
from tools.factorio_test.launcher import RunOutcome, new_run_id, run_fixture

pytestmark = pytest.mark.acceptance

RAW_ITEMS = frozenset({"iron-plate", "copper-plate"})
CHEST_PROTOTYPES = frozenset(
    {
        "requester-chest",
        "active-provider-chest",
        "passive-provider-chest",
        "storage-chest",
    }
)
LEAN_CRAFTS = {
    "copper-cable": 113,
    "electronic-circuit": 75,
    "iron-gear-wheel": 60,
    "transport-belt": 10,
    "splitter": 5,
    "fast-splitter": 5,
}
CHANGED_CRAFTS = {
    "copper-cable": 21,
    "electronic-circuit": 15,
    "iron-gear-wheel": 10,
    "transport-belt": 2,
    "splitter": 1,
    "fast-splitter": 1,
}
LEAN_OFFERS = (
    ("copper-cable", 113),
    ("iron-gear-wheel", 60),
    ("electronic-circuit", 75),
    ("transport-belt", 10),
    ("splitter", 5),
    ("fast-splitter", 5),
)
CHANGED_OFFERS = (
    ("copper-cable", 21),
    ("iron-gear-wheel", 10),
    ("electronic-circuit", 1),
    ("transport-belt", 2),
    ("electronic-circuit", 14),
    ("splitter", 1),
    ("fast-splitter", 1),
)
LEAN_WINDOWS = (
    (("copper-cable", 113), ("iron-gear-wheel", 60)),
    (("electronic-circuit", 75), ("transport-belt", 10)),
    (("splitter", 5),),
    (("fast-splitter", 5),),
)
CHANGED_WINDOWS = (
    (
        ("copper-cable", 21),
        ("iron-gear-wheel", 10),
        ("electronic-circuit", 1),
        ("transport-belt", 2),
    ),
    (("electronic-circuit", 14),),
    (("splitter", 1),),
    (("fast-splitter", 1),),
)
SHORTAGE_OFFERS = (
    ("copper-cable", 5),
    ("iron-gear-wheel", 5),
    ("copper-cable", 18),
    ("iron-gear-wheel", 7),
    ("electronic-circuit", 3),
    ("transport-belt", 2),
    ("electronic-circuit", 12),
    ("splitter", 1),
    ("fast-splitter", 1),
)
SHORTAGE_WINDOWS = (
    (("copper-cable", 5), ("iron-gear-wheel", 5)),
    (
        ("copper-cable", 18),
        ("iron-gear-wheel", 7),
        ("electronic-circuit", 3),
        ("transport-belt", 2),
    ),
    (("electronic-circuit", 12),),
    (("splitter", 1),),
    (("fast-splitter", 1),),
)
SHORTAGE_CRAFTS = {
    "copper-cable": 23,
    "iron-gear-wheel": 12,
    "electronic-circuit": 15,
    "transport-belt": 2,
    "splitter": 1,
    "fast-splitter": 1,
}


@dataclass(frozen=True, slots=True)
class MallBundle:
    blueprint: ClosedLoopBlueprint
    controller_result: Any
    controller_module: Any


@dataclass(frozen=True, slots=True)
class MallCase:
    outcome: RunOutcome
    analysis: ClosedLoopAnalysis
    windows: tuple[PolicyWindow, ...]


@dataclass(frozen=True, slots=True)
class MallReplay:
    outcome: RunOutcome
    reference_rows: int
    mismatch: Any


def _build_bundle(worker_count: int) -> MallBundle:
    metadata = build_catalogue_metadata(
        CATALOG,
        raw_items=RAW_ITEMS,
        worker_count=worker_count,
    )
    result, module = build_controller_compiled(metadata, worker_count=worker_count)
    blueprint = build_closed_loop_blueprint(
        worker_count=worker_count,
        controller_module=module,
    )
    return MallBundle(blueprint=blueprint, controller_result=result, controller_module=module)


def _run_case(
    engine: EngineEnvironment,
    bundle: MallBundle,
    *,
    case: str,
    target: dict[str, int],
    initial_stock: dict[str, int],
    full_trace: bool = False,
    target_changes: tuple[tuple[int, dict[str, int]], ...] = (),
    extra_actions: Sequence[FixtureAction] = (),
    external_stock: Mapping[str, int] | None = None,
    stop_after_tick: int = 0,
    record_rows: int = 60_000,
) -> MallCase:
    trace_ports = (
        closed_loop_trace_ports(bundle.blueprint)
        if full_trace
        else closed_loop_audit_ports(bundle.blueprint)
    )
    ports = {port.name: port for port in trace_ports}
    fixture = build_closed_loop_fixture(
        bundle.blueprint,
        engine_version=engine.version,
        run_id=new_run_id(case),
        case=case,
        initial_stock=initial_stock,
        target=target,
        robots=ROBOT_COUNT,
        record_rows=record_rows,
        target_changes=target_changes,
        stop_on_settled=True,
        stop_after_tick=stop_after_tick,
        trace_ports=trace_ports,
    )
    if extra_actions:
        fixture = replace(fixture, actions=(*fixture.actions, *extra_actions))
        validate_fixture(fixture)
    outcome = run_fixture(fixture, engine=engine, timeout_seconds=1800)
    analysis = analyze_closed_loop(
        outcome.artifacts,
        bundle.blueprint,
        initial_stock=initial_stock,
        external_stock=external_stock,
        ports=ports,
    )
    windows = audit_closed_loop_policy(
        analysis,
        outcome.artifacts.trace.rows,
        bundle.blueprint,
        ports=ports,
    )
    return MallCase(outcome=outcome, analysis=analysis, windows=windows)


def _stock_addition_actions(
    blueprint: ClosedLoopBlueprint,
    *,
    tick: int,
    items: Mapping[str, int],
) -> tuple[FixtureAction, ...]:
    storages = blueprint.storage_entities
    actions: list[FixtureAction] = []
    for item, count in sorted(items.items()):
        base, remainder = divmod(int(count), len(storages))
        for index, entity in enumerate(storages):
            amount = base + (1 if index < remainder else 0)
            if amount <= 0:
                continue
            actions.append(
                FixtureAction(
                    tick_index=tick,
                    kind="insert_items",
                    entity=entity,
                    payload={"item": item, "count": amount, "inventory": "chest"},
                )
            )
    return tuple(actions)


def _output_scalar(row: Any, port: Any) -> int:
    return scalar_value(observed_port_map(row, "output", port), port)


def _output_vector(row: Any, port: Any) -> Mapping[str, int]:
    return observed_port_map(row, "output", port)


@pytest.fixture(scope="session")
def two_worker_mall() -> MallBundle:
    return _build_bundle(2)


@pytest.fixture(scope="session")
def four_worker_mall() -> MallBundle:
    return _build_bundle(4)


@pytest.fixture(scope="session")
def lean_run(engine: EngineEnvironment, two_worker_mall: MallBundle) -> MallCase:
    return _run_case(
        engine,
        two_worker_mall,
        case="closed_loop_lean",
        target={"fast-splitter": 5},
        initial_stock=dict(LEAN_STOCK),
        full_trace=True,
    )


@pytest.fixture(scope="session")
def surplus_run(engine: EngineEnvironment, two_worker_mall: MallBundle) -> MallCase:
    return _run_case(
        engine,
        two_worker_mall,
        case="closed_loop_surplus",
        target={"fast-splitter": 5},
        initial_stock=dict(SURPLUS_STOCK),
    )


@pytest.fixture(scope="session")
def changed_run(engine: EngineEnvironment, two_worker_mall: MallBundle) -> MallCase:
    return _run_case(
        engine,
        two_worker_mall,
        case="closed_loop_changed",
        target={"fast-splitter": 1},
        initial_stock={
            "iron-plate": 46,
            "copper-plate": 23,
            "copper-cable": 3,
            "iron-gear-wheel": 2,
        },
    )


@pytest.fixture(scope="session")
def reuse_run(engine: EngineEnvironment, two_worker_mall: MallBundle) -> MallCase:
    return _run_case(
        engine,
        two_worker_mall,
        case="closed_loop_reuse",
        target={"copper-cable": 200, "iron-gear-wheel": 1, "electronic-circuit": 1},
        initial_stock={"copper-plate": 100, "iron-plate": 3, "copper-cable": 3},
    )


@pytest.fixture(scope="session")
def zero_run(engine: EngineEnvironment, two_worker_mall: MallBundle) -> MallCase:
    return _run_case(
        engine,
        two_worker_mall,
        case="closed_loop_zero",
        target={},
        initial_stock={"iron-plate": 10},
        record_rows=1000,
    )


@pytest.fixture(scope="session")
def met_run(engine: EngineEnvironment, two_worker_mall: MallBundle) -> MallCase:
    return _run_case(
        engine,
        two_worker_mall,
        case="closed_loop_already_met",
        target={"fast-splitter": 5},
        initial_stock={"fast-splitter": 5},
        record_rows=1000,
    )


@pytest.fixture(scope="session")
def target_change_run(engine: EngineEnvironment, two_worker_mall: MallBundle) -> MallCase:
    return _run_case(
        engine,
        two_worker_mall,
        case="closed_loop_target_change",
        target={"iron-gear-wheel": 1},
        initial_stock={"iron-plate": 50, "copper-plate": 25},
        target_changes=((2800, {"fast-splitter": 1}),),
        stop_after_tick=3000,
        record_rows=50_000,
    )


@pytest.fixture(scope="session")
def shortage_run(engine: EngineEnvironment, two_worker_mall: MallBundle) -> MallCase:
    additions = {"iron-plate": 50, "copper-plate": 30}
    return _run_case(
        engine,
        two_worker_mall,
        case="closed_loop_restoration",
        target={"fast-splitter": 1},
        initial_stock={"iron-plate": 10, "copper-plate": 5},
        full_trace=True,
        extra_actions=_stock_addition_actions(
            two_worker_mall.blueprint,
            tick=6000,
            items=additions,
        ),
        external_stock=additions,
    )


@pytest.fixture(scope="session")
def fault_run(engine: EngineEnvironment, two_worker_mall: MallBundle) -> MallCase:
    return _run_case(
        engine,
        two_worker_mall,
        case="closed_loop_fault_recovery",
        target={"stone": 1},
        initial_stock=dict(LEAN_STOCK),
        target_changes=((500, {"fast-splitter": 5}),),
    )


@pytest.fixture(scope="session")
def four_worker_run(engine: EngineEnvironment, four_worker_mall: MallBundle) -> MallCase:
    return _run_case(
        engine,
        four_worker_mall,
        case="closed_loop_four_worker",
        target={"fast-splitter": 1},
        initial_stock={
            "iron-plate": 46,
            "copper-plate": 23,
            "copper-cable": 3,
            "iron-gear-wheel": 2,
        },
    )


@pytest.fixture(scope="session")
def lean_replay(
    engine: EngineEnvironment,
    two_worker_mall: MallBundle,
    lean_run: MallCase,
) -> MallReplay:
    rows = lean_run.outcome.artifacts.trace.rows
    schedule = controller_replay_schedule(rows, two_worker_mall.blueprint)
    fixture, replay_ports, _input_names = build_controller_replay_fixture(
        blueprint=two_worker_mall.blueprint,
        controller_module=two_worker_mall.controller_module,
        engine_version=engine.version,
        run_id=new_run_id("closed_loop_controller_replay"),
        schedule=schedule,
        record_rows=len(rows),
    )
    outcome = run_fixture(fixture, engine=engine, timeout_seconds=1800)
    closed_ports = {port.name: port for port in closed_loop_trace_ports(two_worker_mall.blueprint)}
    compare_controller_outputs(
        rows,
        closed_ports,
        outcome.artifacts.trace.rows,
        replay_ports,
    )
    mismatch = compare_trace_to_simulator(
        outcome.artifacts.trace,
        two_worker_mall.controller_result.physical_circuit,
        replay_ports,
    )
    return MallReplay(
        outcome=outcome,
        reference_rows=len(rows),
        mismatch=mismatch,
    )


def _offer_sequence(run: MallCase) -> tuple[tuple[str, int], ...]:
    return tuple((offer.recipe, offer.crafts) for offer in run.analysis.offer_records)


def _window_sequence(run: MallCase) -> tuple[tuple[tuple[str, int], ...], ...]:
    return tuple(tuple(window.expected) for window in run.windows)


def _assert_clean_completion(run: MallCase, *, peak: int) -> None:
    analysis = run.analysis
    assert dict(analysis.excess_crafts) == {}
    assert dict(analysis.shortage_crafts) == {}
    assert dict(analysis.reconciliation) == {}
    assert analysis.robots_available == analysis.robots_total == ROBOT_COUNT
    assert analysis.final_settled == 1
    assert analysis.final_blocked == 0
    assert analysis.final_fault == 0
    assert dict(analysis.missing_target) == {}
    assert analysis.peak_concurrent_workers == peak
    assert all(record.extra_crafts == 0 for record in analysis.assignments)
    assert all(record.shortage_crafts == 0 for record in analysis.assignments)
    assert all(record.native_crafts == record.assigned_crafts for record in analysis.assignments)
    assert all(
        isinstance(meta, dict) and meta.get("trash_not_requested") is True
        for meta in analysis.final_requester_trash
    )
    for window in run.windows:
        assert len(window.matched) == len(window.expected)


def _assert_layout(bundle: MallBundle) -> None:
    blueprint = bundle.blueprint
    specs = pool_prototype_specs()
    structure = verify_blueprint_structure(
        blueprint.blueprint_string,
        prototype_specs=specs,
    )
    assert structure.entity_count > 0
    verify_blueprint_connectivity(
        blueprint.blueprint_string,
        prototype_specs=specs,
    )
    assert len(blueprint.machine_entities) == blueprint.worker_count
    entities, _wires = blueprint_metadata(blueprint.blueprint_string)
    substations = [entity for entity in entities if entity.name == "substation"]
    sources = [entity for entity in entities if entity.name == "electric-energy-interface"]
    assert substations and sources
    for substation in substations:
        assert any(
            abs(substation.x - source.x) <= 9.0 and abs(substation.y - source.y) <= 9.0
            for source in sources
        ), f"substation at ({substation.x}, {substation.y}) has no power source"
    uncovered = [
        entity
        for entity in entities
        if entity.name not in ("substation", "electric-energy-interface")
        and not any(
            abs(entity.x - substation.x) <= 8.5 and abs(entity.y - substation.y) <= 8.5
            for substation in substations
        )
    ]
    assert not uncovered, f"unpowered entities: {uncovered[:5]}"
    roboports = [entity for entity in entities if entity.name == "roboport"]
    chests = [entity for entity in entities if entity.name in CHEST_PROTOTYPES]
    assert roboports and chests
    uncovered_chests = [
        chest
        for chest in chests
        if not any(
            math.hypot(chest.x - roboport.x, chest.y - roboport.y) <= ROBOPORT_COVERAGE
            for roboport in roboports
        )
    ]
    assert not uncovered_chests, f"uncovered logistic chests: {uncovered_chests[:5]}"
    connected = {0}
    stack = [0]
    while stack:
        index = stack.pop()
        for other, roboport in enumerate(roboports):
            if other in connected:
                continue
            if (
                math.hypot(
                    roboports[index].x - roboport.x,
                    roboports[index].y - roboport.y,
                )
                <= LINK_DISTANCE
            ):
                connected.add(other)
                stack.append(other)
    assert len(connected) == len(roboports), "roboport network is disconnected"


def test_lean_closed_loop_produces_exact_reference_crafts_and_stock(
    lean_run: MallCase,
) -> None:
    analysis = lean_run.analysis
    assert _offer_sequence(lean_run) == LEAN_OFFERS
    assert _window_sequence(lean_run) == LEAN_WINDOWS
    assert analysis.accepted_crafts == LEAN_CRAFTS
    assert analysis.actual_crafts == LEAN_CRAFTS
    assert dict(analysis.final_public_stock) == {
        "fast-splitter": 5,
        "copper-cable": 1,
    }
    _assert_clean_completion(lean_run, peak=2)


def test_surplus_input_settles_at_target_and_retains_raw_stock(surplus_run: MallCase) -> None:
    analysis = surplus_run.analysis
    assert _offer_sequence(surplus_run) == LEAN_OFFERS
    assert _window_sequence(surplus_run) == LEAN_WINDOWS
    assert analysis.actual_crafts == LEAN_CRAFTS
    assert dict(analysis.final_public_stock) == {
        "iron-plate": 90,
        "copper-plate": 47,
        "fast-splitter": 5,
        "copper-cable": 1,
    }
    _assert_clean_completion(surplus_run, peak=2)


def test_changed_input_replans_after_each_settled_window(changed_run: MallCase) -> None:
    analysis = changed_run.analysis
    assert _offer_sequence(changed_run) == CHANGED_OFFERS
    assert _window_sequence(changed_run) == CHANGED_WINDOWS
    assert analysis.actual_crafts == CHANGED_CRAFTS
    assert dict(analysis.final_public_stock) == {
        "iron-plate": 4,
        "copper-plate": 2,
        "fast-splitter": 1,
    }
    _assert_clean_completion(changed_run, peak=2)


def test_reuse_workload_overlaps_long_job_with_reused_slot(reuse_run: MallCase) -> None:
    analysis = reuse_run.analysis
    assert _offer_sequence(reuse_run) == (
        ("copper-cable", 100),
        ("iron-gear-wheel", 1),
        ("electronic-circuit", 1),
    )
    assert _window_sequence(reuse_run) == (
        (("copper-cable", 100), ("iron-gear-wheel", 1), ("electronic-circuit", 1)),
    )
    assert analysis.actual_crafts == {
        "copper-cable": 100,
        "iron-gear-wheel": 1,
        "electronic-circuit": 1,
    }
    assert dict(analysis.final_public_stock) == {
        "copper-cable": 200,
        "iron-gear-wheel": 1,
        "electronic-circuit": 1,
    }
    _assert_clean_completion(reuse_run, peak=2)
    first, second, third = analysis.assignments
    assert [first.recipe, second.recipe, third.recipe] == [
        "copper-cable",
        "iron-gear-wheel",
        "electronic-circuit",
    ]
    assert second.worker != first.worker
    assert third.worker == second.worker
    assert second.ready_tick is not None and first.ready_tick is not None
    assert second.ready_tick <= third.accepted_tick < first.ready_tick


def test_zero_target_settles_without_offers(zero_run: MallCase) -> None:
    analysis = zero_run.analysis
    assert _offer_sequence(zero_run) == ()
    assert _window_sequence(zero_run) == ()
    assert analysis.accepted_crafts == {}
    assert analysis.actual_crafts == {}
    assert dict(analysis.final_public_stock) == {"iron-plate": 10}
    _assert_clean_completion(zero_run, peak=0)


def test_already_met_target_settles_without_offers(met_run: MallCase) -> None:
    analysis = met_run.analysis
    assert _offer_sequence(met_run) == ()
    assert _window_sequence(met_run) == ()
    assert analysis.accepted_crafts == {}
    assert analysis.actual_crafts == {}
    assert dict(analysis.final_public_stock) == {"fast-splitter": 5}
    _assert_clean_completion(met_run, peak=0)


def test_target_change_after_settlement_replans_to_new_target(target_change_run: MallCase) -> None:
    analysis = target_change_run.analysis
    assert _offer_sequence(target_change_run) == (
        ("iron-gear-wheel", 1),
        ("copper-cable", 23),
        ("iron-gear-wheel", 11),
        ("transport-belt", 1),
        ("electronic-circuit", 15),
        ("transport-belt", 1),
        ("splitter", 1),
        ("fast-splitter", 1),
    )
    assert analysis.actual_crafts == {
        "iron-gear-wheel": 12,
        "copper-cable": 23,
        "transport-belt": 2,
        "electronic-circuit": 15,
        "splitter": 1,
        "fast-splitter": 1,
    }
    assert dict(analysis.final_public_stock) == {
        "copper-cable": 1,
        "copper-plate": 2,
        "fast-splitter": 1,
        "iron-plate": 4,
    }
    assert tuple(tuple(window.expected) for window in target_change_run.windows) == (
        (("iron-gear-wheel", 1),),
        (("copper-cable", 23), ("iron-gear-wheel", 11), ("transport-belt", 1)),
        (("electronic-circuit", 15), ("transport-belt", 1)),
        (("splitter", 1),),
        (("fast-splitter", 1),),
    )
    assert [dict(window.snapshot_target) for window in target_change_run.windows] == [
        {"iron-gear-wheel": 1},
        {"fast-splitter": 1},
        {"fast-splitter": 1},
        {"fast-splitter": 1},
        {"fast-splitter": 1},
    ]
    _assert_clean_completion(target_change_run, peak=2)


def test_raw_shortage_blocks_then_stock_restoration_completes(
    shortage_run: MallCase,
    two_worker_mall: MallBundle,
) -> None:
    analysis = shortage_run.analysis
    assert _offer_sequence(shortage_run) == SHORTAGE_OFFERS
    assert _window_sequence(shortage_run) == SHORTAGE_WINDOWS
    assert analysis.actual_crafts == SHORTAGE_CRAFTS
    assert dict(analysis.final_public_stock) == {
        "copper-cable": 1,
        "copper-plate": 12,
        "fast-splitter": 1,
        "iron-plate": 14,
    }
    _assert_clean_completion(shortage_run, peak=2)
    ports = {port.name: port for port in closed_loop_trace_ports(two_worker_mall.blueprint)}
    observed_shortage = any(
        _output_scalar(row, ports["blocked"]) > 0
        and _output_scalar(row, ports["blocked_reason"]) == 1
        and _output_vector(row, ports["shortage"])
        for row in shortage_run.outcome.artifacts.trace.rows
    )
    assert observed_shortage, "controller never reported a raw-shortage blocked window"


def test_unsupported_target_faults_then_recovers_to_lean_reference(
    fault_run: MallCase,
    two_worker_mall: MallBundle,
) -> None:
    analysis = fault_run.analysis
    assert _offer_sequence(fault_run) == LEAN_OFFERS
    assert _window_sequence(fault_run) == LEAN_WINDOWS
    assert analysis.actual_crafts == LEAN_CRAFTS
    assert dict(analysis.final_public_stock) == {
        "fast-splitter": 5,
        "copper-cable": 1,
    }
    _assert_clean_completion(fault_run, peak=2)
    ports = {port.name: port for port in closed_loop_audit_ports(two_worker_mall.blueprint)}
    assert any(
        _output_scalar(row, ports["fault"]) > 0 for row in fault_run.outcome.artifacts.trace.rows
    ), "controller never reported the unsupported target as a fault"


def test_four_workers_dispatch_a_full_window_concurrently(
    four_worker_run: MallCase,
) -> None:
    analysis = four_worker_run.analysis
    assert _offer_sequence(four_worker_run) == CHANGED_OFFERS
    assert _window_sequence(four_worker_run) == CHANGED_WINDOWS
    assert analysis.actual_crafts == CHANGED_CRAFTS
    assert dict(analysis.final_public_stock) == {
        "iron-plate": 4,
        "copper-plate": 2,
        "fast-splitter": 1,
    }
    _assert_clean_completion(four_worker_run, peak=4)
    first_window = four_worker_run.windows[0]
    assert len(first_window.matched) == 4
    assert {offer.worker for offer in first_window.matched} == {0, 1, 2, 3}


def test_lean_controller_inputs_replay_through_standalone_controller(
    lean_replay: MallReplay,
    lean_run: MallCase,
) -> None:
    assert len(lean_replay.outcome.artifacts.trace.rows) == lean_replay.reference_rows
    assert lean_replay.reference_rows == len(lean_run.outcome.artifacts.trace.rows)
    assert lean_replay.mismatch is None


def test_two_worker_composed_layout_is_powered_and_connected(
    two_worker_mall: MallBundle,
) -> None:
    _assert_layout(two_worker_mall)


def test_four_worker_composed_layout_is_powered_and_connected(
    four_worker_mall: MallBundle,
) -> None:
    _assert_layout(four_worker_mall)
