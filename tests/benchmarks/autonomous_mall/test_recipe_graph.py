from __future__ import annotations

import pytest

from benchmarks.autonomous_mall.recipe_graph import (
    AmbiguousProducerError,
    InvalidRecipeOverrideError,
    ItemRecipe,
    MissingProducerError,
    RecipeCatalog,
    RecipeCycleError,
    build_recipe_dag,
)


def test_builds_topological_dag_to_explicit_raw_boundary() -> None:
    catalog = RecipeCatalog(
        [
            ItemRecipe("gear", "gear", 1, {"iron": 2}),
            ItemRecipe("engine", "engine", 1, {"gear": 1, "iron": 1}),
            ItemRecipe("machine", "machine", 1, {"engine": 2, "gear": 3}),
        ]
    )

    dag = build_recipe_dag(catalog, targets=["machine"], raw_items={"iron"})

    assert [recipe.name for recipe in dag.recipes] == ["gear", "engine", "machine"]
    assert dag.recipe_for("engine") is catalog.recipe_named("engine")
    assert dag.recipe_for("iron") is None
    assert dag.raw_items == frozenset({"iron"})
    assert dag.required_items == frozenset({"iron", "gear", "engine", "machine"})


def test_shared_ancestry_is_emitted_once() -> None:
    catalog = RecipeCatalog(
        [
            ItemRecipe("gear", "gear", 1, {"iron": 2}),
            ItemRecipe("a", "a", 1, {"gear": 1}),
            ItemRecipe("b", "b", 1, {"gear": 2}),
        ]
    )

    dag = build_recipe_dag(catalog, targets=["a", "b"], raw_items={"iron"})

    assert [recipe.name for recipe in dag.recipes] == ["gear", "a", "b"]


def test_same_name_recipe_is_canonical_when_multiple_producers_exist() -> None:
    catalog = RecipeCatalog(
        [
            ItemRecipe("gear", "gear", 1, {"iron": 2}),
            ItemRecipe("gear-from-scrap", "gear", 1, {"scrap": 3}),
        ]
    )

    dag = build_recipe_dag(
        catalog,
        targets=["gear"],
        raw_items={"iron", "scrap"},
    )

    assert [recipe.name for recipe in dag.recipes] == ["gear"]


def test_override_selects_noncanonical_recipe() -> None:
    catalog = RecipeCatalog(
        [
            ItemRecipe("gear", "gear", 1, {"iron": 2}),
            ItemRecipe("gear-from-scrap", "gear", 1, {"scrap": 3}),
        ]
    )

    dag = build_recipe_dag(
        catalog,
        targets=["gear"],
        raw_items={"iron", "scrap"},
        overrides={"gear": "gear-from-scrap"},
    )

    assert [recipe.name for recipe in dag.recipes] == ["gear-from-scrap"]


def test_ambiguous_producer_requires_override() -> None:
    catalog = RecipeCatalog(
        [
            ItemRecipe("gear-a", "gear", 1, {"iron": 2}),
            ItemRecipe("gear-b", "gear", 1, {"scrap": 3}),
        ]
    )

    with pytest.raises(AmbiguousProducerError, match="configure an override"):
        build_recipe_dag(catalog, targets=["gear"], raw_items={"iron", "scrap"})


def test_invalid_override_is_rejected() -> None:
    catalog = RecipeCatalog(
        [
            ItemRecipe("gear", "gear", 1, {"iron": 2}),
            ItemRecipe("circuit", "circuit", 1, {"copper": 3}),
        ]
    )

    with pytest.raises(InvalidRecipeOverrideError, match="produces 'circuit'"):
        build_recipe_dag(
            catalog,
            targets=["gear"],
            raw_items={"iron", "copper"},
            overrides={"gear": "circuit"},
        )


def test_unconfigured_leaf_is_not_silently_treated_as_raw() -> None:
    catalog = RecipeCatalog([ItemRecipe("gear", "gear", 1, {"iron": 2})])

    with pytest.raises(MissingProducerError, match="'iron'"):
        build_recipe_dag(catalog, targets=["gear"], raw_items=set())


def test_selected_recipe_cycle_is_reported() -> None:
    catalog = RecipeCatalog(
        [
            ItemRecipe("a", "a", 1, {"b": 1}),
            ItemRecipe("b", "b", 1, {"a": 1}),
        ]
    )

    with pytest.raises(RecipeCycleError, match="a -> b -> a"):
        build_recipe_dag(catalog, targets=["a"], raw_items=set())
