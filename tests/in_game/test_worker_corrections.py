"""Physical readback, blocked-output and feeder-hand regressions for the worker contract."""

from __future__ import annotations

from dataclasses import replace

import pytest

from benchmarks.autonomous_mall.pool import build_worker_pool
from benchmarks.autonomous_mall.production import (
    RESEARCH,
    ROBOT_COUNT,
    analyze_production,
    build_production_fixture,
    item_map_from_row,
    pool_ports_by_name,
)
from factorio_circuit.devices import AssemblerDevice
from tools.factorio_test.archive import EngineEnvironment
from tools.factorio_test.blueprints import make_fixture
from tools.factorio_test.compare import observed_port_map
from tools.factorio_test.fixture import FixtureAction, PortBinding, SignalRef
from tools.factorio_test.launcher import new_run_id, run_fixture

pytestmark = pytest.mark.acceptance

STOCK = {"iron-plate": 10, "copper-plate": 10}
GEAR = "iron-gear-wheel"
CABLE = "copper-cable"
BELT = "transport-belt"


def _blocked_run(
    engine: EngineEnvironment,
    *,
    rounds,
    clear_tick: int,
    case: str,
):
    pool = build_worker_pool(1)
    provider = pool.provider_entities[0]
    fixture = build_production_fixture(
        pool,
        engine_version=engine.version,
        run_id=new_run_id(case),
        case=case,
        rounds=rounds,
        initial_stock=STOCK,
        robots=10,
        record_rows=10_000,
        round_settle_ticks=4,
    )
    fixture = replace(
        fixture,
        actions=(
            *fixture.actions,
            FixtureAction(
                tick_index=0,
                kind="insert_items",
                entity=provider,
                payload={"item": "blueprint", "count": 48, "inventory": "chest"},
            ),
            FixtureAction(
                tick_index=clear_tick,
                kind="clear_inventory",
                entity=provider,
                payload={"inventory": "chest"},
            ),
        ),
    )
    outcome = run_fixture(fixture, engine=engine, timeout_seconds=900)
    return pool, outcome


def _preloaded_run(
    engine: EngineEnvironment,
    *,
    rounds,
    case: str,
    item: str,
    count: int,
    tick_index: int,
):
    pool = build_worker_pool(1)
    fixture = build_production_fixture(
        pool,
        engine_version=engine.version,
        run_id=new_run_id(case),
        case=case,
        rounds=rounds,
        initial_stock=STOCK,
        robots=ROBOT_COUNT,
        record_rows=10_000,
        round_settle_ticks=4,
    )
    fixture = replace(
        fixture,
        actions=(
            *fixture.actions,
            FixtureAction(
                tick_index=tick_index,
                kind="insert_items",
                entity=pool.machine_entities[0],
                payload={"item": item, "count": count, "inventory": "crafter_input"},
            ),
        ),
    )
    outcome = run_fixture(fixture, engine=engine, timeout_seconds=900)
    return pool, outcome


def _crafter_output_count(row, item: str) -> int:
    stacks = row.probes["machine_0"]["inventories"].get("crafter_output", [])
    if not isinstance(stacks, list):
        return 0
    return sum(int(entry.get("count", 0)) for entry in stacks if entry.get("name") == item)


def _port_names(row, port, *, direction: str = "output") -> set[str]:
    return {
        key.split(":")[1]
        for key in observed_port_map(row, direction, port)
        if key.startswith(("item:", "recipe:"))
    }


def _native_finish_ticks(artifacts, *, worker: int, recipe: str) -> list[int]:
    ticks: list[int] = []
    previous = 0
    for row in artifacts.trace.rows:
        fields = row.probes[f"machine_{worker}"]["fields"]
        value = int(fields["products_finished"])
        if value > previous and fields.get("recipe") == recipe:
            ticks.extend([int(row.tick)] * (value - previous))
        previous = value
    return ticks


def _requester_sections_empty(row) -> bool:
    fields = row.probes["requester_0"]["fields"]
    sections = fields.get("logistic_sections")
    if not isinstance(sections, list):
        return False
    return all(not section.get("filters") for section in sections if isinstance(section, dict))


