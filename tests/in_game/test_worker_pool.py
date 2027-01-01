"""Real-engine worker-pool protocol, batch and idle-slot tests."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from benchmarks.autonomous_mall.pool import build_worker_pool
from benchmarks.autonomous_mall.production import (
    ROBOT_COUNT,
    analyze_production,
    build_production_fixture,
    pool_ports_by_name,
)
from tools.factorio_test.archive import EngineEnvironment
from tools.factorio_test.compare import observed_port_map, scalar_value
from tools.factorio_test.launcher import new_run_id, run_fixture

pytestmark = pytest.mark.acceptance


def _accepted_owners(artifacts, pool) -> dict[tuple[int, int], int]:
    ports = pool_ports_by_name(pool)
    accepted = ports["accepted"]
    owner = ports["owner"]
    result: dict[tuple[int, int], int] = {}
    for row in artifacts.trace.rows:
        sequence = row.raw.get("sequence")
        if not isinstance(sequence, Mapping):
            continue
        if sequence.get("phase") != "offer_accept":
            continue
        if scalar_value(observed_port_map(row, "output", accepted), accepted) < 1:
            continue
        key = (int(sequence["round"]), int(sequence["offer"]))
        result.setdefault(key, scalar_value(observed_port_map(row, "output", owner), owner) - 1)
    return result


def _run_pool(
    engine: EngineEnvironment,
    pool,
    rounds,
    *,
    stock,
    case,
    round_slot_reuse: bool = False,
):
    fixture = build_production_fixture(
        pool,
        engine_version=engine.version,
        run_id=new_run_id(case),
        case=case,
        rounds=rounds,
        initial_stock=stock,
        robots=ROBOT_COUNT,
        record_rows=30_000,
        round_settle_ticks=4,
        round_slot_reuse=round_slot_reuse,
    )
    return run_fixture(fixture, engine=engine, timeout_seconds=900)


def _input_scalar(row, port) -> int:
    return scalar_value(observed_port_map(row, "input", port), port)


def _native_finish_ticks(artifacts, worker: int, recipe: str) -> list[int]:
    ticks: list[int] = []
    previous = 0
    for row in artifacts.trace.rows:
        fields = row.probes[f"machine_{worker}"]["fields"]
        value = int(fields["products_finished"])
        if value > previous and fields.get("recipe") == recipe:
            ticks.extend([int(row.tick)] * (value - previous))
        previous = value
    return ticks


def test_single_worker_batches_1_2_10_switch_and_rearm(engine: EngineEnvironment) -> None:
    pool = build_worker_pool(1)
    rounds = (
        ({"recipe:iron-gear-wheel:normal": 1},),
        ({"recipe:iron-gear-wheel:normal": 2},),
        ({"recipe:copper-cable:normal": 10},),
    )
    stock = {"iron-plate": 40, "copper-plate": 20}
    outcome = _run_pool(engine, pool, rounds, stock=stock, case="worker_pool_batches")
    analysis = analyze_production(outcome.artifacts, rounds, initial_stock=stock, pool=pool)
    assert analysis.accepted_jobs == 3
    assert analysis.accepted_crafts == {"iron-gear-wheel": 3, "copper-cable": 10}
    assert analysis.actual_crafts == {"iron-gear-wheel": 3, "copper-cable": 10}
    assert all(not extra for extra in analysis.per_assignment_extra)
    assert analysis.peak_concurrent_workers == 1
    assert analysis.robots_available == analysis.robots_total == ROBOT_COUNT
    assert dict(analysis.reconciliation) == {}
    assert analysis.final_public_stock == {
        "iron-gear-wheel": 3,
        "copper-cable": 20,
        "iron-plate": 34,
        "copper-plate": 10,
    }
    assert len(analysis.round_boundary_stocks) == 3
    assert all(
        isinstance(meta, dict) and meta.get("trash_not_requested") is True
        for meta in analysis.final_requester_trash
    )


def test_two_workers_overlap_and_reuse_idle_slot(engine: EngineEnvironment) -> None:
    pool = build_worker_pool(2)
    rounds = (
        (
            {"recipe:iron-gear-wheel:normal": 2},
            {"recipe:copper-cable:normal": 4},
        ),
        ({"recipe:iron-gear-wheel:normal": 2},),
    )
    stock = {"iron-plate": 20, "copper-plate": 10}
    outcome = _run_pool(engine, pool, rounds, stock=stock, case="worker_pool_reuse")
    analysis = analyze_production(outcome.artifacts, rounds, initial_stock=stock, pool=pool)
    assert analysis.accepted_jobs == 3
    assert analysis.accepted_crafts == {"iron-gear-wheel": 4, "copper-cable": 4}
    assert analysis.actual_crafts == {"iron-gear-wheel": 4, "copper-cable": 4}
    assert all(not extra for extra in analysis.per_assignment_extra)
    assert analysis.peak_concurrent_workers == 2
    assert dict(analysis.reconciliation) == {}
    owners = _accepted_owners(outcome.artifacts, pool)
    round_one = {owners[(1, 1)], owners[(1, 2)]}
    assert round_one == {0, 1}
    assert owners[(2, 1)] in {0, 1}
    assert len(analysis.round_boundary_stocks) == 2


def test_two_workers_reuse_slot_while_first_job_is_stalled(
    engine: EngineEnvironment,
) -> None:
    pool = build_worker_pool(2)
    rounds = (
        (
            {"recipe:transport-belt:normal": 10},
            {"recipe:copper-cable:normal": 10},
            {"recipe:iron-gear-wheel:normal": 10},
        ),
    )
    stock = {"iron-plate": 60, "copper-plate": 20}
    outcome = _run_pool(
        engine,
        pool,
        rounds,
        stock=stock,
        case="worker_pool_reuse_stalled",
        round_slot_reuse=True,
    )
    analysis = analyze_production(outcome.artifacts, rounds, initial_stock=stock, pool=pool)
    assert analysis.accepted_crafts == {
        "transport-belt": 10,
        "copper-cable": 10,
        "iron-gear-wheel": 10,
    }
    assert analysis.actual_crafts == analysis.accepted_crafts
    assert analysis.peak_concurrent_workers == 2
    assert dict(analysis.reconciliation) == {}
    assert all(not extra for extra in analysis.per_assignment_extra)
    first, second, third = analysis.assignments
    assert [first.recipe, second.recipe, third.recipe] == [
        "transport-belt",
        "copper-cable",
        "iron-gear-wheel",
    ]
    assert second.worker != first.worker
    assert third.worker == second.worker
    assert second.ready_tick is not None
    assert first.ready_tick is not None
    assert second.ready_tick <= third.accepted_tick
    assert third.accepted_tick < first.ready_tick
    first_finish = _native_finish_ticks(outcome.artifacts, first.worker, first.recipe)
    assert first_finish
    assert third.accepted_tick < first_finish[-1]

    ports = pool_ports_by_name(pool)
    rows = outcome.artifacts.trace.rows
    payload_rows = [
        row
        for row in rows
        if isinstance(row.raw.get("sequence"), Mapping)
        and row.raw["sequence"].get("phase") == "offer_payload"
    ]
    expected = [
        {"recipe:transport-belt:normal": 10},
        {"recipe:copper-cable:normal": 10},
        {"recipe:iron-gear-wheel:normal": 10},
    ]
    assert len(payload_rows) == len(expected)
    for index, (row, offer) in enumerate(zip(payload_rows, expected, strict=True)):
        row_index = row.index
        assert _input_scalar(row, ports["request"]) == 0
        assert _input_scalar(row, ports["valid"]) == 0
        assert observed_port_map(row, "input", ports["offer"]) == offer
        valid_row = next(
            candidate
            for candidate in rows[row_index + 1 :]
            if _input_scalar(candidate, ports["valid"]) > 0
        )
        assert valid_row.index > row_index
        assert _input_scalar(valid_row, ports["request"]) > 0
        assert observed_port_map(valid_row, "input", ports["offer"]) == offer
        if index:
            gap = rows[payload_rows[index - 1].index + 1 : row_index]
            assert any(
                _input_scalar(gap_row, ports["request"]) == 0
                and _input_scalar(gap_row, ports["valid"]) == 0
                and scalar_value(
                    observed_port_map(gap_row, "output", ports["accepted"]),
                    ports["accepted"],
                )
                == 0
                for gap_row in gap
            )
    for row in rows:
        accepted = sum(
            scalar_value(
                observed_port_map(row, "output", ports[f"accepted_{worker}"]),
                ports[f"accepted_{worker}"],
            )
            for worker in (0, 1)
        )
        assert accepted <= 1
        assert (
            scalar_value(
                observed_port_map(row, "output", ports["accepted"]),
                ports["accepted"],
            )
            <= 1
        )


def test_four_workers_accept_concurrently_and_finish_out_of_order(
    engine: EngineEnvironment,
) -> None:
    pool = build_worker_pool(4)
    rounds = (
        (
            {"recipe:iron-gear-wheel:normal": 60},
            {"recipe:copper-cable:normal": 20},
            {"recipe:iron-gear-wheel:normal": 20},
            {"recipe:copper-cable:normal": 5},
        ),
    )
    stock = {"iron-plate": 200, "copper-plate": 25}
    outcome = _run_pool(engine, pool, rounds, stock=stock, case="worker_pool_four_workers")
    analysis = analyze_production(outcome.artifacts, rounds, initial_stock=stock, pool=pool)
    assert analysis.accepted_jobs == 4
    assert analysis.accepted_crafts == {"iron-gear-wheel": 80, "copper-cable": 25}
    assert analysis.actual_crafts == analysis.accepted_crafts
    assert all(not extra for extra in analysis.per_assignment_extra)
    assert dict(analysis.reconciliation) == {}
    assert analysis.peak_concurrent_workers == 4
    assert analysis.robots_available == analysis.robots_total == ROBOT_COUNT
    assert len(analysis.round_boundary_stocks) == 1
    assert all(
        isinstance(meta, dict) and meta.get("trash_not_requested") is True
        for meta in analysis.final_requester_trash
    )
    owners = _accepted_owners(outcome.artifacts, pool)
    assert {owners[(1, offer)] for offer in range(1, 5)} == {0, 1, 2, 3}
    assert [record.recipe for record in analysis.assignments] == [
        "iron-gear-wheel",
        "copper-cable",
        "iron-gear-wheel",
        "copper-cable",
    ]
    assert [record.assigned_crafts for record in analysis.assignments] == [60, 20, 20, 5]
    first = analysis.assignments[0]
    last = analysis.assignments[-1]
    first_finish = _native_finish_ticks(outcome.artifacts, first.worker, first.recipe)
    last_finish = _native_finish_ticks(outcome.artifacts, last.worker, last.recipe)
    assert len(first_finish) == 60
    assert len(last_finish) == 5
    # All four workers captured before the first job finished, and the last accepted short
    # job finished before the first accepted long job.
    assert last.accepted_tick < first_finish[0]
    assert last_finish[-1] < first_finish[-1]
    for record in analysis.assignments:
        assert record.ready_tick is not None
        assert record.ready_tick > record.accepted_tick
    final = outcome.artifacts.trace.rows[-1]
    for index in range(4):
        machine = final.probes[f"machine_{index}"]["inventories"]
        requester = final.probes[f"requester_{index}"]["inventories"]
        assert machine.get("crafter_input") == {}
        assert machine.get("crafter_output") == {}
        assert requester.get("chest") == {}
        assert not final.probes[f"input_inserter_{index}"]["fields"].get("held_stack")
        assert not final.probes[f"output_inserter_{index}"]["fields"].get("held_stack")
