"""Python reference controller and production acceptance driver for the worker pool.

The controller uses the existing offline ``DeterministicMallScheduler`` for recipe policy and
reservations. Because a live roboport view excludes items in transit, later rounds are always
planned from a *settled public observation*: all compiled workers ready, every logistic robot
idle, no completion Event in flight and the public stock vector stable. Nothing in transit or
merely promised is ever credited as spendable.

The headless bridge is deterministic prefix replay. Each round is serialized as an ordered list
of anonymous job offers. Lua performs only the generic four-phase sender handshake and records
the trace; the compiled dispatcher and workers make every production decision. The accumulated
prefix is replayed in one uninterrupted run, then the Python decisions are audited offline
against the final run's observed states. No recipe script, service-time model or initial-state
reset is embedded in the engine scenario.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

from benchmarks.autonomous_mall.fast_splitter import CATALOG
from benchmarks.autonomous_mall.pool import WorkerPoolBlueprint
from benchmarks.autonomous_mall.scheduler import DeterministicMallScheduler, MallJob
from tools.factorio_test.archive import EngineEnvironment
from tools.factorio_test.blueprints import make_fixture
from tools.factorio_test.compare import observed_port_map, scalar_value
from tools.factorio_test.fixture import Fixture, PortBinding
from tools.factorio_test.launcher import RunOutcome, new_run_id, run_fixture
from tools.factorio_test.records import RunArtifacts

TARGETS: Mapping[str, int] = {"fast-splitter": 5}
LEAN_STOCK: Mapping[str, int] = {"iron-plate": 230, "copper-plate": 113}
SURPLUS_STOCK: Mapping[str, int] = {"iron-plate": 320, "copper-plate": 160}
ROBOT_COUNT: int = 40
RESEARCH: tuple[str, ...] = (
    "electronics",
    "logistics",
    "logistics-2",
    "logistic-robotics",
    "construction-robotics",
)
DEFAULT_MAX_BATCH_CRAFTS: int = 128
DEFAULT_MAX_ROWS: int = 120_000
DEFAULT_ROUND_SETTLE_TICKS: int = 4
I32_MAX: int = 2**31 - 1

#: Measured Factorio 2.1.28 production-pool completion path latencies by pool size. The native
#: machine probe changes on the finish tick; the compiled reporter/bus public Event, the
#: per-worker cumulative total and the shared cumulative total report it at these exact
#: offsets. The module phases depend on the number of composed reporters, so one-, two- and
#: four-worker pools are measured separately instead of assuming one latency for every tile.
COMPLETION_PATH_LATENCIES: Mapping[int, tuple[int, int, int]] = {
    1: (6, 8, 8),
    2: (8, 8, 10),
    4: (10, 8, 12),
}

#: Measured ticks after a local receipt rising edge during which the periodic worker ``ready``
#: output can still carry the pre-capture high. The worker state step and the routed observation
#: are sampled at different phases; one-, two- and four-worker traces measured at most two ticks
#: after the receipt. A ready high inside this window is capture skew, never evidence that the new
#: assignment returned ready.
CAPTURE_READY_SKEW_TICKS: int = 2

#: Measured ticks by which the shared dispatcher ``accepted`` aggregate trails the local worker
#: receipts. The dispatcher sums one accepted lane per worker through the aggregate port chain;
#: the one-, two- and four-worker pools measured 1, 2 and 4 ticks respectively.
AGGREGATE_RECEIPT_SKEW_TICKS: Mapping[int, int] = {
    1: 1,
    2: 2,
    4: 4,
}


def _completion_path_latencies(worker_count: int) -> tuple[int, int, int]:
    try:
        return COMPLETION_PATH_LATENCIES[worker_count]
    except KeyError as exc:
        raise ValueError(
            f"no measured completion path latency for a {worker_count}-worker pool"
        ) from exc


def _aggregate_receipt_skew(worker_count: int) -> int:
    try:
        return AGGREGATE_RECEIPT_SKEW_TICKS[worker_count]
    except KeyError as exc:
        raise ValueError(
            f"no measured aggregate receipt skew for a {worker_count}-worker pool"
        ) from exc


class ProductionStall(RuntimeError):
    """The reference scheduler cannot make further progress from the settled public state."""


def pool_ports_by_name(pool: WorkerPoolBlueprint) -> dict[str, PortBinding]:
    return {port.name: port for port in pool.all_ports}


def production_ports(
    pool: WorkerPoolBlueprint,
    *,
    include_diagnostics: bool = True,
) -> tuple[PortBinding, ...]:
    """Controller ports plus the private per-worker audit ports used by the test oracle."""

    ports = list(pool.controller_ports)
    if include_diagnostics:
        by_name = pool_ports_by_name(pool)
        names = ["owner"]
        for index in range(len(pool.machine_entities)):
            names.extend(
                [
                    f"completed_{index}",
                    f"ready_{index}",
                    f"accepted_{index}",
                    f"demand_{index}",
                    f"recipe_{index}",
                    f"enable_{index}",
                    f"feeder_enable_{index}",
                    f"working_{index}",
                    f"remaining_work_{index}",
                ]
            )
        ports.extend(by_name[name] for name in names)
    return tuple(ports)


def production_probe_specs(pool: WorkerPoolBlueprint) -> list[dict[str, object]]:
    probes: list[dict[str, object]] = []
    for index in range(len(pool.machine_entities)):
        probes.extend(
            [
                {
                    "name": f"machine_{index}",
                    "entity": pool.machine_entities[index],
                    "fields": ["recipe", "products_finished", "crafting_progress"],
                    "inventories": ["crafter_input", "crafter_output"],
                },
                {
                    "name": f"requester_{index}",
                    "entity": pool.requester_entities[index],
                    "fields": ["logistic_sections_meta", "logistic_sections"],
                    "inventories": ["chest"],
                },
                {
                    "name": f"input_inserter_{index}",
                    "entity": pool.input_inserter_entities[index],
                    "fields": ["held_stack"],
                },
                {
                    "name": f"output_inserter_{index}",
                    "entity": pool.output_inserter_entities[index],
                    "fields": ["held_stack"],
                },
            ]
        )
    return probes


def production_actions(
    pool: WorkerPoolBlueprint,
    *,
    initial_stock: Mapping[str, int],
    robots: int,
) -> list[dict[str, object]]:
    actions: list[dict[str, object]] = []
    storages = pool.storage_entities or (pool.storage_entities[0],)
    for item, count in sorted(initial_stock.items()):
        count = int(count)
        base, remainder = divmod(count, len(storages))
        for index, storage in enumerate(storages):
            amount = base + (1 if index < remainder else 0)
            if amount <= 0:
                continue
            actions.append(
                {
                    "tick_index": 0,
                    "kind": "insert_items",
                    "entity": storage,
                    "payload": {"item": item, "count": amount, "inventory": "chest"},
                }
            )
    worker_roboports = tuple(pool.extra_roboport_entities[: len(pool.machine_entities)])
    targets = worker_roboports or (pool.roboport_entity,)
    base, remainder = divmod(int(robots), len(targets))
    for index, roboport in enumerate(targets):
        amount = base + (1 if index < remainder else 0)
        if amount <= 0:
            continue
        actions.append(
            {
                "tick_index": 0,
                "kind": "insert_items",
                "entity": roboport,
                "payload": {"item": "logistic-robot", "count": amount, "inventory": "chest"},
            }
        )
    return actions


def job_offer(job: MallJob) -> dict[str, int]:
    return {f"recipe:{job.recipe_name}:normal": int(job.crafts)}


def offer_crafts(offer: Mapping[str, int]) -> int:
    if len(offer) != 1:
        raise ValueError("an offered job must carry exactly one recipe lane")
    value = next(iter(offer.values()))
    if type(value) is not int or value <= 0:
        raise ValueError("an offered craft count must be a positive integer")
    if value > I32_MAX:
        raise ValueError("an offered craft count exceeds the signed 32-bit circuit range")
    return value


def offer_recipe(offer: Mapping[str, int]) -> str:
    key = next(iter(offer))
    parts = key.split(":")
    if len(parts) != 3:
        raise ValueError(f"unsupported offer key {key!r}")
    kind, name, quality = parts
    if kind != "recipe" or quality != "normal":
        raise ValueError(f"unsupported offer key {key!r}")
    return name


def validate_production_rounds(rounds: Sequence[Sequence[Mapping[str, int]]]) -> None:
    """Validate production offers before any engine launch or trace audit.

    The generic fixture format intentionally accepts arbitrary signal keys and positive counts.
    The production boundary is stricter: one normal-quality recipe lane per offer, a recipe from
    the reference catalogue, positive integral crafts and every immediately derived item count
    (ingredients and product) inside signed 32-bit circuit range. Cumulative crafts per recipe
    are also bounded because the completion bus accumulates them in one lane.
    """

    totals: dict[str, int] = {}
    for round_index, round_offers in enumerate(rounds, start=1):
        for offer_index, offer in enumerate(round_offers, start=1):
            if not isinstance(offer, Mapping) or len(offer) != 1:
                raise ValueError(
                    f"round {round_index} offer {offer_index} must carry exactly one recipe lane"
                )
            key, count = next(iter(offer.items()))
            if not isinstance(key, str):
                raise ValueError(f"round {round_index} offer {offer_index} key must be a string")
            crafts = offer_crafts(offer)
            recipe_name = offer_recipe(offer)
            try:
                recipe = CATALOG.recipe_named(recipe_name)
            except KeyError as exc:
                raise ValueError(
                    f"round {round_index} offer {offer_index} names unknown recipe {recipe_name!r}"
                ) from exc
            for item, amount in recipe.ingredients.items():
                if amount.denominator != 1:
                    raise ValueError(f"recipe {recipe_name!r} ingredient {item!r} is not integral")
                if crafts * int(amount) > I32_MAX:
                    raise ValueError(
                        f"round {round_index} offer {offer_index} ingredient product for "
                        f"{item!r} exceeds the signed 32-bit circuit range"
                    )
            if recipe.product_amount.denominator != 1:
                raise ValueError(f"recipe {recipe_name!r} product amount is not integral")
            if crafts * int(recipe.product_amount) > I32_MAX:
                raise ValueError(
                    f"round {round_index} offer {offer_index} product count exceeds the "
                    "signed 32-bit circuit range"
                )
            totals[recipe_name] = totals.get(recipe_name, 0) + crafts
            if totals[recipe_name] > I32_MAX:
                raise ValueError(
                    f"cumulative crafts for recipe {recipe_name!r} exceed the signed "
                    "32-bit circuit range"
                )


def build_production_fixture(
    pool: WorkerPoolBlueprint,
    *,
    engine_version: str,
    run_id: str,
    case: str,
    rounds: Sequence[Sequence[Mapping[str, int]]],
    initial_stock: Mapping[str, int],
    robots: int = ROBOT_COUNT,
    record_rows: int = DEFAULT_MAX_ROWS,
    round_settle_ticks: int = DEFAULT_ROUND_SETTLE_TICKS,
    round_slot_reuse: bool = False,
    research: Sequence[str] = RESEARCH,
    power: bool = False,
) -> Fixture:
    validate_production_rounds(rounds)
    return make_fixture(
        case=case,
        run_id=run_id,
        engine_version=engine_version,
        blueprint=pool.blueprint_string,
        ports=production_ports(pool),
        driven_ports=[],
        schedule=[],
        record_rows=record_rows,
        deadline_ticks=record_rows + 2_000,
        probes=production_probe_specs(pool),
        actions=production_actions(pool, initial_stock=initial_stock, robots=robots),
        research=research,
        power=power,
        rounds=rounds,
        early_finish=True,
        round_settle_ticks=round_settle_ticks,
        worker_count=len(pool.machine_entities),
        round_slot_reuse=round_slot_reuse,
    )


def observation_is_quiescent(
    *,
    available: int,
    worker_count: int,
    accepted: int,
    finished_valid: int,
    stock_stable: bool,
    robots_available: int,
    robots_total: int,
) -> bool:
    """Mirror the generic round-closure guard used by the Lua sender.

    A round closes only after every compiled worker is ready, no receipt or completion Event is
    in flight, public stock is stable, and every logistic robot is idle. Aggregate accepted and
    completion totals alone are never treated as proof of settlement: with overproduction two
    workers can jointly report four crafts while one still owes work.
    """

    return (
        available == worker_count
        and accepted == 0
        and finished_valid == 0
        and stock_stable
        and robots_total > 0
        and robots_available == robots_total
    )


def item_map_from_row(row: Any, port: PortBinding) -> dict[str, int]:
    if port.signal is not None:
        raise ValueError("item map requires an open vector port")
    signals = observed_port_map(row, "output", port)
    result: dict[str, int] = {}
    for key, count in signals.items():
        kind, name, quality = key.split(":")
        if kind == "item" and quality == "normal":
            result[name] = int(count)
    return result


def recipe_map_from_row(row: Any, port: PortBinding) -> dict[str, int]:
    if port.signal is not None:
        raise ValueError("recipe map requires an open vector port")
    signals = observed_port_map(row, "output", port)
    result: dict[str, int] = {}
    for key, count in signals.items():
        kind, name, quality = key.split(":")
        if kind == "recipe" and quality == "normal":
            result[name] = int(count)
    return result


def round_complete_rows(artifacts: RunArtifacts) -> list[Any]:
    rows = []
    for row in artifacts.trace.rows:
        sequence = row.raw.get("sequence")
        if isinstance(sequence, Mapping) and sequence.get("round_complete") is True:
            rows.append(row)
    return rows


def public_row_signature(row: Any, port_names: frozenset[str]) -> str:
    """Compact fingerprint of the public controller ports plus sequence state."""

    raw = row.raw
    raw_inputs = cast(Mapping[str, object], raw.get("inputs", {}))
    raw_outputs = cast(Mapping[str, object], raw.get("outputs", {}))
    payload = {
        "index": row.index,
        "sequence": raw.get("sequence"),
        "inputs": {name: raw_inputs[name] for name in sorted(port_names) if name in raw_inputs},
        "outputs": {name: raw_outputs[name] for name in sorted(port_names) if name in raw_outputs},
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def assert_prefix_matches(previous: Sequence[str], current: Sequence[str]) -> None:
    """Fail on the first public-history divergence between a prefix and its replay."""

    if len(current) < len(previous):
        raise AssertionError(f"replay is shorter than its prefix: {len(current)} < {len(previous)}")
    for index, (left, right) in enumerate(zip(previous, current, strict=False)):
        if left != right:
            start = max(0, index - 2)
            end = min(len(previous), index + 3)
            raise AssertionError(
                f"deterministic public history diverged at row {index}; previous rows "
                f"{start}..{end - 1} and replay rows {start}..{min(len(current), index + 3) - 1} "
                f"are preserved in artifacts; previous={left[:700]} current={right[:700]}"
            )


@dataclass(slots=True)
class DecisionRecord:
    round: int
    input_stock: Mapping[str, int]
    jobs: tuple[MallJob, ...]
    after_stock: Mapping[str, int] = field(default_factory=dict)
    after_crafts: Mapping[str, int] = field(default_factory=dict)


@dataclass(slots=True)
class ProductionDiscovery:
    rounds: tuple[tuple[Mapping[str, int], ...], ...]
    final: RunOutcome
    run_summaries: tuple[tuple[str, int], ...]
    decisions: tuple[DecisionRecord, ...]
    final_stock: Mapping[str, int]
    final_crafts: Mapping[str, int]
    settled: bool


def _plan_round(
    scheduler: DeterministicMallScheduler,
    stock: Mapping[str, int],
) -> Sequence[MallJob]:
    plan = scheduler.plan(targets=dict(TARGETS), stock=dict(stock))
    if plan.jobs:
        return plan.jobs
    if plan.planned_crafts or plan.blocked_external:
        raise ProductionStall(
            "reference scheduler stalled before the target settled: "
            f"planned={dict(plan.planned_crafts)} blocked={dict(plan.blocked_external)} "
            f"stock={dict(sorted(stock.items()))}"
        )
    return ()


def discover_production_plan(
    engine: EngineEnvironment,
    pool: WorkerPoolBlueprint,
    *,
    initial_stock: Mapping[str, int] = LEAN_STOCK,
    robots: int = ROBOT_COUNT,
    max_batch_crafts: int = DEFAULT_MAX_BATCH_CRAFTS,
    max_rows: int = DEFAULT_MAX_ROWS,
    round_settle_ticks: int = DEFAULT_ROUND_SETTLE_TICKS,
    case: str = "autonomous_mall_production",
    decision_log: list[DecisionRecord] | None = None,
) -> ProductionDiscovery:
    """Discover rounds by deterministic prefix replay from a pristine world each step."""

    scheduler = DeterministicMallScheduler(
        CATALOG,
        worker_count=len(pool.machine_entities),
        max_batch_crafts=max_batch_crafts,
    )
    stock = {item: int(count) for item, count in initial_stock.items()}
    rounds: list[tuple[Mapping[str, int], ...]] = []
    run_summaries: list[tuple[str, int]] = []
    decisions: list[DecisionRecord] = decision_log if decision_log is not None else []
    previous_public: list[str] | None = None
    previous_stock: dict[str, int] = dict(stock)
    controller_names = frozenset(port.name for port in pool.controller_ports)
    final_outcome: RunOutcome | None = None
    final_stock: dict[str, int] = dict(stock)
    final_crafts: dict[str, int] = {}
    ports = pool_ports_by_name(pool)
    stock_port = ports["stock"]
    finished_total_port = ports["finished_total"]

    for round_index in range(1, 200):
        jobs = _plan_round(scheduler, stock)
        if not jobs:
            break
        offers = tuple(job_offer(job) for job in jobs)
        candidate_rounds = (*rounds, offers)
        fixture = build_production_fixture(
            pool,
            engine_version=engine.version,
            run_id=new_run_id(f"{case}_round{round_index}"),
            case=case,
            rounds=candidate_rounds,
            initial_stock=initial_stock,
            robots=robots,
            record_rows=max_rows,
            round_settle_ticks=round_settle_ticks,
        )
        outcome = run_fixture(fixture, engine=engine, timeout_seconds=900)
        artifacts = outcome.artifacts
        completed = round_complete_rows(artifacts)
        if len(completed) != round_index:
            raise AssertionError(
                f"round {round_index} expected {round_index} final boundaries, "
                f"observed {len(completed)}"
            )
        current_public = [
            public_row_signature(row, controller_names) for row in artifacts.trace.rows
        ]
        if previous_public is not None:
            assert_prefix_matches(previous_public, current_public)
        boundary = completed[-1]
        stock = item_map_from_row(boundary, stock_port)
        crafts = recipe_map_from_row(boundary, finished_total_port)
        decisions.append(
            DecisionRecord(
                round=round_index,
                input_stock=dict(previous_stock),
                jobs=tuple(jobs),
                after_stock=dict(stock),
                after_crafts=dict(crafts),
            )
        )
        previous_stock = dict(stock)
        rounds.append(offers)
        run_summaries.append((outcome.run_id, len(artifacts.trace.rows)))
        previous_public = current_public
        final_outcome = outcome
        final_stock = dict(stock)
        final_crafts = dict(crafts)
    if final_outcome is None:
        raise ProductionStall("scheduler produced no jobs for the initial stock")
    return ProductionDiscovery(
        rounds=tuple(rounds),
        final=final_outcome,
        run_summaries=tuple(run_summaries),
        decisions=tuple(decisions),
        final_stock=final_stock,
        final_crafts=final_crafts,
        settled=True,
    )


def run_production(
    engine: EngineEnvironment,
    pool: WorkerPoolBlueprint,
    *,
    rounds: Sequence[Sequence[Mapping[str, int]]],
    initial_stock: Mapping[str, int] = LEAN_STOCK,
    robots: int = ROBOT_COUNT,
    record_rows: int = DEFAULT_MAX_ROWS,
    round_settle_ticks: int = DEFAULT_ROUND_SETTLE_TICKS,
    case: str = "autonomous_mall_production",
) -> RunOutcome:
    """Run one complete uninterrupted production script from a fresh world."""

    fixture = build_production_fixture(
        pool,
        engine_version=engine.version,
        run_id=new_run_id(case),
        case=case,
        rounds=rounds,
        initial_stock=initial_stock,
        robots=robots,
        record_rows=record_rows,
        round_settle_ticks=round_settle_ticks,
    )
    return run_fixture(fixture, engine=engine, timeout_seconds=900)


@dataclass(frozen=True, slots=True)
class AssignmentRecord:
    """One accepted recipe-craft job, kept separately even for repeated recipes."""

    round: int
    offer: int
    worker: int
    recipe: str
    assigned_crafts: int
    accepted_tick: int
    ready_tick: int | None
    latched_tick: int | None
    native_crafts: int
    extra_crafts: int
    shortage_crafts: int
    extra: Mapping[str, int]


@dataclass(frozen=True, slots=True)
class ProductionAnalysis:
    rounds: tuple[tuple[Mapping[str, int], ...], ...]
    accepted_crafts: Mapping[str, int]
    accepted_jobs: int
    actual_crafts: Mapping[str, int]
    final_public_stock: Mapping[str, int]
    final_system_items: Mapping[str, int]
    expected_system_items: Mapping[str, int]
    invariants: Mapping[str, int]
    reconciliation: Mapping[str, int]
    peak_concurrent_workers: int
    elapsed_rows: int
    elapsed_ticks: int
    per_assignment_actual: tuple[Mapping[str, int], ...]
    per_assignment_extra: tuple[Mapping[str, int], ...]
    per_assignment_shortage: tuple[int, ...]
    assignments: tuple[AssignmentRecord, ...]
    excess_crafts: Mapping[str, int]
    shortage_crafts: Mapping[str, int]
    round_boundary_stocks: tuple[Mapping[str, int], ...]
    round_boundary_crafts: tuple[Mapping[str, int], ...]
    final_machines: tuple[Mapping[str, object], ...]
    final_requester_trash: tuple[object, ...]
    robots_available: int
    robots_total: int
    final_target_count: int
    missing_target: int


def _int_probe_inventory(probe: Mapping[str, object], inventory: str) -> dict[str, int]:
    inventories = cast(Mapping[str, object], probe.get("inventories", {}))
    raw = inventories.get(inventory, {})
    result: dict[str, int] = {}
    if isinstance(raw, Mapping):
        for item, count in raw.items():
            result[str(item)] = int(cast(int, count))
    elif isinstance(raw, Sequence) and not isinstance(raw, str):
        for entry in raw:
            if isinstance(entry, Mapping):
                name = entry.get("name")
                count = entry.get("count")
                if isinstance(name, str) and count is not None:
                    result[name] = int(cast(int, count))
    return result


def _probe_held_stack(probe: Mapping[str, object]) -> dict[str, int]:
    fields = cast(Mapping[str, object], probe.get("fields", {}))
    value = fields.get("held_stack")
    if isinstance(value, Mapping) and value.get("name"):
        return {str(value["name"]): int(cast(int, value.get("count", 0)))}
    return {}


def _add_items(target: dict[str, int], extra: Mapping[str, int]) -> None:
    for item, count in extra.items():
        target[item] = target.get(item, 0) + int(count)


def _strict_recipe_map(signals: Mapping[str, int]) -> dict[str, int]:
    result: dict[str, int] = {}
    for key, count in signals.items():
        parts = key.split(":")
        if len(parts) != 3:
            raise AssertionError(f"unexpected completion signal key {key!r}")
        kind, name, quality = parts
        if kind != "recipe" or quality != "normal":
            raise AssertionError(f"unexpected completion signal key {key!r}")
        if count <= 0:
            raise AssertionError(f"completion signal {key!r} has nonpositive count {count}")
        result[name] = result.get(name, 0) + int(count)
    return result


def _native_completion_events(
    rows: Sequence[Any],
    worker_count: int,
) -> list[tuple[int, int, str, int]]:
    events: list[tuple[int, int, str, int]] = []
    for worker in range(worker_count):
        previous: int | None = None
        for row in rows:
            probe = cast(Mapping[str, object], row.probes[f"machine_{worker}"])
            fields = cast(Mapping[str, object], probe.get("fields", {}))
            value = fields.get("products_finished")
            if not isinstance(value, (int, float)):
                raise AssertionError(
                    f"machine_{worker} products_finished probe missing at tick {row.tick}"
                )
            current = int(value)
            if previous is None:
                previous = current
                continue
            if current < previous:
                raise AssertionError(
                    f"machine_{worker} products_finished decreased at tick {row.tick}: "
                    f"{previous} -> {current}"
                )
            delta = current - previous
            previous = current
            if delta == 0:
                continue
            recipe = fields.get("recipe")
            if not isinstance(recipe, str) or not recipe or recipe.startswith("<"):
                raise AssertionError(
                    f"machine_{worker} completed at tick {row.tick} without a recipe"
                )
            events.append((int(row.tick), worker, recipe, delta))
    return events


def _observe_completion_streams(
    rows: Sequence[Any],
    ports: Mapping[str, PortBinding],
    worker_count: int,
    native_events: Sequence[tuple[int, int, str, int]],
) -> None:
    event_latency, local_latency, total_latency = _completion_path_latencies(worker_count)
    finished_port = ports["finished"]
    finished_valid_port = ports["finished_valid"]
    public: dict[int, dict[str, int]] = {}
    for row in rows:
        tick = int(row.tick)
        valid = scalar_value(
            observed_port_map(row, "output", finished_valid_port),
            finished_valid_port,
        )
        payload = _strict_recipe_map(observed_port_map(row, "output", finished_port))
        if valid not in (0, 1):
            raise AssertionError(
                f"public completion validity at tick {tick} is {valid}, expected a one-tick token"
            )
        if valid:
            if not payload:
                raise AssertionError(
                    f"public completion Event has validity but an empty payload at tick {tick}"
                )
            public[tick] = payload
        elif payload:
            raise AssertionError(
                f"public completion Event has payload {payload} without validity at tick {tick}"
            )

    previous_local: dict[int, dict[str, int]] = {worker: {} for worker in range(worker_count)}
    local: dict[int, dict[int, dict[str, int]]] = {}
    for row in rows:
        tick = int(row.tick)
        for worker in range(worker_count):
            current = _strict_recipe_map(
                observed_port_map(row, "output", ports[f"completed_{worker}"])
            )
            delta: dict[str, int] = {}
            for recipe in set(current) | set(previous_local[worker]):
                change = current.get(recipe, 0) - previous_local[worker].get(recipe, 0)
                if change < 0:
                    raise AssertionError(
                        f"local completion total for worker {worker} decreased at tick {tick}: "
                        f"{recipe} from {previous_local[worker].get(recipe, 0)} to "
                        f"{current.get(recipe, 0)}"
                    )
                if change:
                    delta[recipe] = change
            if delta:
                local.setdefault(tick, {})[worker] = delta
            previous_local[worker] = current

    previous_total: dict[str, int] = {}
    total: dict[int, dict[str, int]] = {}
    for row in rows:
        tick = int(row.tick)
        current = _strict_recipe_map(observed_port_map(row, "output", ports["finished_total"]))
        delta = {}
        for recipe in set(current) | set(previous_total):
            change = current.get(recipe, 0) - previous_total.get(recipe, 0)
            if change < 0:
                raise AssertionError(
                    f"shared completion total decreased at tick {tick}: {recipe} from "
                    f"{previous_total.get(recipe, 0)} to {current.get(recipe, 0)}"
                )
            if change:
                delta[recipe] = change
        if delta:
            total[tick] = delta
        previous_total = current

    expected_public: dict[int, dict[str, int]] = {}
    expected_local: dict[int, dict[int, dict[str, int]]] = {}
    expected_total: dict[int, dict[str, int]] = {}
    for tick, worker, recipe, count in native_events:
        public_tick = tick + event_latency
        local_tick = tick + local_latency
        total_tick = tick + total_latency
        expected_public.setdefault(public_tick, {})[recipe] = (
            expected_public.get(public_tick, {}).get(recipe, 0) + count
        )
        expected_local.setdefault(local_tick, {}).setdefault(worker, {})[recipe] = (
            expected_local.get(local_tick, {}).get(worker, {}).get(recipe, 0) + count
        )
        expected_total.setdefault(total_tick, {})[recipe] = (
            expected_total.get(total_tick, {}).get(recipe, 0) + count
        )

    def native_context(tick: int, latency: int) -> list[tuple[int, int, str, int]]:
        return [event for event in native_events if event[0] == tick - latency]

    for tick in sorted(set(expected_public) | set(public)):
        if expected_public.get(tick, {}) != public.get(tick, {}):
            raise AssertionError(
                f"public completion Event mismatch at tick {tick}: expected "
                f"{dict(sorted(expected_public.get(tick, {}).items()))}, observed "
                f"{dict(sorted(public.get(tick, {}).items()))}; native completions at tick "
                f"{tick - event_latency}: {native_context(tick, event_latency)}"
            )
    for tick in sorted(set(expected_local) | set(local)):
        expected_at_tick = expected_local.get(tick, {})
        observed_at_tick = local.get(tick, {})
        if expected_at_tick == observed_at_tick:
            continue
        for worker in sorted(set(expected_at_tick) | set(observed_at_tick)):
            expected_worker = expected_at_tick.get(worker, {})
            observed_worker = observed_at_tick.get(worker, {})
            if expected_worker != observed_worker:
                raise AssertionError(
                    f"per-worker completion total mismatch at tick {tick} for worker "
                    f"{worker}: expected {expected_worker}, observed {observed_worker}; native "
                    f"completions at tick {tick - local_latency}: "
                    f"{native_context(tick, local_latency)}"
                )
    for tick in sorted(set(expected_total) | set(total)):
        if expected_total.get(tick, {}) != total.get(tick, {}):
            raise AssertionError(
                f"shared completion total mismatch at tick {tick}: expected "
                f"{dict(sorted(expected_total.get(tick, {}).items()))}, observed "
                f"{dict(sorted(total.get(tick, {}).items()))}; native completions at tick "
                f"{tick - total_latency}: {native_context(tick, total_latency)}"
            )


@dataclass(slots=True)
class _AssignmentState:
    round: int
    offer: int
    worker: int
    recipe: str
    assigned: int
    receipt_row: int
    receipt_tick: int
    ready_tick: int | None = None
    latched_tick: int | None = None
    idle_row: int | None = None
    native_by_recipe: dict[str, int] = field(default_factory=dict)


def _output_scalar_series(
    rows: Sequence[Any],
    ports: Mapping[str, PortBinding],
    name: str,
) -> list[int]:
    port = ports[name]
    return [scalar_value(observed_port_map(row, "output", port), port) for row in rows]


def _optional_output_scalar_series(
    rows: Sequence[Any],
    ports: Mapping[str, PortBinding],
    name: str,
) -> list[int] | None:
    if name not in ports:
        return None
    return _output_scalar_series(rows, ports, name)


def _audit_assignments(
    rows: Sequence[Any],
    ports: Mapping[str, PortBinding],
    worker_count: int,
    rounds: Sequence[Sequence[Mapping[str, int]]],
    native_events: Sequence[tuple[int, int, str, int]],
) -> tuple[list[AssignmentRecord], dict[str, int], dict[str, int]]:
    """Fail-closed audit of every accepted assignment against the recorded trace.

    The audit derives its own windows from the observed local receipt, capture, release, busy and
    readiness signals; it never trusts Lua round markers, controller diagnostic labels or the
    cumulative completion totals for the lifecycle verdict. The measured skew allowances are
    ``CAPTURE_READY_SKEW_TICKS`` (pre-capture ready high after a receipt) and
    ``AGGREGATE_RECEIPT_SKEW_TICKS`` (shared accepted aggregate lag). A completed assignment must
    have one owner/receipt edge, a captured recipe-count witness, evidence of going busy, a
    receipt release, enough independent native completions and a readiness return before the next
    receipt on that worker or before the final settlement boundary.
    """

    offers = [
        (round_index, offer_index, offer_recipe(offer), offer_crafts(offer))
        for round_index, round_offers in enumerate(rounds, start=1)
        for offer_index, offer in enumerate(round_offers, start=1)
    ]
    accepted_series: list[list[int]] = []
    ready_series: list[list[int]] = []
    for worker in range(worker_count):
        accepted_series.append(_output_scalar_series(rows, ports, f"accepted_{worker}"))
        ready_series.append(_output_scalar_series(rows, ports, f"ready_{worker}"))
    aggregate_accepted = _output_scalar_series(rows, ports, "accepted")
    aggregate_skew = _aggregate_receipt_skew(worker_count)

    busy_series: list[list[int] | None] = []
    for worker in range(worker_count):
        enable = _optional_output_scalar_series(rows, ports, f"enable_{worker}")
        working = _optional_output_scalar_series(rows, ports, f"working_{worker}")
        indicators = [series for series in (enable, working) if series is not None]
        if indicators:
            busy_series.append(
                [
                    1 if any(series[row_index] > 0 for series in indicators) else 0
                    for row_index in range(len(rows))
                ]
            )
        else:
            busy_series.append(None)

    receipts: list[tuple[int, int, int]] = []
    for row_index, row in enumerate(rows):
        tick = int(row.tick)
        for worker in range(worker_count):
            value = accepted_series[worker][row_index]
            if value not in (0, 1):
                raise AssertionError(
                    f"worker {worker} accepted receipt at tick {tick} is {value}, expected 0 or 1"
                )
            prior = accepted_series[worker][row_index - 1] if row_index else 0
            if value and not prior:
                if ready_series[worker][row_index] <= 0:
                    raise AssertionError(
                        f"worker {worker} accepted a job at tick {tick} while not ready"
                    )
                owner = scalar_value(
                    observed_port_map(row, "output", ports["owner"]),
                    ports["owner"],
                )
                if owner != worker + 1:
                    raise AssertionError(
                        f"worker {worker} accepted at tick {tick} but dispatcher owner was {owner}"
                    )
                receipts.append((tick, row_index, worker))
    receipts.sort(key=lambda item: (item[0], item[2]))
    if len(receipts) != len(offers):
        raise AssertionError(
            f"expected {len(offers)} unique receipt edges, observed {len(receipts)} at ticks "
            f"{[tick for tick, _row, _worker in receipts]}"
        )
    receipt_ticks = [tick for tick, _row, _worker in receipts]
    if len(set(receipt_ticks)) != len(receipt_ticks):
        raise AssertionError(
            f"multiple workers acknowledged an offer on the same tick: {receipt_ticks}"
        )

    states = [
        _AssignmentState(
            round=round_index,
            offer=offer_index,
            worker=worker,
            recipe=recipe,
            assigned=crafts,
            receipt_row=row_index,
            receipt_tick=tick,
        )
        for (round_index, offer_index, recipe, crafts), (tick, row_index, worker) in zip(
            offers, receipts, strict=True
        )
    ]
    by_worker: dict[int, list[_AssignmentState]] = {worker: [] for worker in range(worker_count)}
    for state in states:
        by_worker[state.worker].append(state)

    for worker, entries in by_worker.items():
        entries.sort(key=lambda state: state.receipt_row)
        for position, state in enumerate(entries):
            next_receipt_row = (
                entries[position + 1].receipt_row if position + 1 < len(entries) else None
            )
            next_receipt_tick = (
                int(rows[next_receipt_row].tick) if next_receipt_row is not None else None
            )
            window_end = next_receipt_row if next_receipt_row is not None else len(rows)
            boundary_tick = (
                next_receipt_tick if next_receipt_tick is not None else int(rows[-1].tick)
            )
            release_row = next(
                (
                    row_index
                    for row_index in range(state.receipt_row + 1, window_end)
                    if accepted_series[worker][row_index] == 0
                ),
                None,
            )
            if release_row is None and next_receipt_row is not None:
                raise AssertionError(
                    f"worker {worker} missing release witness: local receipt from tick "
                    f"{state.receipt_tick} is still held at the next receipt at tick "
                    f"{next_receipt_tick} (overlapping assignment windows; round "
                    f"{state.round} offer {state.offer})"
                )
            if release_row is None:
                raise AssertionError(
                    f"worker {worker} missing release witness: local receipt from tick "
                    f"{state.receipt_tick} is still held at the settlement boundary at tick "
                    f"{boundary_tick} (stuck local receipt or partial trace; round "
                    f"{state.round} offer {state.offer})"
                )
            capture_skew_end = state.receipt_row + CAPTURE_READY_SKEW_TICKS
            for row_index in range(state.receipt_row + 1, release_row):
                if row_index <= capture_skew_end:
                    continue
                if ready_series[worker][row_index] > 0:
                    raise AssertionError(
                        f"worker {worker} returned ready prematurely at tick "
                        f"{int(rows[row_index].tick)} before releasing the receipt from tick "
                        f"{state.receipt_tick} (round {state.round} offer {state.offer})"
                    )

            ready_start = max(release_row, capture_skew_end + 1)
            idle_row = next(
                (
                    row_index
                    for row_index in range(ready_start, window_end)
                    if ready_series[worker][row_index] > 0
                ),
                None,
            )
            if idle_row is None and next_receipt_row is not None:
                raise AssertionError(
                    f"worker {worker} missing readiness witness: no ready return after "
                    f"releasing the receipt from tick {state.receipt_tick} before the next "
                    f"receipt at tick {next_receipt_tick} (overlapping assignment windows; "
                    f"round {state.round} offer {state.offer})"
                )
            if idle_row is None:
                raise AssertionError(
                    f"worker {worker} missing readiness witness: final assignment from receipt "
                    f"tick {state.receipt_tick} is unresolved at the settlement boundary at tick "
                    f"{boundary_tick} (partial or incomplete trace; round {state.round} offer "
                    f"{state.offer})"
                )
            state.idle_row = idle_row
            idle_tick = int(rows[idle_row].tick)
            state.ready_tick = idle_tick

            latched_row: int | None = None
            busy = False
            for row_index in range(state.receipt_row, idle_row + 1):
                row = rows[row_index]
                recipe_map = _strict_recipe_map(
                    observed_port_map(row, "output", ports[f"recipe_{worker}"])
                )
                remaining_map = _strict_recipe_map(
                    observed_port_map(row, "output", ports[f"remaining_work_{worker}"])
                )
                if (
                    latched_row is None
                    and recipe_map == {state.recipe: 1}
                    and remaining_map == {state.recipe: state.assigned}
                ):
                    latched_row = row_index
                    state.latched_tick = int(row.tick)
                if latched_row is not None:
                    worker_busy = busy_series[worker]
                    if worker_busy is not None:
                        if worker_busy[row_index] > 0:
                            busy = True
                    elif remaining_map:
                        busy = True
                if latched_row is not None and busy:
                    break
            if latched_row is None:
                raise AssertionError(
                    f"worker {worker} did not expose captured recipe {state.recipe!r} and "
                    f"count {state.assigned} for round {state.round} offer {state.offer} after "
                    f"receipt at tick {state.receipt_tick}"
                )
            if not busy:
                raise AssertionError(
                    f"worker {worker} has no evidence of going busy for round {state.round} "
                    f"offer {state.offer} between capture at tick {state.latched_tick} and "
                    f"readiness at tick {idle_tick}"
                )

            produced = sum(
                count
                for tick, event_worker, recipe, count in native_events
                if event_worker == worker
                and recipe == state.recipe
                and state.receipt_tick <= tick < idle_tick
            )
            if produced < state.assigned:
                raise AssertionError(
                    f"worker {worker} returned ready prematurely at tick {idle_tick} before "
                    f"sufficient independent native completions for round {state.round} offer "
                    f"{state.offer}: assigned {state.assigned} {state.recipe!r} after receipt at "
                    f"tick {state.receipt_tick}, observed {produced} native completions"
                )

    for row_index, value in enumerate(aggregate_accepted):
        tick = int(rows[row_index].tick)
        if value < 0 or value > worker_count:
            raise AssertionError(
                f"aggregate accepted receipt at tick {tick} is {value}, expected 0..{worker_count}"
            )
        if value:
            start = max(0, row_index - aggregate_skew)
            if not any(
                accepted_series[worker][candidate] > 0
                for worker in range(worker_count)
                for candidate in range(start, row_index + 1)
            ):
                raise AssertionError(
                    f"aggregate accepted receipt is stuck at {value} at tick {tick} with no "
                    f"local worker receipt within the measured {aggregate_skew}-tick skew"
                )

    settlement_tick = int(rows[-1].tick)
    for worker in range(worker_count):
        if accepted_series[worker][-1] != 0:
            raise AssertionError(
                f"worker {worker} local receipt is still held at the settlement boundary at tick "
                f"{settlement_tick} (stuck local receipt or partial trace)"
            )
        if ready_series[worker][-1] <= 0:
            raise AssertionError(
                f"worker {worker} is not ready at the settlement boundary at tick "
                f"{settlement_tick} (final assignment unresolved or partial trace)"
            )
    if aggregate_accepted[-1] != 0:
        raise AssertionError(
            f"aggregate accepted receipt is still {aggregate_accepted[-1]} at the settlement "
            f"boundary at tick {settlement_tick} (stuck aggregate receipt or partial trace)"
        )

    for tick, worker, recipe, count in native_events:
        entries = by_worker[worker]
        active_index = next(
            (
                index
                for index, state in enumerate(entries)
                if state.receipt_tick <= tick
                and (state.ready_tick is None or tick < state.ready_tick)
            ),
            None,
        )
        if active_index is None:
            raise AssertionError(
                f"unassigned native completion at tick {tick}: worker {worker} produced "
                f"{recipe} while no assignment was active"
            )
        active = entries[active_index]
        if recipe == active.recipe:
            active.native_by_recipe[recipe] = active.native_by_recipe.get(recipe, 0) + count
            continue
        previous = entries[active_index - 1] if active_index > 0 else None
        if previous is not None and previous.recipe == recipe:
            previous.native_by_recipe[recipe] = previous.native_by_recipe.get(recipe, 0) + count
            continue
        raise AssertionError(
            f"unassigned native completion at tick {tick}: worker {worker} produced {recipe} "
            f"while active assignment was {active.recipe} (round {active.round} offer "
            f"{active.offer})"
        )

    records: list[AssignmentRecord] = []
    excess: dict[str, int] = {}
    shortage: dict[str, int] = {}
    for state in states:
        native = state.native_by_recipe.get(state.recipe, 0)
        extra = max(0, native - state.assigned)
        missing = max(0, state.assigned - native)
        if extra:
            excess[state.recipe] = excess.get(state.recipe, 0) + extra
        if missing:
            shortage[state.recipe] = shortage.get(state.recipe, 0) + missing
        records.append(
            AssignmentRecord(
                round=state.round,
                offer=state.offer,
                worker=state.worker,
                recipe=state.recipe,
                assigned_crafts=state.assigned,
                accepted_tick=state.receipt_tick,
                ready_tick=state.ready_tick,
                latched_tick=state.latched_tick,
                native_crafts=native,
                extra_crafts=extra,
                shortage_crafts=missing,
                extra={state.recipe: extra} if extra else {},
            )
        )
    return records, excess, shortage


def _peak_concurrent_workers(
    rows: Sequence[Any],
    records: Sequence[AssignmentRecord],
) -> int:
    peak = 0
    for row in rows:
        tick = int(row.tick)
        active = sum(
            1
            for record in records
            if record.accepted_tick <= tick
            and (record.ready_tick is None or tick < record.ready_tick)
        )
        peak = max(peak, active)
    return peak


def analyze_production(
    artifacts: RunArtifacts,
    rounds: Sequence[Sequence[Mapping[str, int]]],
    *,
    initial_stock: Mapping[str, int],
    pool: WorkerPoolBlueprint,
) -> ProductionAnalysis:
    """Independently audit offers, per-worker completions, public stock and item conservation."""

    validate_production_rounds(rounds)
    ports = pool_ports_by_name(pool)
    rows = artifacts.trace.rows
    if not rows:
        raise AssertionError("empty production trace")
    boundaries = round_complete_rows(artifacts)
    if len(boundaries) != len(rounds):
        raise AssertionError(f"expected {len(rounds)} completed rounds, observed {len(boundaries)}")
    final_row = boundaries[-1]
    stock_port = ports["stock"]
    finished_total_port = ports["finished_total"]
    final_public_stock = item_map_from_row(final_row, stock_port)
    round_boundary_stocks = tuple(
        item_map_from_row(boundary, stock_port) for boundary in boundaries
    )
    round_boundary_crafts = tuple(
        recipe_map_from_row(boundary, finished_total_port) for boundary in boundaries
    )

    worker_count = len(pool.machine_entities)
    accepted_crafts: dict[str, int] = {}
    accepted_jobs = 0
    for round_offers in rounds:
        for offer in round_offers:
            accepted_jobs += 1
            recipe = offer_recipe(offer)
            accepted_crafts[recipe] = accepted_crafts.get(recipe, 0) + offer_crafts(offer)

    native_events = _native_completion_events(rows, worker_count)
    _observe_completion_streams(rows, ports, worker_count, native_events)
    records, excess_crafts, shortage_crafts = _audit_assignments(
        rows, ports, worker_count, rounds, native_events
    )
    actual_crafts: dict[str, int] = {}
    for _tick, _worker, recipe, count in native_events:
        actual_crafts[recipe] = actual_crafts.get(recipe, 0) + count
    per_assignment_actual = tuple(
        {record.recipe: record.native_crafts} if record.native_crafts else {} for record in records
    )
    per_assignment_extra = tuple(record.extra for record in records)
    per_assignment_shortage = tuple(record.shortage_crafts for record in records)
    peak = _peak_concurrent_workers(rows, records)

    # Final system inventory: public logistic stock plus machine buffers and inserter hands.
    system_items = dict(final_public_stock)
    final_machines: list[Mapping[str, object]] = []
    for index in range(worker_count):
        machine = cast(Mapping[str, object], final_row.probes[f"machine_{index}"])
        fields = cast(Mapping[str, object], machine.get("fields", {}))
        final_machines.append(fields)
        _add_items(system_items, _int_probe_inventory(machine, "crafter_input"))
        _add_items(system_items, _int_probe_inventory(machine, "crafter_output"))
        requester = cast(Mapping[str, object], final_row.probes[f"requester_{index}"])
        _add_items(system_items, _int_probe_inventory(requester, "chest"))
        _add_items(
            system_items,
            _probe_held_stack(
                cast(Mapping[str, object], final_row.probes[f"input_inserter_{index}"])
            ),
        )
        _add_items(
            system_items,
            _probe_held_stack(
                cast(Mapping[str, object], final_row.probes[f"output_inserter_{index}"])
            ),
        )
    robot_probe = cast(Mapping[str, object], final_row.probes.get("robots", {}))
    robot_fields = cast(Mapping[str, object], robot_probe.get("fields", {}))
    robot_cargo = robot_fields.get("logistic_robot_cargo")
    if isinstance(robot_cargo, Mapping):
        _add_items(system_items, cast(Mapping[str, int], robot_cargo))
    system_items = {item: count for item, count in system_items.items() if count}

    expected: dict[str, int] = {item: int(count) for item, count in initial_stock.items()}
    for recipe_name, crafts in actual_crafts.items():
        recipe = CATALOG.recipe_named(recipe_name)
        expected[recipe.product] = expected.get(recipe.product, 0) + int(
            recipe.product_amount * crafts
        )
        for item, amount in recipe.ingredients.items():
            expected[item] = expected.get(item, 0) - int(amount * crafts)
    expected = {item: count for item, count in expected.items() if count}

    reconciliation = {
        item: system_items.get(item, 0) - expected.get(item, 0)
        for item in sorted(set(system_items) | set(expected))
        if system_items.get(item, 0) != expected.get(item, 0)
    }

    robots_signals = observed_port_map(final_row, "output", ports["robots"])
    robots_available = int(robots_signals.get("virtual:signal-A:normal", 0))
    robots_total = int(robots_signals.get("virtual:signal-B:normal", 0))

    final_target_count = final_public_stock.get("fast-splitter", 0)
    requester_trash: list[object] = []
    for index in range(worker_count):
        requester = cast(Mapping[str, object], final_row.probes[f"requester_{index}"])
        fields = cast(Mapping[str, object], requester.get("fields", {}))
        requester_trash.append(fields.get("logistic_sections_meta"))

    return ProductionAnalysis(
        rounds=tuple(tuple(dict(offer) for offer in round_offers) for round_offers in rounds),
        accepted_crafts=accepted_crafts,
        accepted_jobs=accepted_jobs,
        actual_crafts=actual_crafts,
        final_public_stock=final_public_stock,
        final_system_items=system_items,
        expected_system_items=expected,
        invariants={
            "rail_balance_terms": sum(system_items.values()) - sum(expected.values()),
        },
        reconciliation=reconciliation,
        peak_concurrent_workers=peak,
        elapsed_rows=len(rows),
        elapsed_ticks=int(final_row.tick) - int(rows[0].tick),
        per_assignment_actual=per_assignment_actual,
        per_assignment_extra=per_assignment_extra,
        per_assignment_shortage=per_assignment_shortage,
        assignments=tuple(records),
        excess_crafts=excess_crafts,
        shortage_crafts=shortage_crafts,
        round_boundary_stocks=round_boundary_stocks,
        round_boundary_crafts=round_boundary_crafts,
        final_machines=tuple(final_machines),
        final_requester_trash=tuple(requester_trash),
        robots_available=robots_available,
        robots_total=robots_total,
        final_target_count=final_target_count,
        missing_target=max(0, int(TARGETS["fast-splitter"]) - final_target_count),
    )


def audit_decisions(
    analysis: ProductionAnalysis,
    *,
    scheduler: DeterministicMallScheduler,
    initial_stock: Mapping[str, int],
) -> None:
    """Replay the Python decision policy against the final run's settled states."""

    stock = {item: int(count) for item, count in initial_stock.items()}
    for round_index, round_offers in enumerate(analysis.rounds, start=1):
        jobs = _plan_round(scheduler, stock)
        expected = tuple(job_offer(job) for job in jobs)
        actual = tuple(dict(offer) for offer in round_offers)
        if expected != actual:
            raise AssertionError(
                f"round {round_index} decisions do not match the observed public state: "
                f"expected={expected} actual={actual} stock={stock}"
            )
        stock = dict(analysis.round_boundary_stocks[round_index - 1])
    final_expected = _plan_round(scheduler, stock)
    if final_expected:
        raise AssertionError(
            "final settled public state still has schedulable work: "
            f"{[job_offer(job) for job in final_expected]}"
        )


__all__ = [
    "DEFAULT_MAX_BATCH_CRAFTS",
    "DEFAULT_MAX_ROWS",
    "DEFAULT_ROUND_SETTLE_TICKS",
    "LEAN_STOCK",
    "RESEARCH",
    "ROBOT_COUNT",
    "SURPLUS_STOCK",
    "TARGETS",
    "DecisionRecord",
    "ProductionAnalysis",
    "ProductionDiscovery",
    "ProductionStall",
    "analyze_production",
    "assert_prefix_matches",
    "build_production_fixture",
    "discover_production_plan",
    "item_map_from_row",
    "job_offer",
    "offer_crafts",
    "offer_recipe",
    "observation_is_quiescent",
    "I32_MAX",
    "pool_ports_by_name",
    "production_actions",
    "production_probe_specs",
    "production_ports",
    "recipe_map_from_row",
    "round_complete_rows",
    "run_production",
    "validate_production_rounds",
]
