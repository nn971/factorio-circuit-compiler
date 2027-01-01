"""Catalogue metadata and independent demand-expansion tests for the M controller."""

from __future__ import annotations

import pytest

from benchmarks.autonomous_mall.controller import (
    build_catalogue_metadata,
    reference_demand,
    reference_dispatch_offers,
)
from benchmarks.autonomous_mall.fast_splitter import CATALOG
from benchmarks.autonomous_mall.recipe_graph import (
    ItemRecipe,
    RecipeCatalog,
    RecipeCycleError,
)
from benchmarks.autonomous_mall.scheduler import DeterministicMallScheduler

RAW = frozenset({"iron-plate", "copper-plate"})


def _metadata(catalog=CATALOG, *, raw=RAW, worker_count=2, max_batch_crafts=128):
    return build_catalogue_metadata(
        catalog,
        raw_items=raw,
        worker_count=worker_count,
        max_batch_crafts=max_batch_crafts,
    )


def test_full_six_recipe_catalogue_ranks_are_prerequisite_first() -> None:
    metadata = _metadata()
    assert metadata.recipe_ranks == {
        "copper-cable": 1,
        "iron-gear-wheel": 2,
        "electronic-circuit": 3,
        "transport-belt": 4,
        "splitter": 5,
        "fast-splitter": 6,
    }
    assert metadata.recipe_yields == {
        "copper-cable": 2,
        "iron-gear-wheel": 1,
        "electronic-circuit": 1,
        "transport-belt": 2,
        "splitter": 1,
        "fast-splitter": 1,
    }
    assert metadata.raw_items == RAW
    assert metadata.max_target_count > 100


def test_reference_demand_matches_deterministic_scheduler_at_settled_snapshots() -> None:
    metadata = _metadata()
    scheduler = DeterministicMallScheduler(CATALOG, worker_count=2, max_batch_crafts=128)
    cases = [
        ({"fast-splitter": 5}, {"iron-plate": 230, "copper-plate": 113}),
        ({"fast-splitter": 1}, {}),
        (
            {"fast-splitter": 1},
            {
                "iron-plate": 46,
                "copper-plate": 23,
                "copper-cable": 3,
                "iron-gear-wheel": 2,
            },
        ),
        ({"splitter": 1, "fast-splitter": 1}, {"iron-plate": 400, "copper-plate": 200}),
    ]
    for target, stock in cases:
        planned, _demand, _shortage = reference_demand(metadata, target, stock)
        plan = scheduler.plan(targets=target, stock=stock)
        assert {name: count for name, count in planned.items() if count} == dict(
            plan.planned_crafts
        )
    lean, _demand, shortage = reference_demand(
        metadata, {"fast-splitter": 5}, {"iron-plate": 230, "copper-plate": 113}
    )
    assert not shortage
    assert {name: count for name, count in lean.items() if count} == {
        "copper-cable": 113,
        "iron-gear-wheel": 60,
        "electronic-circuit": 75,
        "transport-belt": 10,
        "splitter": 5,
        "fast-splitter": 5,
    }


def test_odd_cable_demand_rounds_up_and_reports_raw_shortage() -> None:
    metadata = _metadata()
    planned, demand, shortage = reference_demand(metadata, {"copper-cable": 5}, {"copper-plate": 2})
    assert planned["copper-cable"] == 3
    assert demand["copper-plate"] == 3
    assert shortage == {"copper-plate": 1}


def test_reference_dispatch_offers_match_funded_forward_rank_sequences() -> None:
    metadata = _metadata()
    assert reference_dispatch_offers(
        metadata,
        {"fast-splitter": 5},
        {"iron-plate": 230, "copper-plate": 113},
    ) == (
        ("copper-cable", 113),
        ("iron-gear-wheel", 60),
    )
    assert reference_dispatch_offers(
        metadata,
        {"fast-splitter": 1},
        {
            "iron-plate": 46,
            "copper-plate": 23,
            "copper-cable": 3,
            "iron-gear-wheel": 2,
        },
    ) == (
        ("copper-cable", 21),
        ("iron-gear-wheel", 10),
        ("electronic-circuit", 1),
        ("transport-belt", 2),
    )
    assert reference_dispatch_offers(
        metadata,
        {"copper-cable": 200, "iron-gear-wheel": 1, "electronic-circuit": 1},
        {"copper-plate": 100, "iron-plate": 3, "copper-cable": 3},
    ) == (
        ("copper-cable", 100),
        ("iron-gear-wheel", 1),
        ("electronic-circuit", 1),
    )