def test_blocked_output_holds_old_recipe_until_restored(engine: EngineEnvironment) -> None:
    rounds = (({"recipe:iron-gear-wheel:normal": 1},), ({"recipe:copper-cable:normal": 1},))
    pool, outcome = _blocked_run(
        engine,
        rounds=rounds,
        clear_tick=3000,
        case="worker_blocked_switch",
    )
    analysis = analyze_production(
        outcome.artifacts,
        rounds,
        initial_stock=STOCK,
        pool=pool,
    )
    assert dict(analysis.accepted_crafts) == {GEAR: 1, CABLE: 1}
    assert dict(analysis.actual_crafts) == {GEAR: 1, CABLE: 1}
    assert dict(analysis.reconciliation) == {}
    assert all(not extra for extra in analysis.per_assignment_extra)
    first, second = analysis.assignments
    assert first.recipe == GEAR and second.recipe == CABLE
    assert first.latched_tick is not None
    assert first.ready_tick is not None and first.ready_tick > 3000
    assert second.accepted_tick >= first.ready_tick
    assert second.accepted_tick > 3000
    assert second.latched_tick is not None and second.latched_tick > 3000
    gear_finishes = _native_finish_ticks(outcome.artifacts, worker=first.worker, recipe=GEAR)
    assert gear_finishes and min(gear_finishes) < 3000
    cable_finishes = _native_finish_ticks(outcome.artifacts, worker=second.worker, recipe=CABLE)
    assert cable_finishes and min(cable_finishes) > 3000

    ports = pool_ports_by_name(pool)
    rows = outcome.artifacts.trace.rows
    blocked_rows = [row for row in rows if first.latched_tick <= row.tick < 3000]
    assert blocked_rows
    assert any(_crafter_output_count(row, GEAR) > 0 for row in blocked_rows)
    assert all(CABLE not in _port_names(row, ports["recipe_0"]) for row in blocked_rows)
    assert all(_port_names(row, ports["recipe_0"]) in (set(), {GEAR}) for row in blocked_rows)
    stock_port = ports["stock"]
    assert all(item_map_from_row(row, stock_port).get(GEAR, 0) == 0 for row in blocked_rows)
    assert any(
        item_map_from_row(row, stock_port).get(GEAR, 0) > 0 for row in rows if row.tick >= 3000
    )
    final = rows[-1]
    assert _requester_sections_empty(final)
    meta = final.probes["requester_0"]["fields"].get("logistic_sections_meta")
    assert isinstance(meta, dict) and meta.get("trash_not_requested") is True


def test_blocked_output_same_recipe_reuses_trusted_recipe(engine: EngineEnvironment) -> None:
    rounds = (({"recipe:iron-gear-wheel:normal": 1},), ({"recipe:iron-gear-wheel:normal": 1},))
    pool, outcome = _blocked_run(
        engine,
        rounds=rounds,
        clear_tick=2500,
        case="worker_blocked_same_recipe",
    )
    analysis = analyze_production(
        outcome.artifacts,
        rounds,
        initial_stock=STOCK,
        pool=pool,
    )
    assert dict(analysis.accepted_crafts) == {GEAR: 2}
    assert dict(analysis.actual_crafts) == {GEAR: 2}
    assert dict(analysis.reconciliation) == {}
    assert all(not extra for extra in analysis.per_assignment_extra)
    first, second = analysis.assignments
    assert first.recipe == second.recipe == GEAR
    assert first.worker == second.worker == 0
    assert first.latched_tick is not None
    assert first.ready_tick is not None and first.ready_tick > 2500
    assert second.accepted_tick >= first.ready_tick
    assert second.accepted_tick > 2500
    assert second.latched_tick is not None and second.latched_tick > 2500
    ports = pool_ports_by_name(pool)
    rows = outcome.artifacts.trace.rows
    blocked_rows = [row for row in rows if first.latched_tick <= row.tick < 2500]
    assert blocked_rows
    assert any(_crafter_output_count(row, GEAR) > 0 for row in blocked_rows)
    assert all(_port_names(row, ports["recipe_0"]) in (set(), {GEAR}) for row in rows)
    assert all("iron-gear-wheel" not in _port_names(row, ports["demand_0"]) for row in blocked_rows)
    stock_port = ports["stock"]
    assert all(item_map_from_row(row, stock_port).get(GEAR, 0) == 0 for row in blocked_rows)
    final = rows[-1]
    assert _requester_sections_empty(final)
    assert dict(analysis.final_public_stock) == {
        "iron-plate": 6,
        "copper-plate": 10,
        "iron-gear-wheel": 2,
    }


