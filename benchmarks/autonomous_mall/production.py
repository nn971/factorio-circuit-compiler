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
                    "fields": ["logistic_sections_meta"],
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
    return int(next(iter(offer.values())))


def offer_recipe(offer: Mapping[str, int]) -> str:
    key = next(iter(offer))
    kind, name, quality = key.split(":")
    if kind != "recipe" or quality != "normal":
        raise ValueError(f"unsupported offer key {key!r}")
    return name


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
) -> Fixture:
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
        research=RESEARCH,
        power=False,
        rounds=rounds,
        early_finish=True,
        round_settle_ticks=round_settle_ticks,
        worker_count=len(pool.machine_entities),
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


def analyze_production(
    artifacts: RunArtifacts,
    rounds: Sequence[Sequence[Mapping[str, int]]],
    *,
    initial_stock: Mapping[str, int],
    pool: WorkerPoolBlueprint,
) -> ProductionAnalysis:
    """Independently audit offers, per-worker completions, public stock and item conservation."""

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
    actual_crafts = recipe_map_from_row(final_row, finished_total_port)
    round_boundary_stocks = tuple(
        item_map_from_row(boundary, stock_port) for boundary in boundaries
    )
    round_boundary_crafts = tuple(
        recipe_map_from_row(boundary, finished_total_port) for boundary in boundaries
    )

    accepted_crafts: dict[str, int] = {}
    accepted_jobs = 0
    per_assignment_actual: list[dict[str, int]] = []
    per_assignment_extra: list[dict[str, int]] = []

    worker_count = len(pool.machine_entities)
    completed_ports = [ports[f"completed_{index}"] for index in range(worker_count)]
    ready_ports = [ports[f"ready_{index}"] for index in range(worker_count)]
    accepted_ports = [ports[f"accepted_{index}"] for index in range(worker_count)]
    owner_port = ports["owner"]
    completed_previous: dict[int, dict[str, int]] = {index: {} for index in range(worker_count)}
    assignment_rows: list[tuple[int, int, int, Mapping[str, int]]] = []

    for round_index, round_offers in enumerate(rounds, start=1):
        for offer in round_offers:
            accepted_jobs += 1
            recipe = offer_recipe(offer)
            accepted_crafts[recipe] = accepted_crafts.get(recipe, 0) + offer_crafts(offer)
        # Locate each offer's accepted receipt and its anonymous owner.
        for offer_index, offer in enumerate(round_offers, start=1):
            accepted_row = None
            for row in rows:
                sequence = row.raw.get("sequence")
                if not isinstance(sequence, Mapping):
                    continue
                if sequence.get("round") != round_index:
                    continue
                if sequence.get("offer") != offer_index:
                    continue
                if sequence.get("phase") != "offer_accept":
                    continue
                accepted_value = scalar_value(
                    observed_port_map(row, "output", ports["accepted"]), ports["accepted"]
                )
                if accepted_value >= 1:
                    accepted_row = row
                    break
            if accepted_row is None:
                raise AssertionError(f"round {round_index} offer {offer_index} was never accepted")
            owner = scalar_value(observed_port_map(accepted_row, "output", owner_port), owner_port)
            if owner < 1 or owner > worker_count:
                raise AssertionError(f"accepted owner {owner} is outside 1..{worker_count}")
            assignment_rows.append((round_index, offer_index, owner - 1, offer))
        boundary = boundaries[round_index - 1]
        round_actual: dict[str, int] = {}
        round_extra: dict[str, int] = {}
        assigned_by_worker = {index: 0 for index in range(worker_count)}
        assigned_recipe_by_worker: dict[int, str] = {}
        for r_index, _offer_index, owner, offer in assignment_rows:
            if r_index == round_index:
                assigned_by_worker[owner] += offer_crafts(offer)
                assigned_recipe_by_worker[owner] = offer_recipe(offer)
        for worker in range(worker_count):
            current = recipe_map_from_row(boundary, completed_ports[worker])
            previous = completed_previous[worker]
            delta: dict[str, int] = {}
            for recipe in set(current) | set(previous):
                change = current.get(recipe, 0) - previous.get(recipe, 0)
                if change:
                    delta[recipe] = change
            for recipe, count in delta.items():
                round_actual[recipe] = round_actual.get(recipe, 0) + count
            assigned = assigned_by_worker[worker]
            actual = sum(delta.values())
            expected_recipe = assigned_recipe_by_worker.get(worker)
            extra_value = actual - assigned
            if extra_value:
                key = expected_recipe or "<idle>"
                round_extra[key] = round_extra.get(key, 0) + extra_value
            completed_previous[worker] = current
        per_assignment_actual.append(round_actual)
        per_assignment_extra.append(round_extra)

    # Concurrency: after the first worker receipt, count workers that are not ready.
    peak = 0
    started = False
    for row in rows:
        if not started:
            if any(
                scalar_value(observed_port_map(row, "output", accepted_ports[i]), accepted_ports[i])
                for i in range(worker_count)
            ):
                started = True
            else:
                continue
        busy = sum(
            1
            for i in range(worker_count)
            if scalar_value(observed_port_map(row, "output", ready_ports[i]), ready_ports[i]) == 0
        )
        peak = max(peak, busy)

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
        per_assignment_actual=tuple(per_assignment_actual),
        per_assignment_extra=tuple(per_assignment_extra),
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
    "pool_ports_by_name",
    "production_actions",
    "production_probe_specs",
    "production_ports",
    "recipe_map_from_row",
    "round_complete_rows",
    "run_production",
]