def test_reference_dispatch_offers_split_by_batch_cap_and_stop_at_budget() -> None:
    catalog = RecipeCatalog([ItemRecipe("widget-maker", "widget", 1, {"ore": 1})])
    metadata = build_catalogue_metadata(
        catalog,
        raw_items={"ore"},
        worker_count=2,
        max_batch_crafts=8,
    )
    assert reference_dispatch_offers(
        metadata,
        {"widget": 20},
        {"ore": 20},
        max_batch_crafts=8,
    ) == (
        ("widget-maker", 8),
        ("widget-maker", 8),
        ("widget-maker", 4),
    )
    assert reference_dispatch_offers(
        metadata,
        {"widget": 20},
        {"ore": 10},
        max_batch_crafts=8,
    ) == (
        ("widget-maker", 8),
        ("widget-maker", 2),
    )


def test_five_belts_share_gear_and_raw_demand() -> None:
    metadata = _metadata()
    planned, demand, shortage = reference_demand(metadata, {"transport-belt": 5}, {})
    assert planned["transport-belt"] == 3
    assert planned["iron-gear-wheel"] == 3
    assert demand["iron-plate"] == 9
    assert shortage == {"iron-plate": 9}


def test_shared_dependency_is_rounded_once_after_all_consumers() -> None:
    metadata = _metadata()
    planned, _demand, _shortage = reference_demand(
        metadata, {"splitter": 1, "fast-splitter": 1}, {}
    )
    # Splitters and fast splitters share electronic circuits and gears. Cable rounding is after
    # both consumers contribute (fast splitter + splitter + belt demands).
    assert planned["copper-cable"] == 30
    assert planned["iron-gear-wheel"] == 14
    assert planned["electronic-circuit"] == 20


def test_synthetic_catalogue_with_recipe_name_different_from_product() -> None:
    catalog = RecipeCatalog(
        [
            ItemRecipe("widget-maker", "widget", 1, {"gadget": 2, "ore": 1}),
            ItemRecipe("gadget-press", "gadget", 3, {"ore": 2}),
        ]
    )
    metadata = build_catalogue_metadata(
        catalog, raw_items={"ore"}, worker_count=2, max_batch_crafts=8
    )
    assert metadata.recipe_ranks == {"gadget-press": 1, "widget-maker": 2}
    assert metadata.recipe_yields == {"gadget-press": 3, "widget-maker": 1}
    assert metadata.item_ranks == {"gadget": 1, "widget": 2}
    planned, demand, shortage = reference_demand(metadata, {"widget": 1}, {"ore": 1})
    assert planned == {"gadget-press": 1, "widget-maker": 1}
    assert demand["ore"] == 3
    assert shortage == {"ore": 2}


def test_second_dag_with_different_ordering_and_deeper_shared_branch() -> None:
    catalog = RecipeCatalog(
        [
            ItemRecipe("zulu", "zulu", 1, {"zebra": 1}),
            ItemRecipe("zebra", "zebra", 2, {"ore": 1}),
            ItemRecipe("alpha", "alpha", 1, {"ore": 1}),
        ]
    )
    metadata = build_catalogue_metadata(
        catalog, raw_items={"ore"}, worker_count=2, max_batch_crafts=4
    )
    # Depth 1 recipes first; ties break by recipe name.
    assert metadata.recipe_ranks == {"alpha": 1, "zebra": 2, "zulu": 3}
    planned, demand, shortage = reference_demand(metadata, {"zulu": 2, "alpha": 1}, {})
    assert planned == {"zulu": 2, "zebra": 1, "alpha": 1}
    assert demand["ore"] == 2
    assert shortage == {"ore": 2}


def test_catalogue_validation_rejects_cycles_missing_and_ambiguous_producers() -> None:
    cycle = RecipeCatalog(
        [
            ItemRecipe("a-maker", "a", 1, {"b": 1}),
            ItemRecipe("b-maker", "b", 1, {"a": 1}),
        ]
    )
    with pytest.raises(RecipeCycleError):
        build_catalogue_metadata(cycle, raw_items=frozenset(), worker_count=2)
    missing = RecipeCatalog([ItemRecipe("a-maker", "a", 1, {"ghost": 1})])
    with pytest.raises(ValueError):
        build_catalogue_metadata(missing, raw_items={"ore"}, worker_count=2)
    ambiguous = RecipeCatalog(
        [
            ItemRecipe("a-one", "a", 1, {"ore": 1}),
            ItemRecipe("a-two", "a", 1, {"ore": 2}),
        ]
    )
    with pytest.raises(ValueError, match="one canonical recipe per product"):
        build_catalogue_metadata(ambiguous, raw_items={"ore"}, worker_count=2)


def test_catalogue_validation_rejects_nonintegral_and_unsafe_configurations() -> None:
    from fractions import Fraction

    broken = RecipeCatalog([ItemRecipe("a-maker", "a", Fraction(3, 2), {"ore": 1})])
    with pytest.raises(ValueError, match="integral"):
        build_catalogue_metadata(broken, raw_items={"ore"}, worker_count=2)
    unsafe = RecipeCatalog([ItemRecipe("a-maker", "a", 1, {"ore": 2_000_000_000})])
    with pytest.raises(ValueError, match="safe signed 32-bit range"):
        build_catalogue_metadata(unsafe, raw_items={"ore"}, worker_count=2)