def _probe_inventory_count(row, probe: str, inventory: str, item: str) -> int:
    stacks = row.probes[probe]["inventories"].get(inventory)
    if isinstance(stacks, list):
        return sum(
            int(entry.get("count", 0))
            for entry in stacks
            if isinstance(entry, dict) and entry.get("name") == item
        )
    if isinstance(stacks, dict):
        return int(stacks.get(item, 0))
    return 0


def test_partial_old_recipe_stack_is_evacuated_before_overlapping_switch(
    engine: EngineEnvironment,
) -> None:
    # After the one-gear job has finished but before the next round is accepted, inject one
    # extra iron plate into the machine. The partial old-recipe stack (one of the two plates
    # needed for a gear) is also an ingredient of the next transport-belt recipe. The worker
    # must not request the missing old plate; it clears the recipe, the game moves that plate
    # to the provider, and the worker then latches and runs the belt job with no extra craft.
    rounds = (({"recipe:iron-gear-wheel:normal": 1},), ({"recipe:transport-belt:normal": 1},))
    inject_tick = 900
    pool, outcome = _preloaded_run(
        engine,
        rounds=rounds,
        case="worker_partial_stack_switch",
        item="iron-plate",
        count=1,
        tick_index=inject_tick,
    )
    analysis = analyze_production(
        outcome.artifacts,
        rounds,
        initial_stock={**STOCK, "iron-plate": STOCK["iron-plate"] + 1},
        pool=pool,
    )
    assert dict(analysis.accepted_crafts) == {GEAR: 1, BELT: 1}
    assert dict(analysis.actual_crafts) == {GEAR: 1, BELT: 1}
    assert dict(analysis.excess_crafts) == {}
    assert dict(analysis.reconciliation) == {}
    first, second = analysis.assignments
    assert first.recipe == GEAR and first.native_crafts == 1 and first.extra_crafts == 0
    assert second.recipe == BELT and second.native_crafts == 1 and second.extra_crafts == 0
    assert first.ready_tick is not None and first.ready_tick > inject_tick
    assert second.accepted_tick >= first.ready_tick
    assert second.latched_tick is not None

    ports = pool_ports_by_name(pool)
    rows = outcome.artifacts.trace.rows
    cleanup = [row for row in rows if inject_tick <= row.tick < second.accepted_tick]
    assert cleanup
    assert any(_port_names(row, ports["recipe_0"]) == {GEAR} for row in cleanup)
    # The worker clears the recipe autonomously after the completed assignment. The game ejects
    # the partial stack before the next offer is accepted, with no cleanup ingredient demand.
    assert any(_port_names(row, ports["recipe_0"]) == set() for row in cleanup)
    assert all(BELT not in _port_names(row, ports["recipe_0"]) for row in cleanup)
    assert all(not _port_names(row, ports["demand_0"]) for row in cleanup)
    assert any(
        _probe_inventory_count(row, "machine_0", "crafter_input", "iron-plate") > 0
        for row in cleanup
    )
    latch_rows = [row for row in rows if second.accepted_tick <= row.tick < second.latched_tick]
    assert latch_rows
    assert all(_port_names(row, ports["recipe_0"]) == set() for row in latch_rows)
    assert all(not _port_names(row, ports["demand_0"]) for row in latch_rows)
    assert all(
        _probe_inventory_count(row, "machine_0", "crafter_input", "iron-plate") == 0
        for row in latch_rows
    )
    gear_finishes = _native_finish_ticks(outcome.artifacts, worker=0, recipe=GEAR)
    assert len(gear_finishes) == 1
    belt_finishes = _native_finish_ticks(outcome.artifacts, worker=0, recipe=BELT)
    assert belt_finishes and min(belt_finishes) > second.latched_tick
    assert dict(analysis.final_public_stock) == {
        "iron-plate": 8,
        "copper-plate": 10,
        "transport-belt": 2,
    }
    final = rows[-1]
    assert _requester_sections_empty(final)
    assert final.probes["machine_0"]["inventories"].get("crafter_input") == {}
    assert final.probes["machine_0"]["inventories"].get("crafter_output") == {}


