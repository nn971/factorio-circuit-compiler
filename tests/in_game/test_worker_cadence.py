"""Worker control must not insert idle ticks into a continuously supplied craft cadence."""

from __future__ import annotations

from dataclasses import replace

import pytest

from benchmarks.autonomous_mall.pool import build_worker_pool
from benchmarks.autonomous_mall.production import RESEARCH, build_production_fixture
from factorio_circuit.devices import AssemblerDevice
from tools.factorio_test.archive import EngineEnvironment
from tools.factorio_test.blueprints import make_fixture
from tools.factorio_test.fixture import FixtureAction, PortBinding, SignalRef
from tools.factorio_test.launcher import new_run_id, run_fixture
from tools.factorio_test.records import RunArtifacts

pytestmark = pytest.mark.acceptance

CRAFTS = 30
GEAR_RECIPE = {"recipe:iron-gear-wheel:normal": 1}
CABLE_RECIPE = {"recipe:copper-cable:normal": 1}
FEED_RESEARCH = (*RESEARCH, "bulk-inserter")


def _completion_ticks(artifacts: RunArtifacts, probe_name: str) -> list[int]:
    ticks: list[int] = []
    previous = 0
    for row in artifacts.trace.rows:
        value = int(row.probes[probe_name]["fields"]["products_finished"])
        for _ in range(value - previous):
            ticks.append(row.index)
        previous = value
    return ticks


def _zero_progress_gaps(artifacts: RunArtifacts, probe_name: str, ticks: list[int]) -> list[int]:
    gaps: list[int] = []
    for left, right in zip(ticks, ticks[1:], strict=False):
        gaps.append(
            sum(
                1
                for index in range(left + 1, right)
                if float(
                    artifacts.trace.rows[index].probes[probe_name]["fields"]["crafting_progress"]
                )
                == 0.0
            )
        )
    return gaps


def _pickup_events(artifacts: RunArtifacts, probe_name: str) -> list[tuple[int, int]]:
    events: list[tuple[int, int]] = []
    present = False
    for row in artifacts.trace.rows:
        stack = row.probes[probe_name]["fields"].get("held_stack") or {}
        count = int(stack.get("count", 0)) if isinstance(stack, dict) else 0
        if count > 0 and not present:
            events.append((row.index, count))
        present = count > 0
    return events


def _interior(intervals: list[int]) -> list[int]:
    return intervals[1:-1]


def _baseline_fixture(
    engine: EngineEnvironment,
    run_id: str,
    *,
    recipe: dict[str, int],
    plate_item: str,
    plates: int,
    case: str,
    research: tuple[str, ...] = RESEARCH,
):
    device = AssemblerDevice(
        separate_feed_enable=True,
        read_contents=True,
        read_feeder_hand=True,
        trash_not_requested=False,
        provider_prototype="passive-provider-chest",
    ).build()
    wanted = {"recipe", "enable", "feeder_enable", "requester_demand"}
    ports = []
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
    demand = {f"item:{plate_item}:normal": plates}
    schedule = [
        {
            "recipe": recipe,
            "enable": 1,
            "feeder_enable": 1,
            "requester_demand": demand,
        }
        for _ in range(2600)
    ]
    return make_fixture(
        case=case,
        run_id=run_id,
        engine_version=engine.version,
        blueprint=device.blueprint_string(),
        ports=ports,
        driven_ports=["recipe", "enable", "feeder_enable", "requester_demand"],
        schedule=schedule,
        record_rows=len(schedule) + 1,
        deadline_ticks=len(schedule) + 500,
        probes=[
            {
                "name": "machine",
                "entity": 5,
                "fields": ["recipe", "products_finished", "crafting_progress"],
                "inventories": ["crafter_input", "crafter_output"],
            },
            {"name": "requester", "entity": 16, "inventories": ["chest"]},
            {"name": "input_inserter", "entity": 17, "fields": ["held_stack"]},
        ],
        actions=[
            {
                "tick_index": 20,
                "kind": "insert_items",
                "entity": 16,
                "payload": {"item": plate_item, "count": plates, "inventory": "chest"},
            }
        ],
        research=research,
    )


def _controlled_fixture(
    engine: EngineEnvironment,
    run_id: str,
    pool,
    *,
    offer: dict[str, int],
    plate_item: str,
    plates: int,
    case: str,
    research: tuple[str, ...] = RESEARCH,
):
    fixture = build_production_fixture(
        pool,
        engine_version=engine.version,
        run_id=run_id,
        case=case,
        rounds=((offer,),),
        initial_stock={},
        robots=10,
        record_rows=5000,
        round_settle_ticks=4,
        research=research,
    )
    return replace(
        fixture,
        actions=(
            *fixture.actions,
            FixtureAction(
                tick_index=0,
                kind="insert_items",
                entity=pool.requester_entities[0],
                payload={"item": plate_item, "count": plates, "inventory": "chest"},
            ),
        ),
    )


def _run_pair(
    engine: EngineEnvironment,
    *,
    recipe: dict[str, int],
    offer: dict[str, int],
    plate_item: str,
    plates: int,
    tag: str,
    research: tuple[str, ...] = RESEARCH,
):
    baseline = run_fixture(
        _baseline_fixture(
            engine,
            new_run_id(f"cadence_{tag}_baseline"),
            recipe=recipe,
            plate_item=plate_item,
            plates=plates,
            case=f"cadence_{tag}_baseline",
            research=research,
        ),
        engine=engine,
        timeout_seconds=300,
    )
    pool = build_worker_pool(1, trash_not_requested=False)
    controlled = run_fixture(
        _controlled_fixture(
            engine,
            new_run_id(f"cadence_{tag}_worker"),
            pool,
            offer=offer,
            plate_item=plate_item,
            plates=plates,
            case=f"cadence_{tag}_worker",
            research=research,
        ),
        engine=engine,
        timeout_seconds=600,
    )
    return baseline, controlled


