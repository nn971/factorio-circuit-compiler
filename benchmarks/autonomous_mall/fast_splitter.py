"""Vanilla single-output workload without bonuses or starting intermediates."""

from .recipe_graph import ItemRecipe, RecipeCatalog
from .scheduler import DeterministicMallScheduler, complete_jobs

CATALOG = RecipeCatalog(
    [
        ItemRecipe("copper-cable", "copper-cable", 2, {"copper-plate": 1}),
        ItemRecipe(
            "electronic-circuit", "electronic-circuit", 1, {"copper-cable": 3, "iron-plate": 1}
        ),
        ItemRecipe("iron-gear-wheel", "iron-gear-wheel", 1, {"iron-plate": 2}),
        ItemRecipe("transport-belt", "transport-belt", 2, {"iron-plate": 1, "iron-gear-wheel": 1}),
        ItemRecipe(
            "splitter",
            "splitter",
            1,
            {"transport-belt": 4, "electronic-circuit": 5, "iron-plate": 5},
        ),
        ItemRecipe(
            "fast-splitter",
            "fast-splitter",
            1,
            {"splitter": 1, "iron-gear-wheel": 10, "electronic-circuit": 10},
        ),
    ]
)


if __name__ == "__main__":
    scheduler = DeterministicMallScheduler(CATALOG, worker_count=2, max_batch_crafts=1)
    targets = {"fast-splitter": 5}
    stock = {"iron-plate": 230, "copper-plate": 113}
    for step in range(300):
        plan = scheduler.plan(targets=targets, stock=stock)
        if not plan.jobs:
            if plan.planned_crafts or plan.blocked_external:
                raise RuntimeError(f"stalled: {plan}")
            print(f"settled after {step} rounds: {stock}")
            break
        print(step, *(job.recipe_name for job in plan.jobs))
        stock = complete_jobs(stock, plan.jobs)
    else:
        raise RuntimeError("production did not settle")