def _residual_ejection_fixture(engine: EngineEnvironment, run_id: str):
    device = AssemblerDevice(
        separate_feed_enable=True,
        read_contents=True,
        read_feeder_hand=True,
        provider_prototype="passive-provider-chest",
    ).build()
    wanted = {"recipe", "enable", "feeder_enable", "ingredients"}
    ports: list[PortBinding] = []
    for bound in device.ports:
        if bound.spec.name not in wanted:
            continue
        endpoint = bound.endpoint
        signal = (
            None
            if bound.spec.signal is None
            else SignalRef(bound.spec.signal.kind, bound.spec.signal.name)
        )
        ports.append(
            PortBinding(
                bound.spec.name,
                bound.spec.direction.value,
                endpoint.entity_number,
                endpoint.connector_id,
                endpoint.wire.value,
                signal,
            )
        )
    schedule = [
        {"recipe": {"recipe:iron-gear-wheel:normal": 1}, "enable": 0, "feeder_enable": 0}
        for _ in range(300)
    ] + [{"recipe": {}, "enable": 0, "feeder_enable": 0} for _ in range(300)]
    return make_fixture(
        case="worker_recipe_clear_ejects",
        run_id=run_id,
        engine_version=engine.version,
        blueprint=device.blueprint_string(),
        ports=ports,
        driven_ports=["recipe", "enable", "feeder_enable"],
        schedule=schedule,
        record_rows=len(schedule) + 1,
        deadline_ticks=len(schedule) + 200,
        probes=[
            {
                "name": "machine",
                "entity": 5,
                "fields": ["recipe", "products_finished"],
                "inventories": ["crafter_input", "crafter_output"],
            },
            {"name": "provider", "entity": 19, "inventories": ["chest"]},
            {"name": "surface", "entity": 1, "fields": ["ground_items"]},
        ],
        actions=[
            {
                "tick_index": 200,
                "kind": "insert_items",
                "entity": 5,
                "payload": {"item": "iron-plate", "count": 1, "inventory": "crafter_input"},
            }
        ],
        research=RESEARCH,
    )


def test_recipe_clear_ejects_residual_input_to_provider(
    engine: EngineEnvironment,
) -> None:
    fixture = _residual_ejection_fixture(engine, new_run_id("worker_recipe_clear_ejects"))
    outcome = run_fixture(fixture, engine=engine, timeout_seconds=240)
    rows = outcome.artifacts.trace.rows
    ingredients_port = next(port for port in fixture.ports if port.name == "ingredients")
    # The machine recipe is cleared and the residual plate is not destroyed or left on the
    # ground: it leaves through the output inserter and appears in the provider chest.
    final = rows[-1]
    assert final.probes["machine"]["fields"].get("recipe") == "<nil>"
    assert final.probes["machine"]["inventories"].get("crafter_input") == {}
    assert final.probes["machine"]["inventories"].get("crafter_output") == {}
    assert final.probes["surface"]["fields"].get("ground_items") == {}
    assert _probe_inventory_count(final, "provider", "chest", "iron-plate") == 1
    assert observed_port_map(final, "output", ingredients_port) == {}
    assert int(final.probes["machine"]["fields"].get("products_finished", 0)) == 0


def _injected_workers_run(
    engine: EngineEnvironment,
    *,
    rounds,
    case: str,
    stock,
    injections,
    round_settle_ticks: int,
):
    pool = build_worker_pool(2)
    fixture = build_production_fixture(
        pool,
        engine_version=engine.version,
        run_id=new_run_id(case),
        case=case,
        rounds=rounds,
        initial_stock=stock,
        robots=ROBOT_COUNT,
        record_rows=30_000,
        round_settle_ticks=round_settle_ticks,
    )
    fixture = replace(
        fixture,
        actions=(
            *fixture.actions,
            *(
                FixtureAction(
                    tick_index=tick,
                    kind="insert_items",
                    entity=pool.machine_entities[worker],
                    payload={"item": item, "count": count, "inventory": "crafter_input"},
                )
                for worker, tick, item, count in injections
            ),
        ),
    )
    outcome = run_fixture(fixture, engine=engine, timeout_seconds=1800)
    return pool, outcome


