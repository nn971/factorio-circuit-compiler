"""Offline dispatch policy. Stock includes inputs reserved until job completion.

This accounting snapshot is distinct from live logistic network contents. Promised
outputs reduce future deficits but become spendable only when jobs complete.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from math import ceil
from types import MappingProxyType

from .recipe_graph import ItemRecipe, RecipeCatalog, build_recipe_dag

Amount = Fraction


def _amounts(values: Mapping[str, Amount]) -> dict[str, Amount]:
    return {item: Fraction(amount) for item, amount in values.items() if Fraction(amount) != 0}


@dataclass(frozen=True)
class MallJob:
    """One bounded deterministic batch promised to an anonymous worker."""

    recipe_name: str
    crafts: int
    product: str
    product_amount: Amount
    inputs: Mapping[str, Amount]

    def __post_init__(self) -> None:
        if self.crafts <= 0:
            raise ValueError("crafts must be positive")
        product_amount = Fraction(self.product_amount)
        if product_amount <= 0:
            raise ValueError("product_amount must be positive")
        inputs = _amounts(self.inputs)
        if any(amount < 0 for amount in inputs.values()):
            raise ValueError("job input amounts must be non-negative")
        object.__setattr__(self, "product_amount", product_amount)
        object.__setattr__(self, "inputs", MappingProxyType(inputs))

    @classmethod
    def from_recipe(cls, recipe: ItemRecipe, crafts: int) -> MallJob:
        return cls(
            recipe_name=recipe.name,
            crafts=crafts,
            product=recipe.product,
            product_amount=recipe.product_amount * crafts,
            inputs={item: amount * crafts for item, amount in recipe.ingredients.items()},
        )


@dataclass(frozen=True)
class DispatchPlan:
    """Jobs that can start now plus diagnostic information about the full production need."""

    jobs: tuple[MallJob, ...]
    planned_crafts: Mapping[str, int]
    blocked_external: Mapping[str, Amount]
    reserved_after_dispatch: Mapping[str, Amount]
    promised_after_dispatch: Mapping[str, Amount]

    def __post_init__(self) -> None:
        object.__setattr__(self, "planned_crafts", MappingProxyType(dict(self.planned_crafts)))
        object.__setattr__(
            self, "blocked_external", MappingProxyType(_amounts(self.blocked_external))
        )
        object.__setattr__(
            self,
            "reserved_after_dispatch",
            MappingProxyType(_amounts(self.reserved_after_dispatch)),
        )
        object.__setattr__(
            self,
            "promised_after_dispatch",
            MappingProxyType(_amounts(self.promised_after_dispatch)),
        )


class DeterministicMallScheduler:
    """Reference scheduler for deterministic recipes and an anonymous worker pool."""

    def __init__(
        self,
        catalog: RecipeCatalog,
        *,
        worker_count: int,
        max_batch_crafts: int = 64,
        recipe_overrides: Mapping[str, str] | None = None,
    ) -> None:
        if worker_count <= 0:
            raise ValueError("worker_count must be positive")
        if max_batch_crafts <= 0:
            raise ValueError("max_batch_crafts must be positive")
        self._catalog = catalog
        self.worker_count = worker_count
        self.max_batch_crafts = max_batch_crafts
        self._recipe_overrides = dict(recipe_overrides or {})

    @staticmethod
    def _active_ledgers(
        active_jobs: Sequence[MallJob],
    ) -> tuple[dict[str, Amount], dict[str, Amount]]:
        reserved: dict[str, Amount] = defaultdict(Fraction)
        promised: dict[str, Amount] = defaultdict(Fraction)
        for job in active_jobs:
            for item, amount in job.inputs.items():
                reserved[item] += amount
            promised[job.product] += job.product_amount
        return dict(reserved), dict(promised)

    @staticmethod
    def _max_feasible_crafts(recipe: ItemRecipe, available: Mapping[str, Amount]) -> int | None:
        bound: int | None = None
        for item, per_craft in recipe.ingredients.items():
            if per_craft <= 0:
                continue
            item_bound = int(Fraction(available.get(item, 0)) // per_craft)
            bound = item_bound if bound is None else min(bound, item_bound)
        return bound

    def plan(
        self,
        *,
        targets: Mapping[str, Amount],
        stock: Mapping[str, Amount],
        active_jobs: Sequence[MallJob] = (),
    ) -> DispatchPlan:
        """Plan and reserve as many immediately startable batches as free workers allow."""

        if len(active_jobs) > self.worker_count:
            raise ValueError("active job count exceeds worker_count")
        if any(Fraction(amount) < 0 for amount in stock.values()):
            raise ValueError("stock amounts must be non-negative")

        active_reserved, active_promised = self._active_ledgers(active_jobs)
        for item, amount in active_reserved.items():
            if amount > Fraction(stock.get(item, 0)):
                raise ValueError(
                    f"active reservations for {item!r} exceed the supplied stock snapshot"
                )

        available_now: dict[str, Amount] = defaultdict(Fraction)
        for item, amount in _amounts(stock).items():
            available_now[item] += amount
        for item, amount in active_reserved.items():
            available_now[item] -= amount

        demand = defaultdict(Fraction, _amounts(targets))
        if any(amount < 0 for amount in demand.values()):
            raise ValueError("target amounts must be non-negative")
        if not demand:
            return DispatchPlan((), {}, {}, active_reserved, active_promised)

        dag = build_recipe_dag(
            self._catalog, targets=sorted(demand), overrides=self._recipe_overrides
        )

        def deficit(item: str) -> Amount:
            return demand[item] - available_now[item] - active_promised.get(item, Fraction())

        # Combine every consumer's demand before rounding up a shared intermediate.
        planned_crafts = {}
        for recipe in reversed(dag.recipes):
            shortage = deficit(recipe.product)
            if shortage > 0:
                crafts = ceil(shortage / recipe.product_amount)
                planned_crafts[recipe.name] = crafts
                for item, amount in recipe.ingredients.items():
                    demand[item] += amount * crafts
        blocked_external = {
            item: deficit(item) for item in sorted(dag.raw_items) if deficit(item) > 0
        }

        # Prefer prerequisites, then break ties deterministically by recipe name.
        depth = {}
        for recipe in dag.recipes:
            depth[recipe.product] = 1 + max(
                (depth.get(item, 0) for item in recipe.ingredients), default=0
            )
        ordered = sorted(dag.recipes, key=lambda r: (depth[r.product], r.name))
        new_jobs = []
        free_workers = self.worker_count - len(active_jobs)
        for recipe in ordered:
            remaining = planned_crafts.get(recipe.name, 0)
            feasible = self._max_feasible_crafts(recipe, available_now)
            if feasible is not None:
                remaining = min(remaining, feasible)
            while remaining and len(new_jobs) < free_workers:
                job = MallJob.from_recipe(recipe, min(remaining, self.max_batch_crafts))
                new_jobs.append(job)
                remaining -= job.crafts
                for item, amount in job.inputs.items():
                    available_now[item] -= amount

        reserved, promised = self._active_ledgers((*active_jobs, *new_jobs))
        return DispatchPlan(tuple(new_jobs), planned_crafts, blocked_external, reserved, promised)


def complete_jobs(
    stock: Mapping[str, Amount],
    jobs: Sequence[MallJob],
) -> dict[str, Amount]:
    """Reference inventory update for one or several deterministic job completions."""

    updated: dict[str, Amount] = defaultdict(Fraction)
    for item, amount in _amounts(stock).items():
        updated[item] += amount
    for job in jobs:
        for item, amount in job.inputs.items():
            updated[item] -= amount
            if updated[item] < 0:
                raise ValueError(f"completion consumes more {item!r} than stock contains")
    for job in jobs:
        updated[job.product] += job.product_amount
    return {item: amount for item, amount in updated.items() if amount != 0}
