"""Canonical acyclic recipes for deterministic single-product workloads."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from types import MappingProxyType

Amount = Fraction


class RecipeGraphError(RuntimeError):
    """Base class for canonical recipe-graph construction failures."""


class MissingProducerError(RecipeGraphError):
    """An item outside the configured raw boundary has no supported producer."""


class AmbiguousProducerError(RecipeGraphError):
    """An item has multiple supported producers and no canonical choice."""


class RecipeCycleError(RecipeGraphError):
    """The selected canonical recipes contain a dependency cycle."""


class InvalidRecipeOverrideError(RecipeGraphError):
    """A recipe override does not produce the item it was assigned to."""


@dataclass(frozen=True)
class ItemRecipe:
    """Exact output and ingredient quantities for one craft."""

    name: str
    product: str
    product_amount: Amount
    ingredients: Mapping[str, Amount]

    def __post_init__(self) -> None:
        product_amount = Fraction(self.product_amount)
        if product_amount <= 0:
            raise ValueError("product_amount must be positive")
        ingredients = {
            item: Fraction(amount) for item, amount in self.ingredients.items() if Fraction(amount)
        }
        if any(amount < 0 for amount in ingredients.values()):
            raise ValueError("ingredient amounts must be non-negative")
        object.__setattr__(self, "product_amount", product_amount)
        object.__setattr__(self, "ingredients", MappingProxyType(ingredients))


class RecipeCatalog:
    """Supported item recipes indexed by recipe name and product item."""

    def __init__(self, recipes: Sequence[ItemRecipe]) -> None:
        by_name: dict[str, ItemRecipe] = {}
        producers: dict[str, list[ItemRecipe]] = {}
        for recipe in recipes:
            if recipe.name in by_name:
                raise ValueError(f"duplicate recipe name: {recipe.name}")
            by_name[recipe.name] = recipe
            producers.setdefault(recipe.product, []).append(recipe)

        self._recipes = tuple(sorted(by_name.values(), key=lambda recipe: recipe.name))
        self._by_name = MappingProxyType(by_name)
        self._producers = MappingProxyType(
            {
                item: tuple(sorted(values, key=lambda recipe: recipe.name))
                for item, values in producers.items()
            }
        )

    @property
    def recipes(self) -> tuple[ItemRecipe, ...]:
        return self._recipes

    def recipe_named(self, name: str) -> ItemRecipe:
        try:
            return self._by_name[name]
        except KeyError as exc:
            raise KeyError(f"unknown recipe: {name}") from exc

    def producers_of(self, item: str) -> tuple[ItemRecipe, ...]:
        return self._producers.get(item, ())

    def select_producer(
        self,
        item: str,
        *,
        overrides: Mapping[str, str] | None = None,
    ) -> ItemRecipe:
        """Select the canonical producer for ``item``.

        Policy is deliberately small and deterministic:

        1. An explicit ``item -> recipe-name`` override wins.
        2. If exactly one supported recipe produces the item, use it.
        3. If several recipes exist and exactly one has the same prototype name as
           the item, use that conventional Factorio recipe.
        4. Otherwise require an override.

        This keeps multi-recipe policy outside the graph core while making ordinary
        vanilla-style recipe sets convenient.
        """

        if overrides and item in overrides:
            recipe_name = overrides[item]
            try:
                recipe = self.recipe_named(recipe_name)
            except KeyError as exc:
                raise InvalidRecipeOverrideError(
                    f"override for {item!r} names unknown recipe {recipe_name!r}"
                ) from exc
            if recipe.product != item:
                raise InvalidRecipeOverrideError(
                    f"override recipe {recipe_name!r} produces {recipe.product!r}, not {item!r}"
                )
            return recipe

        producers = self.producers_of(item)
        if not producers:
            raise MissingProducerError(f"no supported recipe produces {item!r}")
        if len(producers) == 1:
            return producers[0]

        same_name = tuple(recipe for recipe in producers if recipe.name == item)
        if len(same_name) == 1:
            return same_name[0]

        names = ", ".join(recipe.name for recipe in producers)
        raise AmbiguousProducerError(
            f"multiple recipes produce {item!r}: {names}; configure an override"
        )


@dataclass(frozen=True)
class RecipeDAG:
    """Canonical dependency DAG ordered from raw-side recipes to final recipes."""

    targets: tuple[str, ...]
    raw_items: frozenset[str]
    recipes: tuple[ItemRecipe, ...]

    def __post_init__(self) -> None:
        by_product = {recipe.product: recipe for recipe in self.recipes}
        object.__setattr__(self, "_by_product", MappingProxyType(by_product))

    @property
    def produced_items(self) -> frozenset[str]:
        return frozenset(recipe.product for recipe in self.recipes)

    @property
    def required_items(self) -> frozenset[str]:
        items = set(self.targets) | set(self.raw_items)
        for recipe in self.recipes:
            items.add(recipe.product)
            items.update(recipe.ingredients)
        return frozenset(items)

    def recipe_for(self, item: str) -> ItemRecipe | None:
        return self._by_product.get(item)


def build_recipe_dag(
    catalog: RecipeCatalog,
    *,
    targets: Sequence[str],
    raw_items: set[str] | frozenset[str] | None = None,
    overrides: Mapping[str, str] | None = None,
) -> RecipeDAG:
    """Resolve the canonical recipe ancestry of ``targets`` up to ``raw_items``.

    Without an explicit boundary, infer external items from missing producers.
    With one, reject any additional unproducible items. Recipes are returned
    in topological execution order (ingredients before consumers).
    """

    target_tuple = tuple(dict.fromkeys(targets))
    if not target_tuple:
        raise ValueError("at least one target item is required")
    raw = set(raw_items or ())
    visiting: list[str] = []
    visited: set[str] = set()
    ordered: list[ItemRecipe] = []

    def visit(item: str) -> None:
        if item in raw or item in visited:
            return
        if item in visiting:
            start = visiting.index(item)
            cycle = visiting[start:] + [item]
            raise RecipeCycleError("canonical recipe cycle: " + " -> ".join(cycle))

        if raw_items is None and not catalog.producers_of(item) and item not in (overrides or {}):
            raw.add(item)
            return
        visiting.append(item)
        try:
            recipe = catalog.select_producer(item, overrides=overrides)
            for ingredient in sorted(recipe.ingredients):
                visit(ingredient)
            ordered.append(recipe)
            visited.add(item)
        finally:
            visiting.pop()

    for target in target_tuple:
        visit(target)

    return RecipeDAG(targets=target_tuple, raw_items=frozenset(raw), recipes=tuple(ordered))