def test_all_workers_cleanup_releases_for_feasible_gear_round(
    engine: EngineEnvironment,
) -> None:
    # Round one runs one multi-ingredient transport-belt job per worker and consumes all
    # gears. Before round two, each machine is left with one residual iron plate: a partial
    # old-recipe stack whose missing ingredient is a gear. No gear exists in public stock, and
    # the round-two jobs are exactly gear jobs that would require a free worker. The old
    # cleanup would make both workers request a gear to finish another belt, so both would be
    # blocked with no free worker to produce a gear. The corrected cleanup clears the old
    # recipe and returns each plate to the provider, then both workers take the gear jobs and
    # produce gears from the available raw iron.
    rounds = (
        (
            {"recipe:transport-belt:normal": 1},
            {"recipe:transport-belt:normal": 1},
        ),
        (
            {"recipe:iron-gear-wheel:normal": 1},
            {"recipe:iron-gear-wheel:normal": 1},
        ),
    )
    stock = {"iron-plate": 6, "iron-gear-wheel": 2}
    injections = [(0, 2500, "iron-plate", 1), (1, 2500, "iron-plate", 1)]
    pool, outcome = _injected_workers_run(
        engine,
        rounds=rounds,
        case="worker_cleanup_liveness",
        stock=stock,
        injections=injections,
        round_settle_ticks=1000,
    )
    analysis = analyze_production(
        outcome.artifacts,
        rounds,
        initial_stock={**stock, "iron-plate": stock["iron-plate"] + 2},
        pool=pool,
    )
    assert analysis.accepted_jobs == 4
    assert dict(analysis.accepted_crafts) == {BELT: 2, GEAR: 2}
    assert dict(analysis.actual_crafts) == {BELT: 2, GEAR: 2}
    assert dict(analysis.excess_crafts) == {}
    assert all(not extra for extra in analysis.per_assignment_extra)
    assert dict(analysis.reconciliation) == {}
    assert analysis.peak_concurrent_workers == 2
    assert len(analysis.round_boundary_stocks) == 2
    assert dict(analysis.final_public_stock) == {
        "iron-plate": 2,
        "iron-gear-wheel": 2,
        "transport-belt": 4,
    }
    assignments = analysis.assignments
    assert [record.recipe for record in assignments] == [BELT, BELT, GEAR, GEAR]

    ports = pool_ports_by_name(pool)
    rows = outcome.artifacts.trace.rows
    first_gear_accept = min(record.accepted_tick for record in assignments[2:])
    before = next(row for row in reversed(rows) if row.tick < first_gear_accept)
    assert item_map_from_row(before, ports["stock"]).get("iron-gear-wheel", 0) == 0
    assert _probe_inventory_count(before, "machine_0", "crafter_input", "iron-plate") == 1
    assert _probe_inventory_count(before, "machine_1", "crafter_input", "iron-plate") == 1

    # Both workers accepted the round-two gear jobs; the second did so before either had
    # produced a gear. Neither requested the missing gear during its cleanup window.
    for record in assignments[2:]:
        assert record.latched_tick is not None
        cleanup_rows = [
            row for row in rows if record.accepted_tick <= row.tick < record.latched_tick
        ]
        assert cleanup_rows
        assert all(
            not _port_names(row, ports[f"demand_{record.worker}"]) for row in cleanup_rows
        ), record.worker
        assert all(
            GEAR not in _port_names(row, ports[f"recipe_{record.worker}"]) for row in cleanup_rows
        ), record.worker
    gear_finishes = [
        tick
        for worker in range(2)
        for tick in _native_finish_ticks(outcome.artifacts, worker=worker, recipe=GEAR)
    ]
    assert len(gear_finishes) == 2
    later_accept = max(record.accepted_tick for record in assignments[2:])
    assert later_accept < min(gear_finishes)
    # After both workers had captured the gear jobs and before either showed the new recipe,
    # both were in the cleanup path at once (old recipe or cleared recipe, no gear recipe).
    first_gear_recipe = min(
        tick for record in assignments[2:] if (tick := record.latched_tick) is not None
    )
    simultaneous = [
        row
        for row in rows
        if later_accept <= row.tick < first_gear_recipe
        and all(GEAR not in _port_names(row, ports[f"recipe_{worker}"]) for worker in range(2))
    ]
    assert simultaneous

    final = rows[-1]
    assert _requester_sections_empty(final)
    for index in range(2):
        machine = final.probes[f"machine_{index}"]["inventories"]
        requester = final.probes[f"requester_{index}"]["inventories"]
        assert machine.get("crafter_input") == {}
        assert machine.get("crafter_output") == {}
        assert requester.get("chest") == {}
        assert not final.probes[f"input_inserter_{index}"]["fields"].get("held_stack")
        assert not final.probes[f"output_inserter_{index}"]["fields"].get("held_stack")


