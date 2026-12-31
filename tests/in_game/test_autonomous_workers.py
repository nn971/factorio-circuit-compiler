"""End-to-end autonomous worker production acceptance (real robots and assemblers)."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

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
    run_production,
)
from benchmarks.autonomous_mall.scheduler import DeterministicMallScheduler
from tools.factorio_test.archive import EngineEnvironment
from tools.factorio_test.compare import normalized_trace
from tools.factorio_test.launcher import RunOutcome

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
