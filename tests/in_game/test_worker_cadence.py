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
PLATES = CRAFTS * 2
GEAR = {"item:iron-gear-wheel:normal": 1}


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


def _baseline_fixture(engine: EngineEnvironment, run_id: str):
    device = AssemblerDevice(
        separate_feed_enable=True,
        read_contents=True,
        provider_prototype="passive-provider-chest",
    ).build()
    wanted = {"recipe", "enable", "feeder_enable"}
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
    schedule = [{"recipe": GEAR, "enable": 1, "feeder_enable": 1} for _ in range(2600)]
    return make_fixture(
        case="cadence_baseline",
        run_id=run_id,
        engine_version=engine.version,
        blueprint=device.blueprint_string(),
        ports=ports,
        driven_ports=["recipe", "enable", "feeder_enable"],
        schedule=schedule,
        record_rows=len(schedule) + 1,
        deadline_ticks=len(schedule) + 500,
        probes=[
            {
                "name": "machine",
                "entity": 5,
                "fields": ["products_finished", "crafting_progress"],
            }
        ],
        actions=[
            {
                "tick_index": 0,
                "kind": "insert_items",
                "entity": 16,
                "payload": {"item": "iron-plate", "count": PLATES, "inventory": "chest"},
            }
        ],
        research=RESEARCH,
    )


def _controlled_fixture(engine: EngineEnvironment, run_id: str, pool):
    fixture = build_production_fixture(
        pool,
        engine_version=engine.version,
        run_id=run_id,
        case="cadence_worker",
        rounds=(({"recipe:iron-gear-wheel:normal": CRAFTS},),),
        initial_stock={},
        robots=10,
        record_rows=5000,
        round_settle_ticks=4,
    )
    return replace(
        fixture,
        actions=(
            *fixture.actions,
            FixtureAction(
                tick_index=0,
                kind="insert_items",
                entity=pool.requester_entities[0],
                payload={"item": "iron-plate", "count": PLATES, "inventory": "chest"},
            ),
        ),
    )


def test_worker_control_adds_no_idle_ticks_to_stocked_craft_cadence(
    engine: EngineEnvironment,
) -> None:
    baseline = run_fixture(
        _baseline_fixture(engine, new_run_id("cadence_baseline")),
        engine=engine,
        timeout_seconds=300,
    )
    pool = build_worker_pool(1, trash_not_requested=False)
    controlled = run_fixture(
        _controlled_fixture(engine, new_run_id("cadence_worker"), pool),
        engine=engine,
        timeout_seconds=600,
    )
    baseline_ticks = _completion_ticks(baseline.artifacts, "machine")
    controlled_ticks = _completion_ticks(controlled.artifacts, "machine_0")
    assert len(baseline_ticks) >= CRAFTS
    assert len(controlled_ticks) >= CRAFTS
    baseline_ticks = baseline_ticks[:CRAFTS]
    controlled_ticks = controlled_ticks[:CRAFTS]
    baseline_intervals = [
        right - left for left, right in zip(baseline_ticks, baseline_ticks[1:], strict=False)
    ]
    controlled_intervals = [
        right - left for left, right in zip(controlled_ticks, controlled_ticks[1:], strict=False)
    ]
    # Exclude the first interval, which includes startup settling, and the final tail.
    assert baseline_intervals[1:-1] == controlled_intervals[1:-1]
    baseline_gaps = _zero_progress_gaps(baseline.artifacts, "machine", baseline_ticks)
    controlled_gaps = _zero_progress_gaps(controlled.artifacts, "machine_0", controlled_ticks)
    assert baseline_gaps[1:-1] == controlled_gaps[1:-1]