def test_late_requester_delivery_after_request_clear_is_removed_without_contamination(
    engine: EngineEnvironment,
) -> None:
    # One worker runs two gear jobs. During the quiet window after the first job, a copper
    # plate is inserted directly into its requester chest. The worker's request filters have
    # already cleared, so this is a late delivery of an unrequested item. It must not enter
    # the machine, affect the second gear job, or remain in the requester; the requester's
    # trash setting moves it out of the way and production remains exact.
    rounds = (
        ({"recipe:iron-gear-wheel:normal": 1},),
        ({"recipe:iron-gear-wheel:normal": 1},),
    )
    stock = {"iron-plate": 10}
    pool = build_worker_pool(1)
    fixture = build_production_fixture(
        pool,
        engine_version=engine.version,
        run_id=new_run_id("worker_late_delivery"),
        case="worker_late_delivery",
        rounds=rounds,
        initial_stock=stock,
        robots=ROBOT_COUNT,
        record_rows=12_000,
        round_settle_ticks=1000,
    )
    fixture = replace(
        fixture,
        actions=(
            *fixture.actions,
            FixtureAction(
                tick_index=2500,
                kind="insert_items",
                entity=pool.requester_entities[0],
                payload={"item": "copper-plate", "count": 1, "inventory": "chest"},
            ),
        ),
    )
    outcome = run_fixture(fixture, engine=engine, timeout_seconds=900)
    analysis = analyze_production(
        outcome.artifacts,
        rounds,
        initial_stock={**stock, "copper-plate": 1},
        pool=pool,
    )
    assert analysis.accepted_jobs == 2
    assert dict(analysis.accepted_crafts) == {GEAR: 2}
    assert dict(analysis.actual_crafts) == {GEAR: 2}
    assert dict(analysis.excess_crafts) == {}
    assert all(not extra for extra in analysis.per_assignment_extra)
    assert dict(analysis.reconciliation) == {}
    assert dict(analysis.final_public_stock) == {
        "iron-plate": 6,
        "iron-gear-wheel": 2,
        "copper-plate": 1,
    }

    rows = outcome.artifacts.trace.rows
    injection_row = next(row for row in rows if row.tick == 2500)
    # The request sections had cleared before the late item was inserted.
    assert _requester_sections_empty(injection_row)
    assert _probe_inventory_count(injection_row, "requester_0", "chest", "copper-plate") == 0
    # The late item moved through the requester's trash path into public storage. Public
    # stock has no copper at insertion and gains it later; the requester, machine and
    # inserter hands are clean at the end.
    stock_port = pool_ports_by_name(pool)["stock"]
    assert item_map_from_row(injection_row, stock_port).get("copper-plate", 0) == 0
    assert any(
        row.tick > 2500 and item_map_from_row(row, stock_port).get("copper-plate", 0) > 0
        for row in rows
    )
    assert _probe_inventory_count(rows[-1], "requester_0", "chest", "copper-plate") == 0
    # The late item never contaminated the machine or the input inserter.
    for row in rows:
        assert _probe_inventory_count(row, "machine_0", "crafter_input", "copper-plate") == 0
        assert _probe_inventory_count(row, "machine_0", "crafter_output", "copper-plate") == 0
        held = row.probes["input_inserter_0"]["fields"].get("held_stack") or {}
        assert held.get("name") != "copper-plate"
    final = rows[-1]
    assert _requester_sections_empty(final)
    meta = final.probes["requester_0"]["fields"].get("logistic_sections_meta")
    assert isinstance(meta, dict) and meta.get("trash_not_requested") is True
    assert final.probes["machine_0"]["inventories"].get("crafter_input") == {}
    assert final.probes["machine_0"]["inventories"].get("crafter_output") == {}
    assert not final.probes["input_inserter_0"]["fields"].get("held_stack")
    assert not final.probes["output_inserter_0"]["fields"].get("held_stack")


