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


def _run_pool(engine: EngineEnvironment, pool, rounds, *, stock, case):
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
    )
    return run_fixture(fixture, engine=engine, timeout_seconds=900)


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