def test_worker_control_adds_no_idle_ticks_to_stocked_gear_cadence(
    engine: EngineEnvironment,
) -> None:
    baseline, controlled = _run_pair(
        engine,
        recipe=GEAR_RECIPE,
        offer={"recipe:iron-gear-wheel:normal": CRAFTS},
        plate_item="iron-plate",
        plates=CRAFTS * 2,
        tag="gear",
    )
    baseline_ticks = _completion_ticks(baseline.artifacts, "machine")[:CRAFTS]
    controlled_ticks = _completion_ticks(controlled.artifacts, "machine_0")[:CRAFTS]
    assert len(baseline_ticks) == CRAFTS
    assert len(controlled_ticks) == CRAFTS
    baseline_intervals = [
        right - left for left, right in zip(baseline_ticks, baseline_ticks[1:], strict=False)
    ]
    controlled_intervals = [
        right - left for left, right in zip(controlled_ticks, controlled_ticks[1:], strict=False)
    ]
    # Exclude the first interval, which includes startup settling, and the final tail.
    assert _interior(baseline_intervals) == _interior(controlled_intervals)
    assert set(_interior(baseline_intervals)) == {48}

    baseline_gaps = _zero_progress_gaps(baseline.artifacts, "machine", baseline_ticks)
    controlled_gaps = _zero_progress_gaps(controlled.artifacts, "machine_0", controlled_ticks)
    assert _interior(baseline_gaps) == _interior(controlled_gaps)
    assert set(_interior(baseline_gaps)) == {23}

    baseline_pickups = _pickup_events(baseline.artifacts, "input_inserter")[: CRAFTS * 2]
    controlled_pickups = _pickup_events(controlled.artifacts, "input_inserter_0")[: CRAFTS * 2]
    assert len(baseline_pickups) == CRAFTS * 2
    assert len(controlled_pickups) == CRAFTS * 2
    assert all(count == 1 for _tick, count in baseline_pickups)
    assert all(count == 1 for _tick, count in controlled_pickups)
    baseline_pickup_ticks = [tick for tick, _count in baseline_pickups]
    controlled_pickup_ticks = [tick for tick, _count in controlled_pickups]
    baseline_pickup_intervals = [
        right - left
        for left, right in zip(baseline_pickup_ticks, baseline_pickup_ticks[1:], strict=False)
    ]
    controlled_pickup_intervals = [
        right - left
        for left, right in zip(controlled_pickup_ticks, controlled_pickup_ticks[1:], strict=False)
    ]
    # One plate per 24-tick inserter cycle; a gear needs two plates, hence the 48-tick
    # completion spacing. The worker control matches the continuous-enable feeder cadence.
    assert set(_interior(baseline_pickup_intervals)) == {24}
    assert set(_interior(controlled_pickup_intervals)) == {24}


def test_feed_sufficient_single_input_control_matches_free_running(
    engine: EngineEnvironment,
) -> None:
    baseline, controlled = _run_pair(
        engine,
        recipe=CABLE_RECIPE,
        offer={"recipe:copper-cable:normal": CRAFTS},
        plate_item="copper-plate",
        plates=CRAFTS,
        tag="cable",
        research=FEED_RESEARCH,
    )
    baseline_ticks = _completion_ticks(baseline.artifacts, "machine")[:CRAFTS]
    controlled_ticks = _completion_ticks(controlled.artifacts, "machine_0")[:CRAFTS]
    assert len(baseline_ticks) == CRAFTS
    assert len(controlled_ticks) == CRAFTS
    baseline_intervals = [
        right - left for left, right in zip(baseline_ticks, baseline_ticks[1:], strict=False)
    ]
    controlled_intervals = [
        right - left for left, right in zip(controlled_ticks, controlled_ticks[1:], strict=False)
    ]
    assert _interior(baseline_intervals) == _interior(controlled_intervals)
    assert set(_interior(baseline_intervals)) == {24}

    baseline_gaps = _zero_progress_gaps(baseline.artifacts, "machine", baseline_ticks)
    controlled_gaps = _zero_progress_gaps(controlled.artifacts, "machine_0", controlled_ticks)
    assert _interior(baseline_gaps) == _interior(controlled_gaps)
    assert set(_interior(baseline_gaps)) == {0}

    baseline_pickups = _pickup_events(baseline.artifacts, "input_inserter")
    controlled_pickups = _pickup_events(controlled.artifacts, "input_inserter_0")
    assert len(baseline_pickups) >= CRAFTS // 2
    assert len(controlled_pickups) >= CRAFTS // 2
    assert all(count >= 2 for _tick, count in baseline_pickups)
    assert all(count >= 2 for _tick, count in controlled_pickups)
    # With bulk-inserter capacity research a pickup carries at least two plates, so the
    # feeder can stay ahead of the single-input recipe even when the machine input buffer
    # backpressures some pickup cycles. The absence of interior zero-progress gaps is the
    # feed-sufficient condition; the gear control above is the 24-tick pickup-limited case.
    assert sum(count for _tick, count in baseline_pickups) >= CRAFTS
    assert sum(count for _tick, count in controlled_pickups) >= CRAFTS