def test_idle_residual_is_evacuated_without_offers_then_gear_round_delivers(
    engine: EngineEnvironment,
) -> None:
    # Two transport-belt jobs consume the two public gears and the two public iron plates.
    # During the post-craft drain, one extra iron plate is injected directly into each machine:
    # a partial old-recipe stack with no public iron or gear anywhere. No new offer is issued
    # until the workers have autonomously cleared the recipe, evacuated both plates to the
    # provider and returned ready. A later public gear round then consumes the recovered plates.
    rounds = (
        (
            {"recipe:transport-belt:normal": 1},
            {"recipe:transport-belt:normal": 1},
        ),
        ({"recipe:iron-gear-wheel:normal": 1},),
    )
    stock = {"iron-plate": 2, "iron-gear-wheel": 2}
    injections = [(0, 850, "iron-plate", 1), (1, 850, "iron-plate", 1)]
    pool, outcome = _injected_workers_run(
        engine,
        rounds=rounds,
        case="worker_idle_residual_evacuation",
        stock=stock,
        injections=injections,
        round_settle_ticks=4,
    )
    analysis = analyze_production(
        outcome.artifacts,
        rounds,
        initial_stock={"iron-plate": 4, "iron-gear-wheel": 2},
        pool=pool,
    )
    assert analysis.accepted_jobs == 3
    assert dict(analysis.accepted_crafts) == {BELT: 2, GEAR: 1}
    assert dict(analysis.actual_crafts) == {BELT: 2, GEAR: 1}
    assert dict(analysis.excess_crafts) == {}
    assert all(not extra for extra in analysis.per_assignment_extra)
    assert dict(analysis.reconciliation) == {}
    assert analysis.peak_concurrent_workers == 2
    assignments = analysis.assignments
    assert [record.recipe for record in assignments] == [BELT, BELT, GEAR]
    first_gear_accept = assignments[2].accepted_tick

    ports = pool_ports_by_name(pool)
    rows = outcome.artifacts.trace.rows
    stock_port = ports["stock"]
    # Before the cleanup decision both machines hold the injected residual and the public
    # stock has no iron or gear.
    residual_rows = [
        row
        for row in rows
        if row.tick < first_gear_accept
        and _probe_inventory_count(row, "machine_0", "crafter_input", "iron-plate") == 1
        and _probe_inventory_count(row, "machine_1", "crafter_input", "iron-plate") == 1
        and item_map_from_row(row, stock_port).get("iron-plate", 0) == 0
        and item_map_from_row(row, stock_port).get("iron-gear-wheel", 0) == 0
    ]
    assert residual_rows
    # Both recipes clear while the workers are still busy, no ingredient demand is issued and
    # the trusted reporting identity delays any retag until the clean latch.
    for worker in range(2):
        cleared_rows = [
            row
            for row in rows
            if row.tick < first_gear_accept
            and _port_names(row, ports[f"recipe_{worker}"]) == set()
            and _probe_inventory_count(row, f"machine_{worker}", "crafter_input", "iron-plate") <= 1
        ]
        assert cleared_rows, worker
        assert all(not _port_names(row, ports[f"demand_{worker}"]) for row in cleared_rows), worker
    # Both plates reach the provider before the gear round is offered; no extra belt was made.
    recovery_row = next(
        row
        for row in rows
        if row.tick < first_gear_accept
        and item_map_from_row(row, stock_port).get("iron-plate", 0) == 2
        and item_map_from_row(row, stock_port).get("iron-gear-wheel", 0) == 0
    )
    assert recovery_row.tick < first_gear_accept
    assert item_map_from_row(recovery_row, stock_port).get("transport-belt", 0) == 4
    assert all(record.accepted_tick < recovery_row.tick for record in assignments[:2])
    assert all(
        _probe_inventory_count(recovery_row, f"machine_{worker}", "crafter_input", "iron-plate")
        == 0
        for worker in range(2)
    )
    # The later public gear job consumes the recovered plates and delivers the gear.
    final = rows[-1]
    assert dict(item_map_from_row(final, stock_port)) == {
        "iron-gear-wheel": 1,
        "transport-belt": 4,
    }
    for worker in range(2):
        assert final.probes[f"machine_{worker}"]["inventories"].get("crafter_input") == {}
        assert not final.probes[f"input_inserter_{worker}"]["fields"].get("held_stack")
        assert not final.probes[f"output_inserter_{worker}"]["fields"].get("held_stack")


