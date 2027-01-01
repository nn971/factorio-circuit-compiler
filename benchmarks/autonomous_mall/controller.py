"""Compiled autonomous mall controller: catalogue ROM, reader-driven demand, dispatch.

This module owns the *application* policy and metadata for the autonomous mall while keeping the
implemented circuit generic:

* a compact static catalogue ROM maps product items and recipe signals to dense prerequisite-first
  ranks and recipe signals to integer yields;
* a shared powered recipe-reader assembler returns per-craft ingredient vectors at runtime;
* a serial reverse-rank scan expands targets into whole-vector planned recipe counts and raw
  shortages;
* a forward-rank dispatch window issues bounded anonymous jobs through the four-phase pool
  handshake, tracks accepted crafts against a stock budget and settles before replanning.

The controller observes only public Level vectors/scalars from the pool and reader. It has no
access to expected craft totals, case names, private worker identities or injected constants.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction

from factorio_circuit import Circuit, Expr, SignalId, SignalsExpr

from .recipe_graph import ItemRecipe, RecipeCatalog, build_recipe_dag

I32_MAX: int = 2**31 - 1
#: All computed demands, sums, products and counts are bounded well below the signed 32-bit range.
SAFE_DEMAND_LIMIT: int = 1_000_000_000
DEFAULT_BATCH_CRAFT_CAP: int = 128
DEFAULT_SETTLE_WINDOW: int = 2

#: Virtual lanes used for internal controller state. They do not cross module boundaries except
#: through the diagnostic ``phase`` output.
MODE_PLAN_SELECT: SignalId = SignalId("virtual", "signal-M")
MODE_PLAN_READ: SignalId = SignalId("virtual", "signal-N")
MODE_PLAN_APPLY: SignalId = SignalId("virtual", "signal-O")
MODE_PLAN_WAIT: SignalId = SignalId("virtual", "signal-4")
MODE_PLAN_DONE: SignalId = SignalId("virtual", "signal-P")
MODE_D_SELECT: SignalId = SignalId("virtual", "signal-Q")
MODE_D_WAIT: SignalId = SignalId("virtual", "signal-3")
MODE_D_READ: SignalId = SignalId("virtual", "signal-R")
MODE_D_DECIDE: SignalId = SignalId("virtual", "signal-S")
MODE_D_PRESENT: SignalId = SignalId("virtual", "signal-T")
MODE_D_REQUEST: SignalId = SignalId("virtual", "signal-U")
MODE_D_RELEASE: SignalId = SignalId("virtual", "signal-V")
MODE_D_DRAIN: SignalId = SignalId("virtual", "signal-W")
MODE_WAIT_MET: SignalId = SignalId("virtual", "signal-X")
MODE_WAIT_BLOCKED: SignalId = SignalId("virtual", "signal-8")
MODE_FAULT: SignalId = SignalId("virtual", "signal-7")
_MODES: tuple[SignalId, ...] = (
    MODE_PLAN_SELECT,
    MODE_PLAN_READ,
    MODE_PLAN_APPLY,
    MODE_PLAN_WAIT,
    MODE_PLAN_DONE,
    MODE_D_SELECT,
    MODE_D_WAIT,
    MODE_D_READ,
    MODE_D_DECIDE,
    MODE_D_PRESENT,
    MODE_D_REQUEST,
    MODE_D_RELEASE,
    MODE_D_DRAIN,
    MODE_WAIT_MET,
    MODE_WAIT_BLOCKED,
    MODE_FAULT,
)

_MODE_LANE: SignalId = SignalId("virtual", "signal-M")
_MODE_CODE: dict[SignalId, int] = {signal: index for index, signal in enumerate(_MODES, start=1)}

_RANK: SignalId = SignalId("virtual", "signal-Y")
_PENDING: SignalId = SignalId("virtual", "signal-Z")
_CRAFT: SignalId = SignalId("virtual", "signal-6")
_BATCH: SignalId = SignalId("virtual", "signal-5")
_TIMER: SignalId = SignalId("virtual", "signal-9")
_CAP_LANE: SignalId = SignalId("virtual", "signal-2")
_UNISSUED_LANE: SignalId = SignalId("virtual", "signal-1")

ROBOT_AVAILABLE_SIGNAL: SignalId = SignalId("virtual", "signal-A")
ROBOT_TOTAL_SIGNAL: SignalId = SignalId("virtual", "signal-B")


@dataclass(frozen=True, slots=True)
class CatalogueMetadata:
    """Validated static metadata for one canonical catalogue and raw boundary."""

    recipes: tuple[ItemRecipe, ...]
    raw_items: frozenset[str]
    supported_items: frozenset[str]
    item_ranks: Mapping[str, int]
    recipe_ranks: Mapping[str, int]
    recipe_yields: Mapping[str, int]
    max_target_count: int
    demand_factor: int

    @property
    def recipe_count(self) -> int:
        return len(self.recipes)


def _integral(value: Fraction, *, label: str) -> int:
    value = Fraction(value)
    if value.denominator != 1:
        raise ValueError(f"{label} must be integral, got {value}")
    return int(value)


def reference_demand(
    metadata: CatalogueMetadata,
    target: Mapping[str, int],
    stock: Mapping[str, int],
) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    """Independent reverse-rank demand expansion used as the oracle for tests."""

    target_map = {item: int(count) for item, count in target.items() if int(count)}
    stock_map = {item: int(count) for item, count in stock.items() if int(count)}
    demand = dict(target_map)
    planned: dict[str, int] = {}
    for recipe in reversed(metadata.recipes):
        product = recipe.product
        yield_amount = _integral(recipe.product_amount, label=f"yield of {recipe.name!r}")
        deficit = demand.get(product, 0) - stock_map.get(product, 0)
        q = 0 if deficit <= 0 else deficit // yield_amount + (1 if deficit % yield_amount else 0)
        planned[recipe.name] = q
        if q:
            for item, amount in recipe.ingredients.items():
                demand[item] = demand.get(item, 0) + q * _integral(
                    amount, label=f"ingredient {item!r} of {recipe.name!r}"
                )
    shortage = {
        item: demand.get(item, 0) - stock_map.get(item, 0)
        for item in sorted(metadata.raw_items)
        if demand.get(item, 0) - stock_map.get(item, 0) > 0
    }
    return planned, demand, shortage


def _supported_items(recipes: Sequence[ItemRecipe], raw_items: frozenset[str]) -> frozenset[str]:
    items = set(raw_items)
    for recipe in recipes:
        items.add(recipe.product)
        items.update(recipe.ingredients)
    return frozenset(items)


def reference_dispatch_offers(
    metadata: CatalogueMetadata,
    target: Mapping[str, int],
    stock: Mapping[str, int],
    *,
    max_batch_crafts: int = DEFAULT_BATCH_CRAFT_CAP,
) -> tuple[tuple[str, int], ...]:
    """Reference forward-rank dispatch sequence for one settled planning window."""

    planned, _demand, _shortage = reference_demand(metadata, target, stock)
    budget = {item: int(count) for item, count in stock.items()}
    unissued = {recipe.name: int(planned.get(recipe.name, 0)) for recipe in metadata.recipes}
    offers: list[tuple[str, int]] = []
    for recipe in metadata.recipes:
        name = recipe.name
        while True:
            bound = min(unissued.get(name, 0), max_batch_crafts)
            if bound <= 0:
                break
            for item, amount in recipe.ingredients.items():
                amount_int = _integral(amount, label=f"ingredient {item!r} of {recipe.name!r}")
                if amount_int > 0:
                    bound = min(bound, budget.get(item, 0) // amount_int)
            if bound <= 0:
                break
            offers.append((name, bound))
            unissued[name] = unissued.get(name, 0) - bound
            for item, amount in recipe.ingredients.items():
                amount_int = _integral(amount, label=f"ingredient {item!r} of {recipe.name!r}")
                budget[item] = budget.get(item, 0) - bound * amount_int
    return tuple(offers)


def build_catalogue_metadata(
    catalog: RecipeCatalog,
    *,
    raw_items: frozenset[str] | set[str],
    worker_count: int,
    max_batch_crafts: int = DEFAULT_BATCH_CRAFT_CAP,
) -> CatalogueMetadata:
    """Validate one canonical catalogue and derive dense prerequisite-first ranks."""

    if isinstance(worker_count, bool) or not isinstance(worker_count, int) or worker_count <= 0:
        raise ValueError("worker_count must be a positive integer")
    if (
        isinstance(max_batch_crafts, bool)
        or not isinstance(max_batch_crafts, int)
        or not 0 < max_batch_crafts <= I32_MAX
    ):
        raise ValueError("max_batch_crafts must be a positive signed 32-bit integer")
    raw = frozenset(raw_items)
    recipes = catalog.recipes
    if not recipes:
        raise ValueError("catalogue must contain at least one recipe")

    producers: dict[str, list[ItemRecipe]] = {}
    for recipe in recipes:
        producers.setdefault(recipe.product, []).append(recipe)
    ambiguous = {item: names for item, names in producers.items() if len(names) > 1}
    if ambiguous:
        details = ", ".join(
            f"{item!r}: {[recipe.name for recipe in names]}"
            for item, names in sorted(ambiguous.items())
        )
        raise ValueError(f"one canonical recipe per product is required: {details}")
    for recipe in recipes:
        yield_amount = _integral(recipe.product_amount, label=f"yield of {recipe.name!r}")
        if yield_amount <= 0:
            raise ValueError(f"yield of {recipe.name!r} must be positive")
        for item, amount in recipe.ingredients.items():
            if amount == 0:
                continue
            if _integral(amount, label=f"ingredient {item!r} of {recipe.name!r}") <= 0:
                raise ValueError(f"ingredients of {recipe.name!r} must be positive")
            if item not in raw and item not in producers:
                raise ValueError(
                    f"ingredient {item!r} of {recipe.name!r} has no producer and is outside "
                    "the raw boundary"
                )

    targets = sorted(producers)
    dag = build_recipe_dag(catalog, targets=targets, raw_items=raw)
    depth: dict[str, int] = {}
    for recipe in dag.recipes:
        ingredient_depths = [depth.get(item, 0) for item in recipe.ingredients if item not in raw]
        depth[recipe.product] = 1 + max(ingredient_depths, default=0)
    ordered = tuple(sorted(dag.recipes, key=lambda recipe: (depth[recipe.product], recipe.name)))
    if len(ordered) != len(recipes):
        raise ValueError("catalogue contains recipes outside the validated target closure")

    item_ranks = {recipe.product: index for index, recipe in enumerate(ordered, start=1)}
    recipe_ranks = {recipe.name: index for index, recipe in enumerate(ordered, start=1)}
    recipe_yields = {
        recipe.name: _integral(recipe.product_amount, label=f"yield of {recipe.name!r}")
        for recipe in ordered
    }
    supported = _supported_items(ordered, raw)
    metadata = CatalogueMetadata(
        recipes=ordered,
        raw_items=raw,
        supported_items=supported,
        item_ranks=item_ranks,
        recipe_ranks=recipe_ranks,
        recipe_yields=recipe_yields,
        max_target_count=0,
        demand_factor=1,
    )
    coefficients: dict[str, int] = {item: 0 for item in supported}
    recipe_coefficients: dict[str, int] = {recipe.name: 0 for recipe in ordered}
    for item in supported:
        planned, demand, _shortage = reference_demand(metadata, {item: 1}, {})
        for key, value in demand.items():
            coefficients[key] = coefficients.get(key, 0) + int(value)
        for key, value in planned.items():
            recipe_coefficients[key] = recipe_coefficients.get(key, 0) + int(value)
    demand_factor = max(
        1,
        max(coefficients.values(), default=0),
        max(recipe_coefficients.values(), default=0),
    )
    safe_bound = SAFE_DEMAND_LIMIT // demand_factor
    max_target_count = min(safe_bound, 1_000_000)
    if max_target_count < 1:
        raise ValueError(
            "catalogue demand factors require more than the safe signed 32-bit range for one unit"
        )
    object.__setattr__(metadata, "max_target_count", max_target_count)
    object.__setattr__(metadata, "demand_factor", demand_factor)
    return metadata


def _normalize_one(mask: SignalsExpr) -> SignalsExpr:
    """Turn every positive lane into exactly one while preserving its signal identity."""

    return mask - (mask - 1).positive()


def build_mall_controller(
    metadata: CatalogueMetadata,
    *,
    worker_count: int,
    max_batch_crafts: int = DEFAULT_BATCH_CRAFT_CAP,
    settle_window: int = DEFAULT_SETTLE_WINDOW,
    max_target_count: int | None = None,
    name: str = "mall_controller",
) -> Circuit:
    """Build the compiled periodic controller for one validated catalogue."""

    if isinstance(worker_count, bool) or not isinstance(worker_count, int) or worker_count <= 0:
        raise ValueError("worker_count must be a positive integer")
    if (
        isinstance(max_batch_crafts, bool)
        or not isinstance(max_batch_crafts, int)
        or not 0 < max_batch_crafts <= I32_MAX
    ):
        raise ValueError("max_batch_crafts must be a positive signed 32-bit integer")
    if isinstance(settle_window, bool) or not isinstance(settle_window, int) or settle_window <= 0:
        raise ValueError("settle_window must be a positive integer")
    bound = metadata.max_target_count if max_target_count is None else int(max_target_count)
    if bound <= 0:
        raise ValueError("max_target_count must be positive")

    circuit = Circuit(name)
    target = circuit.signals("target")
    enable = circuit.input("enable")
    stock = circuit.signals("stock")
    finished_total = circuit.signals("finished_total")
    ingredients = circuit.signals("ingredients")
    accepted_in = circuit.input("accepted")
    available_in = circuit.input("available")
    robots = circuit.signals("robots")

    mode = circuit.freeze("mode")
    rank = circuit.freeze("rank")
    pending = circuit.freeze("pending")
    timer = circuit.freeze("timer")
    snapshot_stock = circuit.freeze("snapshot_stock")
    snapshot_target = circuit.freeze("snapshot_target")
    demand_vector = circuit.freeze("demand_vector")
    planned = circuit.freeze("planned")
    budget = circuit.freeze("budget")
    unissued = circuit.freeze("unissued")
    accepted_window = circuit.freeze("accepted_window")
    shortage = circuit.freeze("shortage")
    observed_stock = circuit.freeze("observed_stock")
    observed_finished = circuit.freeze("observed_finished")
    observed_target = circuit.freeze("observed_target")
    finished_offset = circuit.freeze("finished_offset")
    craft_count = circuit.freeze("craft_count")
    batch_value = circuit.freeze("batch_value")

    old_mode = mode.sample()
    old_rank = rank.sample()
    old_pending = pending.sample()
    old_timer = timer.sample()
    old_snapshot_stock = snapshot_stock.sample()
    old_snapshot_target = snapshot_target.sample()
    old_demand = demand_vector.sample()
    old_planned = planned.sample()
    old_budget = budget.sample()
    old_unissued = unissued.sample()
    old_accepted = accepted_window.sample()
    old_shortage = shortage.sample()
    old_observed_stock = observed_stock.sample()
    old_observed_finished = observed_finished.sample()
    old_observed_target = observed_target.sample()
    old_finished_offset = finished_offset.sample()
    old_craft_count = craft_count.sample()
    old_batch = batch_value.sample()

    rank_value = old_rank.signal(_RANK)
    pending_value = old_pending.signal(_PENDING)
    timer_value = old_timer.signal(_TIMER)
    craft_value = old_craft_count.signal(_CRAFT)
    batch_now_value = old_batch.signal(_BATCH)

    empty = circuit.constant_signals({})
    mode_vectors = {
        signal: circuit.constant_signals({_MODE_LANE: code}) for signal, code in _MODE_CODE.items()
    }
    rank_one = circuit.constant_signals({_RANK: 1})
    rank_last = circuit.constant_signals({_RANK: metadata.recipe_count})
    pending_one = circuit.constant_signals({_PENDING: 1})
    craft_one = circuit.constant_signals({_CRAFT: 1})
    batch_one = circuit.constant_signals({_BATCH: 1})
    timer_one = circuit.constant_signals({_TIMER: 1})
    cap_lane_one = circuit.constant_signals({_CAP_LANE: 1})
    unissued_lane_one = circuit.constant_signals({_UNISSUED_LANE: 1})

    item_to_rank = circuit.constant_signals(
        {SignalId("item", item): value for item, value in sorted(metadata.item_ranks.items())}
    )
    recipe_to_rank = circuit.constant_signals(
        {SignalId("recipe", name): value for name, value in sorted(metadata.recipe_ranks.items())}
    )
    recipe_yield = circuit.constant_signals(
        {SignalId("recipe", name): value for name, value in sorted(metadata.recipe_yields.items())}
    )
    raw_mask = circuit.constant_signals(
        {SignalId("item", item): 1 for item in sorted(metadata.raw_items)}
    )
    supported_mask = circuit.constant_signals(
        {SignalId("item", item): 1 for item in sorted(metadata.supported_items)}
    )

    mode_value = old_mode.signal(_MODE_LANE)

    def in_mode(signal: SignalId) -> Expr:
        return mode_value == _MODE_CODE[signal]

    in_idle = mode_value == 0
    in_plan_select = in_mode(MODE_PLAN_SELECT)
    in_plan_read = in_mode(MODE_PLAN_READ)
    in_plan_apply = in_mode(MODE_PLAN_APPLY)
    in_plan_wait = in_mode(MODE_PLAN_WAIT)
    in_plan_done = in_mode(MODE_PLAN_DONE)
    in_d_select = in_mode(MODE_D_SELECT)
    in_d_wait = in_mode(MODE_D_WAIT)
    in_d_read = in_mode(MODE_D_READ)
    in_d_decide = in_mode(MODE_D_DECIDE)
    in_d_present = in_mode(MODE_D_PRESENT)
    in_d_request = in_mode(MODE_D_REQUEST)
    in_d_release = in_mode(MODE_D_RELEASE)
    in_d_drain = in_mode(MODE_D_DRAIN)
    in_wait_met = in_mode(MODE_WAIT_MET)
    in_wait_blocked = in_mode(MODE_WAIT_BLOCKED)
    in_fault = in_mode(MODE_FAULT)

    def _balanced(items: list, combine):
        if not items:
            raise ValueError("balanced combination requires at least one item")
        while len(items) > 1:
            combined = []
            for index in range(0, len(items) - 1, 2):
                combined.append(combine(items[index], items[index + 1]))
            if len(items) % 2:
                combined.append(items[-1])
            items = combined
        return items[0]

    def or_all(*conditions: Expr) -> Expr:
        return _balanced(list(conditions), lambda left, right: left | right)

    def and_all(*conditions: Expr) -> Expr:
        return _balanced(list(conditions), lambda left, right: left & right)

    def update(
        register,
        changes: Sequence[tuple[Expr, SignalsExpr]],
    ) -> None:
        conditions = [condition for condition, _value in changes]
        when = or_all(*conditions)
        if len(changes) == 1:
            register.set(changes[0][1], when=when)
            return
        terms: list[SignalsExpr] = []
        for condition, candidate in changes:
            if candidate is empty:
                continue
            terms.append(candidate.gate(condition))
        value = empty if not terms else _balanced(terms, lambda left, right: left + right)
        register.set(value, when=when)

    # ------------------------------------------------------------------ input bounds and status
    enable_on = enable != 0
    accepted_is_zero = accepted_in == 0
    robot_available = robots.signal(ROBOT_AVAILABLE_SIGNAL)
    robot_total = robots.signal(ROBOT_TOTAL_SIGNAL)
    robots_idle = (robot_total > 0) & (robot_available == robot_total)

    target_presence = _normalize_one(target)
    unsupported_target = (target_presence - (target_presence * supported_mask)).any()
    inputs_invalid = or_all(
        target.filter_lt(0).any(),
        target.filter_gt(bound).any(),
        unsupported_target,
        stock.filter_lt(0).any(),
        stock.filter_gt(I32_MAX).any(),
    )
    inputs_valid = inputs_invalid.logical_not()
    target_met_live = (target - stock).positive().any().logical_not()

    # ------------------------------------------------------------------ rank masks and reader data
    recipe_mask = _normalize_one(recipe_to_rank.filter_eq(rank_value))
    item_mask = _normalize_one(item_to_rank.filter_eq(rank_value))
    yield_value = (recipe_yield * recipe_mask).total()

    # ------------------------------------------------------------------ demand scan (pipelined)
    masked_demand = old_demand * item_mask
    masked_stock = old_snapshot_stock * item_mask
    deficit = (masked_demand - masked_stock).positive().total()
    crafts = deficit // yield_value + (deficit % yield_value != 0)
    crafts_vector = craft_one * crafts
    next_demand = old_demand + ingredients * craft_value
    next_planned = old_planned + recipe_mask * craft_value

    # ------------------------------------------------------------ dispatch feasibility (pipelined)
    ingredient_presence = ingredients - (ingredients - 1).positive()
    ratio = (old_budget * ingredient_presence) / ingredients
    ratio_presence = _normalize_one(ratio)
    missing_ingredient = ingredient_presence - ratio_presence
    missing_any = missing_ingredient.any()
    unissued_rank = (old_unissued * recipe_mask).total()
    # Encode the numeric bounds as lanes of one vector and use the selector minimum plus a
    # single each+0 total: this avoids nested scalar muxes in the dispatch path.
    bounds = ratio + cap_lane_one * max_batch_crafts + unissued_lane_one * unissued_rank
    raw_bound = bounds.min().total()
    batch_now = raw_bound * (unissued_rank > 0) * missing_any.logical_not()
    batch_vector = batch_one * batch_now
    batch_positive = batch_now_value > 0
    batch_zero = batch_now_value <= 0
    offer_vector = recipe_mask * pending_value
    pending_batch_vector = pending_one * batch_now_value

    # ------------------------------------------------------------------ settlement evidence
    stable_stock = (stock - old_observed_stock).any().logical_not()
    stable_finished = (finished_total - old_observed_finished).any().logical_not()
    stable_target = (target - old_observed_target).any().logical_not()
    outstanding = (old_accepted - (finished_total - old_finished_offset)).positive()
    outstanding_ok = outstanding.any().logical_not()
    settle_ok = and_all(
        accepted_is_zero,
        available_in == worker_count,
        robots_idle,
        stable_stock,
        stable_finished,
        stable_target,
        outstanding_ok,
    )
    window_ready = settle_ok & (timer_value >= settle_window)
    in_waitish = or_all(in_idle, in_d_drain, in_wait_met, in_wait_blocked, in_fault)

    timer_next = timer_one * ((timer_value + (timer_value < settle_window)) * settle_ok)

    snapshot_changed = (target - old_snapshot_target).any() | (stock - old_snapshot_stock).any()
    changed = snapshot_changed
    raw_shortage = (old_demand * raw_mask - old_snapshot_stock * raw_mask).positive()

    # ------------------------------------------------------------------ transition conditions
    idle_start_plan = and_all(
        in_idle,
        window_ready,
        inputs_valid,
        enable_on,
        target.any(),
        target_met_live.logical_not(),
    )
    idle_to_wait_met = in_idle & window_ready & inputs_valid & target_met_live
    idle_to_fault = in_idle & inputs_invalid

    plan_apply_advance = in_plan_apply & (rank_value > 1)
    plan_apply_done = in_plan_apply & (rank_value <= 1)
    plan_done_has_work = in_plan_done & old_planned.any()
    plan_done_to_wait_met = and_all(
        in_plan_done, old_planned.any().logical_not(), raw_shortage.any().logical_not()
    )
    plan_done_to_wait_blocked = and_all(
        in_plan_done, old_planned.any().logical_not(), raw_shortage.any()
    )

    d_decide_advance = and_all(
        in_d_decide, enable_on, batch_zero, rank_value < metadata.recipe_count
    )
    d_decide_present = and_all(
        in_d_decide, enable_on, batch_positive, available_in > 0, accepted_is_zero
    )
    d_decide_drain = in_d_decide & (
        enable_on.logical_not() | (batch_zero & (rank_value >= metadata.recipe_count))
    )
    to_d_wait = in_d_select
    to_d_read = or_all(in_d_wait, in_d_release & accepted_is_zero)
    to_d_release = in_d_request & accepted_is_zero.logical_not()

    drain_start_plan = and_all(
        in_d_drain, window_ready, inputs_valid, or_all(old_accepted.any(), snapshot_changed)
    )
    drain_to_fault = in_d_drain & window_ready & inputs_invalid
    drain_settled = and_all(
        in_d_drain,
        window_ready,
        inputs_valid,
        old_accepted.any().logical_not(),
        snapshot_changed.logical_not(),
    )
    drain_to_wait_met = and_all(drain_settled, target_met_live)
    drain_to_wait_blocked = and_all(drain_settled, target_met_live.logical_not(), enable_on)
    drain_to_idle = and_all(drain_settled, target_met_live.logical_not(), enable_on.logical_not())

    wait_met_to_fault = in_wait_met & inputs_invalid
    wait_blocked_to_fault = in_wait_blocked & inputs_invalid
    wait_met_start_plan = and_all(
        in_wait_met, window_ready, inputs_valid, changed, enable_on, target.any()
    )
    wait_blocked_start_plan = and_all(
        in_wait_blocked, window_ready, inputs_valid, changed, enable_on, target.any()
    )
    wait_met_to_idle = and_all(
        in_wait_met,
        window_ready,
        inputs_valid,
        changed,
        or_all(enable_on.logical_not(), target.any().logical_not()),
    )
    wait_blocked_to_idle = and_all(
        in_wait_blocked,
        window_ready,
        inputs_valid,
        changed,
        or_all(enable_on.logical_not(), target.any().logical_not()),
    )
    fault_recover = and_all(in_fault, window_ready, inputs_valid)

    start_plan = or_all(
        idle_start_plan, drain_start_plan, wait_met_start_plan, wait_blocked_start_plan
    )
    to_plan_select = or_all(start_plan, plan_apply_advance)
    fault_transition = or_all(
        idle_to_fault, wait_met_to_fault, wait_blocked_to_fault, drain_to_fault
    )
    to_idle = or_all(drain_to_idle, wait_met_to_idle, wait_blocked_to_idle, fault_recover)

    # ------------------------------------------------------------------ state updates
    mode_transitions: list[tuple[Expr, SignalsExpr]] = [
        (to_plan_select, mode_vectors[MODE_PLAN_SELECT]),
        (in_plan_select, mode_vectors[MODE_PLAN_WAIT]),
        (in_plan_wait, mode_vectors[MODE_PLAN_READ]),
        (in_plan_read, mode_vectors[MODE_PLAN_APPLY]),
        (plan_apply_done, mode_vectors[MODE_PLAN_DONE]),
        (
            or_all(plan_done_has_work, d_decide_advance),
            mode_vectors[MODE_D_SELECT],
        ),
        (to_d_wait, mode_vectors[MODE_D_WAIT]),
        (to_d_read, mode_vectors[MODE_D_READ]),
        (in_d_read, mode_vectors[MODE_D_DECIDE]),
        (d_decide_present, mode_vectors[MODE_D_PRESENT]),
        (in_d_present, mode_vectors[MODE_D_REQUEST]),
        (to_d_release, mode_vectors[MODE_D_RELEASE]),
        (d_decide_drain, mode_vectors[MODE_D_DRAIN]),
        (
            or_all(plan_done_to_wait_met, drain_to_wait_met, idle_to_wait_met),
            mode_vectors[MODE_WAIT_MET],
        ),
        (
            or_all(plan_done_to_wait_blocked, drain_to_wait_blocked),
            mode_vectors[MODE_WAIT_BLOCKED],
        ),
        (fault_transition, mode_vectors[MODE_FAULT]),
    ]
    mode_conditions = [condition for condition, _value in mode_transitions] + [to_idle]
    mode_terms = [candidate.gate(condition) for condition, candidate in mode_transitions]
    mode_value = _balanced(mode_terms, lambda left, right: left + right)
    mode.set(mode_value, when=or_all(*mode_conditions))

    update(
        rank,
        [
            (start_plan, rank_last),
            (plan_apply_advance, old_rank - rank_one),
            (plan_done_has_work, rank_one),
            (d_decide_advance, old_rank + rank_one),
        ],
    )
    update(
        pending,
        [
            (start_plan, empty),
            (d_decide_present, pending_batch_vector),
            (to_d_release, empty),
        ],
    )
    update(craft_count, [(in_plan_read, crafts_vector)])
    update(batch_value, [(in_d_read, batch_vector)])
    timer_driving = in_waitish & start_plan.logical_not()
    update(
        timer,
        [
            (start_plan, empty),
            (timer_driving, timer_next),
        ],
    )
    update(snapshot_stock, [(start_plan | idle_to_wait_met, stock)])
    update(snapshot_target, [(start_plan | idle_to_wait_met, target)])
    update(
        demand_vector,
        [
            (start_plan, target),
            (in_plan_apply, next_demand),
        ],
    )
    update(
        planned,
        [
            (start_plan, empty),
            (in_plan_apply, next_planned),
        ],
    )
    update(
        budget,
        [
            (plan_done_has_work, old_snapshot_stock),
            (to_d_release, old_budget - ingredients * pending_value),
        ],
    )
    update(
        unissued,
        [
            (plan_done_has_work, old_planned),
            (to_d_release, old_unissued - recipe_mask * pending_value),
        ],
    )
    update(
        accepted_window,
        [
            (start_plan, empty),
            (to_d_release, old_accepted + recipe_mask * pending_value),
        ],
    )
    update(
        shortage,
        [
            (start_plan, empty),
            (in_plan_done, raw_shortage),
        ],
    )
    update(observed_stock, [(in_waitish, stock)])
    update(observed_finished, [(in_waitish, finished_total)])
    update(observed_target, [(in_waitish, target)])
    update(finished_offset, [(start_plan, finished_total)])

    # ------------------------------------------------------------------ outputs
    scan_active = or_all(
        in_plan_select,
        in_plan_wait,
        in_plan_read,
        in_plan_apply,
        in_d_select,
        in_d_wait,
        in_d_read,
        in_d_decide,
        in_d_present,
        in_d_request,
        in_d_release,
    )
    blocked_reason = in_wait_blocked * (1 + old_shortage.any().logical_not())
    actual_crafts = finished_total - old_finished_offset

    circuit.output("request", in_d_request)
    circuit.output("offer", offer_vector)
    circuit.output("valid", in_d_request)
    circuit.output("reader_recipe", recipe_mask.gate(scan_active))
    circuit.output("settled", in_wait_met)
    circuit.output("blocked", in_wait_blocked)
    circuit.output("fault", in_fault)
    circuit.output("phase", old_mode)
    circuit.output("pending_offer", offer_vector)
    circuit.output("budget", old_budget)
    circuit.output("planned", old_planned)
    circuit.output("accepted_crafts", old_accepted)
    circuit.output("actual_crafts", actual_crafts)
    circuit.output("shortage", old_shortage)
    circuit.output("blocked_reason", blocked_reason)
    return circuit


__all__ = [
    "CatalogueMetadata",
    "DEFAULT_BATCH_CRAFT_CAP",
    "DEFAULT_SETTLE_WINDOW",
    "I32_MAX",
    "MODE_D_DECIDE",
    "MODE_D_DRAIN",
    "MODE_D_WAIT",
    "MODE_D_PRESENT",
    "MODE_D_READ",
    "MODE_D_RELEASE",
    "MODE_D_REQUEST",
    "MODE_D_SELECT",
    "MODE_FAULT",
    "MODE_PLAN_APPLY",
    "MODE_PLAN_DONE",
    "MODE_PLAN_WAIT",
    "MODE_PLAN_READ",
    "MODE_PLAN_SELECT",
    "MODE_WAIT_BLOCKED",
    "MODE_WAIT_MET",
    "SAFE_DEMAND_LIMIT",
    "build_catalogue_metadata",
    "build_mall_controller",
    "reference_demand",
    "reference_dispatch_offers",
]