def _feeder_hand_fixture(engine: EngineEnvironment, run_id: str):
    device = AssemblerDevice(
        separate_feed_enable=True,
        read_contents=True,
        read_feeder_hand=True,
        provider_prototype="passive-provider-chest",
    ).build()
    wanted = {"recipe", "enable", "feeder_enable", "feeder_contents"}
    ports: list[PortBinding] = []
    for bound in device.ports:
        if bound.spec.name not in wanted:
            continue
        endpoint = bound.endpoint
        signal = (
            None
            if bound.spec.signal is None
            else SignalRef(bound.spec.signal.kind, bound.spec.signal.name)
        )
        ports.append(
            PortBinding(
                bound.spec.name,
                bound.spec.direction.value,
                endpoint.entity_number,
                endpoint.connector_id,
                endpoint.wire.value,
                signal,
            )
        )
    schedule = [
        {"recipe": {"recipe:iron-gear-wheel:normal": 1}, "enable": 1, "feeder_enable": 1}
        for _ in range(10)
    ] + [
        {"recipe": {"recipe:iron-gear-wheel:normal": 1}, "enable": 1, "feeder_enable": 0}
        for _ in range(80)
    ]
    return make_fixture(
        case="worker_feeder_hand_drop",
        run_id=run_id,
        engine_version=engine.version,
        blueprint=device.blueprint_string(),
        ports=ports,
        driven_ports=["recipe", "enable", "feeder_enable"],
        schedule=schedule,
        record_rows=len(schedule) + 1,
        deadline_ticks=len(schedule) + 200,
        probes=[
            {
                "name": "machine",
                "entity": 5,
                "fields": ["recipe", "products_finished"],
                "inventories": ["crafter_input", "crafter_output"],
            },
            {"name": "requester", "entity": 16, "inventories": ["chest"]},
            {"name": "input_inserter", "entity": 17, "fields": ["held_stack"]},
        ],
        actions=[
            {
                "tick_index": 0,
                "kind": "insert_items",
                "entity": 16,
                "payload": {"item": "iron-plate", "count": 20, "inventory": "chest"},
            }
        ],
        research=RESEARCH,
    )


def test_feeder_hand_observes_held_item_after_disable(engine: EngineEnvironment) -> None:
    outcome = run_fixture(
        _feeder_hand_fixture(engine, new_run_id("worker_feeder_hand_drop")),
        engine=engine,
        timeout_seconds=240,
    )
    rows = outcome.artifacts.trace.rows
    # The schedule turns feeder_enable off at tick 10. The hand already holds a plate and
    # the machine is still empty; the hold-mode circuit observation and the live hand agree.
    delayed = [
        row
        for row in rows
        if row.index >= 10
        and row.probes["input_inserter"]["fields"].get("held_stack")
        and not row.probes["machine"]["inventories"].get("crafter_input")
    ]
    assert delayed
    assert any(
        row.probes["input_inserter"]["fields"]["held_stack"].get("name") == "iron-plate"
        for row in delayed
    )
    assert any(
        any(
            signal.get("name") == "iron-plate" and signal.get("count", 0) > 0
            for signal in row.outputs["feeder_contents"]["signals"]
        )
        for row in delayed
    )
    # A disabled inserter still completes its already-picked drop, so the latch guard must
    # wait for the hand itself rather than relying only on the enable signal.
    assert any(
        row.probes["machine"]["inventories"].get("crafter_input")
        and row.probes["machine"]["inventories"]["crafter_input"][0].get("name") == "iron-plate"
        and not row.probes["input_inserter"]["fields"].get("held_stack")
        for row in rows
    )
