"""Closed-loop fixture builder, independent trace audit and policy comparison for Milestone M."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

from tools.factorio_test.blueprints import make_fixture
from tools.factorio_test.compare import observed_port_map, scalar_value
from tools.factorio_test.fixture import Fixture, PortBinding, validate_fixture
from tools.factorio_test.records import RunArtifacts

from .closed_loop import ClosedLoopBlueprint
from .controller import reference_dispatch_offers
from .production import (
    RESEARCH,
    ROBOT_COUNT,
    AssignmentRecord,
    _add_items,
    _audit_assignments,
    _int_probe_inventory,
    _native_completion_events,
    _observe_completion_streams,
    _peak_concurrent_workers,
    _probe_held_stack,
    item_map_from_row,
)

I32_MAX: int = 2**31 - 1

_CONTROLLER_OUTPUT_PORTS: tuple[str, ...] = (
    "request",
    "offer",
    "valid",
    "reader_recipe",
    "settled",
    "blocked",
    "fault",
    "phase",
    "pending_offer",
    "budget",
    "planned",
    "accepted_crafts",
    "actual_crafts",
    "shortage",
    "blocked_reason",
)
_CONTROLLER_INPUT_TAPS: tuple[str, ...] = (
    "controller_stock",
    "controller_finished_total",
    "controller_ingredients",
    "controller_accepted",
    "controller_available",
    "controller_robots",
)
_POOL_OBSERVATIONS: tuple[str, ...] = (
    "accepted",
    "available",
    "finished",
    "finished_valid",
    "finished_total",
    "stock",
    "robots",
    "reader_ingredients",
    "owner",
)


def closed_loop_trace_ports(blueprint: ClosedLoopBlueprint) -> tuple[PortBinding, ...]:
    """The public ports recorded by closed-loop fixtures (all inputs and audited outputs)."""

    by_name = {port.name: port for port in blueprint.public_ports}
    names = ["target", "enable", *_CONTROLLER_OUTPUT_PORTS, *_POOL_OBSERVATIONS]
    names.extend(_CONTROLLER_INPUT_TAPS)
    for index in range(blueprint.worker_count):
        names.extend(
            f"{prefix}_{index}"
            for prefix in (
                "ready",
                "accepted",
                "recipe",
                "remaining_work",
                "completed",
                "enable",
                "working",
            )
        )
    missing = [name for name in names if name not in by_name]
    if missing:
        raise KeyError(f"closed-loop blueprint is missing ports: {missing}")
    return tuple(by_name[name] for name in names)


def closed_loop_audit_ports(blueprint: ClosedLoopBlueprint) -> tuple[PortBinding, ...]:
    """Ports needed for the independent closed-loop audit and policy windows, without the
    controller-only diagnostic taps used by the replay comparison."""

    by_name = {port.name: port for port in blueprint.public_ports}
    names = [
        "target",
        "enable",
        "request",
        "offer",
        "valid",
        "settled",
        "blocked",
        "fault",
        "accepted",
        "available",
        "finished",
        "finished_valid",
        "finished_total",
        "stock",
        "robots",
        "owner",
    ]
    for index in range(blueprint.worker_count):
        names.extend(
            f"{prefix}_{index}"
            for prefix in (
                "ready",
                "accepted",
                "recipe",
                "remaining_work",
                "completed",
                "enable",
                "working",
            )
        )
    missing = [name for name in names if name not in by_name]
    if missing:
        raise KeyError(f"closed-loop blueprint is missing ports: {missing}")
    return tuple(by_name[name] for name in names)


def closed_loop_probes(blueprint: ClosedLoopBlueprint) -> list[dict[str, object]]:
    """Probes: lightweight native completion probes every row and final inventory compartments."""

    probes: list[dict[str, object]] = []
    for index in range(blueprint.worker_count):
        probes.extend(
            [
                {
                    "name": f"machine_{index}",
                    "entity": blueprint.machine_entities[index],
                    "fields": ["recipe", "products_finished"],
                    "inventories": [],
                },
                {
                    "name": f"machine_final_{index}",
                    "entity": blueprint.machine_entities[index],
                    "fields": ["recipe", "products_finished"],
                    "inventories": ["crafter_input", "crafter_output"],
                    "final_only": True,
                },
                {
                    "name": f"requester_final_{index}",
                    "entity": blueprint.requester_entities[index],
                    "fields": ["logistic_sections_meta", "logistic_sections"],
                    "inventories": ["chest"],
                    "final_only": True,
                },
                {
                    "name": f"input_inserter_final_{index}",
                    "entity": blueprint.input_inserter_entities[index],
                    "fields": ["held_stack"],
                    "final_only": True,
                },
                {
                    "name": f"output_inserter_final_{index}",
                    "entity": blueprint.output_inserter_entities[index],
                    "fields": ["held_stack"],
                    "final_only": True,
                },
            ]
        )
    probes.extend(
        [
            {
                "name": "reader_machine",
                "entity": blueprint.reader_entity,
                "fields": ["recipe", "products_finished"],
                "inventories": [],
            },
            {
                "name": "reader_final",
                "entity": blueprint.reader_entity,
                "fields": ["recipe", "products_finished"],
                "inventories": ["crafter_input", "crafter_output"],
                "final_only": True,
            },
        ]
    )
    return probes


def closed_loop_actions(
    blueprint: ClosedLoopBlueprint,
    *,
    initial_stock: Mapping[str, int],
    robots: int,
) -> list[dict[str, object]]:
    actions: list[dict[str, object]] = []
    storages = blueprint.storage_entities or (blueprint.storage_entities[0],)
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
    roboports = blueprint.extra_roboport_entities[: blueprint.worker_count] or (
        blueprint.roboport_entity,
    )
    base, remainder = divmod(int(robots), len(roboports))
    for index, roboport in enumerate(roboports):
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


def _target_vector(target: Mapping[str, int]) -> dict[str, int]:
    return {f"item:{item}:normal": int(count) for item, count in target.items() if int(count)}


def _build_schedule(
    *,
    target: Mapping[str, int],
    target_changes: Sequence[tuple[int, Mapping[str, int]]],
    enable_changes: Sequence[tuple[int, int]],
    initial_enable: int,
) -> list[dict[str, object]]:
    events: dict[int, dict[str, object]] = {
        0: {"target": _target_vector(target), "enable": int(initial_enable)}
    }
    for tick, new_target in target_changes:
        if tick < 0:
            raise ValueError("target change ticks must be non-negative")
        events.setdefault(int(tick), {})["target"] = _target_vector(new_target)
    for tick, enabled in enable_changes:
        if tick < 0:
            raise ValueError("enable change ticks must be non-negative")
        events.setdefault(int(tick), {})["enable"] = int(enabled)
    if 0 in enable_changes:
        pass
    last = max(events)
    schedule: list[dict[str, object]] = [{} for _ in range(last + 1)]
    for tick, fields in events.items():
        schedule[tick] = dict(fields)
    return schedule


def build_closed_loop_fixture(
    blueprint: ClosedLoopBlueprint,
    *,
    engine_version: str,
    run_id: str,
    case: str,
    initial_stock: Mapping[str, int],
    target: Mapping[str, int],
    robots: int = ROBOT_COUNT,
    record_rows: int = 60_000,
    target_changes: Sequence[tuple[int, Mapping[str, int]]] = (),
    enable_changes: Sequence[tuple[int, int]] = (),
    initial_enable: int = 1,
    stop_on_settled: bool = True,
    stop_port: str | None = None,
    stop_ticks: int = 2,
    stop_after_tick: int = 0,
    research: Sequence[str] = RESEARCH,
    trace_ports: Sequence[PortBinding] | None = None,
) -> Fixture:
    ports = tuple(trace_ports) if trace_ports is not None else closed_loop_trace_ports(blueprint)
    schedule = _build_schedule(
        target=target,
        target_changes=target_changes,
        enable_changes=enable_changes,
        initial_enable=initial_enable,
    )
    selected_stop = stop_port
    if selected_stop is None and stop_on_settled:
        selected_stop = "settled"
    fixture = make_fixture(
        case=case,
        run_id=run_id,
        engine_version=engine_version,
        blueprint=blueprint.blueprint_string,
        ports=ports,
        driven_ports=["target", "enable"],
        schedule=schedule,
        record_rows=record_rows,
        deadline_ticks=record_rows + 2_000,
        power=False,
        probes=closed_loop_probes(blueprint),
        actions=closed_loop_actions(blueprint, initial_stock=initial_stock, robots=robots),
        research=research,
        early_finish=selected_stop is not None,
        sparse_schedule=True,
        hold_schedule=True,
        stop_port=selected_stop,
        stop_ticks=stop_ticks if selected_stop is not None else 0,
        stop_after_tick=stop_after_tick,
    )
    validate_fixture(fixture)
    return fixture


# --------------------------------------------------------------------------- independent audit


@dataclass(frozen=True, slots=True)
class ClosedLoopOffer:
    index: int
    recipe: str
    crafts: int
    payload: Mapping[str, int]
    transaction_row: int
    transaction_tick: int
    receipt_row: int
    receipt_tick: int
    worker: int


@dataclass(frozen=True, slots=True)
class ClosedLoopAnalysis:
    offers: tuple[Mapping[str, int], ...]
    offer_records: tuple[ClosedLoopOffer, ...]
    assignments: tuple[AssignmentRecord, ...]
    accepted_crafts: Mapping[str, int]
    actual_crafts: Mapping[str, int]
    excess_crafts: Mapping[str, int]
    shortage_crafts: Mapping[str, int]
    final_public_stock: Mapping[str, int]
    final_system_items: Mapping[str, int]
    expected_system_items: Mapping[str, int]
    reconciliation: Mapping[str, int]
    peak_concurrent_workers: int
    elapsed_rows: int
    elapsed_ticks: int
    final_machines: tuple[Mapping[str, object], ...]
    final_requester_trash: tuple[object, ...]
    robots_available: int
    robots_total: int
    final_target: Mapping[str, int]
    missing_target: Mapping[str, int]
    final_settled: int
    final_blocked: int
    final_fault: int


def _port_map(row: Any, port: PortBinding) -> Mapping[str, int]:
    return observed_port_map(row, port.direction, port)


def _port_scalar(row: Any, port: PortBinding) -> int:
    return scalar_value(_port_map(row, port), port)


def _port_items(row: Any, port: PortBinding) -> dict[str, int]:
    result: dict[str, int] = {}
    for key, count in _port_map(row, port).items():
        parts = key.split(":")
        if len(parts) == 3 and parts[0] == "item" and parts[2] == "normal":
            result[parts[1]] = int(count)
    return result


def _port_recipes(row: Any, port: PortBinding) -> dict[str, int]:
    result: dict[str, int] = {}
    for key, count in _port_map(row, port).items():
        parts = key.split(":")
        if len(parts) == 3 and parts[0] == "recipe" and parts[2] == "normal":
            result[parts[1]] = int(count)
    return result


def _validate_offer(
    payload: Mapping[str, int],
    blueprint: ClosedLoopBlueprint,
) -> tuple[str, int]:
    if len(payload) != 1:
        raise AssertionError(f"an offered job must carry exactly one recipe lane: {payload}")
    key, count = next(iter(payload.items()))
    parts = key.split(":")
    if len(parts) != 3 or parts[0] != "recipe" or parts[2] != "normal":
        raise AssertionError(f"unsupported offered signal key {key!r}")
    recipe_name = parts[1]
    if recipe_name not in blueprint.metadata.recipe_ranks:
        raise AssertionError(f"offered unknown recipe {recipe_name!r}")
    if type(count) is not int or count <= 0 or count > I32_MAX:
        raise AssertionError(f"offered craft count for {recipe_name!r} is invalid: {count!r}")
    recipe = next(recipe for recipe in blueprint.metadata.recipes if recipe.name == recipe_name)
    for item, amount in recipe.ingredients.items():
        if count * int(amount) > I32_MAX:
            raise AssertionError(f"offer of {recipe_name!r} overflows ingredient {item!r}")
    yield_amount = int(recipe.product_amount)
    if count * yield_amount > I32_MAX:
        raise AssertionError(f"offer of {recipe_name!r} overflows its product count")
    return recipe_name, count


def derive_closed_loop_offers(
    rows: Sequence[Any],
    ports: Mapping[str, PortBinding],
    blueprint: ClosedLoopBlueprint,
) -> tuple[tuple[ClosedLoopOffer, ...], tuple[Mapping[str, int], ...]]:
    valid_port = ports["valid"]
    request_port = ports["request"]
    offer_port = ports["offer"]
    transactions: list[tuple[int, int, dict[str, int]]] = []
    previous_valid = 0
    for row_index, row in enumerate(rows):
        valid = _port_scalar(row, valid_port)
        request = _port_scalar(row, request_port)
        offer = {key: int(count) for key, count in _port_map(row, offer_port).items() if count}
        if valid and not previous_valid:
            if row_index == 0:
                raise AssertionError(f"valid rose without a payload lead at row {row_index}")
            if request <= 0:
                raise AssertionError(
                    f"valid rose without request at tick {int(row.tick)} row {row_index}"
                )
            if not offer:
                raise AssertionError(
                    f"valid rose with an empty offer at tick {int(row.tick)} row {row_index}"
                )
            previous = rows[row_index - 1]
            previous_offer = {
                key: int(count) for key, count in _port_map(previous, offer_port).items() if count
            }
            if previous_offer != offer:
                raise AssertionError(
                    f"offer payload was not stable before valid at tick {int(row.tick)} "
                    f"row {row_index}: previous={previous_offer} current={offer}"
                )
            if _port_scalar(previous, valid_port) != 0 or _port_scalar(previous, request_port) != 0:
                raise AssertionError(
                    f"request or valid was still high before the transaction at tick "
                    f"{int(row.tick)} row {row_index}"
                )
            transactions.append((row_index, int(row.tick), offer))
        elif valid and previous_valid:
            if offer != transactions[-1][2]:
                raise AssertionError(
                    f"offer payload changed while valid was held at tick {int(row.tick)} "
                    f"row {row_index}"
                )
        previous_valid = valid

    receipts: list[tuple[int, int, int]] = []
    previous_accepted = [0] * blueprint.worker_count
    for row_index, row in enumerate(rows):
        accepted = [
            _port_scalar(row, ports[f"accepted_{worker}"])
            for worker in range(blueprint.worker_count)
        ]
        for worker in range(blueprint.worker_count):
            if accepted[worker] and not previous_accepted[worker]:
                receipts.append((row_index, int(row.tick), worker))
        previous_accepted = accepted
    if len(receipts) != len(transactions):
        raise AssertionError(
            f"expected {len(transactions)} receipt edges, observed {len(receipts)}"
        )
    records: list[ClosedLoopOffer] = []
    offers: list[Mapping[str, int]] = []
    for index, ((t_row, t_tick, payload), (r_row, r_tick, worker)) in enumerate(
        zip(transactions, receipts, strict=True), start=1
    ):
        if r_tick < t_tick:
            raise AssertionError(f"receipt at tick {r_tick} precedes its offer at tick {t_tick}")
        receipt_offer = {
            key: int(count) for key, count in _port_map(rows[r_row], offer_port).items() if count
        }
        if receipt_offer != payload:
            raise AssertionError(
                f"offer changed before receipt at tick {r_tick}: expected {payload}, "
                f"observed {receipt_offer}"
            )
        if (
            _port_scalar(rows[r_row], valid_port) <= 0
            or _port_scalar(rows[r_row], request_port) <= 0
        ):
            raise AssertionError(f"receipt at tick {r_tick} without request/valid held")
        recipe, crafts = _validate_offer(payload, blueprint)
        records.append(
            ClosedLoopOffer(
                index=index,
                recipe=recipe,
                crafts=crafts,
                payload=dict(payload),
                transaction_row=t_row,
                transaction_tick=t_tick,
                receipt_row=r_row,
                receipt_tick=r_tick,
                worker=worker,
            )
        )
        offers.append(dict(payload))
    return tuple(records), tuple(offers)


def _expected_system_items(
    metadata_recipes: Sequence[Any],
    initial_stock: Mapping[str, int],
    actual_crafts: Mapping[str, int],
) -> dict[str, int]:
    expected = {item: int(count) for item, count in initial_stock.items() if int(count)}
    by_name = {recipe.name: recipe for recipe in metadata_recipes}
    for recipe_name, crafts in actual_crafts.items():
        recipe = by_name[recipe_name]
        expected[recipe.product] = expected.get(recipe.product, 0) + int(
            recipe.product_amount * crafts
        )
        for item, amount in recipe.ingredients.items():
            expected[item] = expected.get(item, 0) - int(amount * crafts)
    return {item: count for item, count in expected.items() if count}


def analyze_closed_loop(
    artifacts: RunArtifacts,
    blueprint: ClosedLoopBlueprint,
    *,
    initial_stock: Mapping[str, int],
    external_stock: Mapping[str, int] | None = None,
    ports: Mapping[str, PortBinding] | None = None,
) -> ClosedLoopAnalysis:
    """Audit one closed-loop trace.

    ``external_stock`` accounts for controlled harness item additions after tick zero.  The
    default fixture injects only the declared initial stock; adversarial restoration fixtures add
    material later through explicit actions, and those additions belong in the conserved balance.
    """

    if ports is None:
        ports = {port.name: port for port in closed_loop_trace_ports(blueprint)}
    rows = artifacts.trace.rows
    if not rows:
        raise AssertionError("empty closed-loop trace")
    worker_count = blueprint.worker_count
    offer_records, offers = derive_closed_loop_offers(rows, ports, blueprint)
    native_events = _native_completion_events(rows, worker_count)
    _observe_completion_streams(rows, ports, worker_count, native_events)
    records, excess_crafts, shortage_crafts = _audit_assignments(
        rows, ports, worker_count, (offers,), native_events
    )
    accepted_crafts: dict[str, int] = {}
    for record in offer_records:
        accepted_crafts[record.recipe] = accepted_crafts.get(record.recipe, 0) + record.crafts
    actual_crafts: dict[str, int] = {}
    for _tick, _worker, recipe, count in native_events:
        actual_crafts[recipe] = actual_crafts.get(recipe, 0) + count
    final_row = rows[-1]
    final_public_stock = item_map_from_row(final_row, ports["stock"])
    system_items = dict(final_public_stock)
    final_machines: list[Mapping[str, object]] = []
    for index in range(worker_count):
        machine = cast(Mapping[str, object], final_row.probes[f"machine_final_{index}"])
        fields = cast(Mapping[str, object], machine.get("fields", {}))
        final_machines.append(fields)
        _add_items(system_items, _int_probe_inventory(machine, "crafter_input"))
        _add_items(system_items, _int_probe_inventory(machine, "crafter_output"))
        requester = cast(Mapping[str, object], final_row.probes[f"requester_final_{index}"])
        _add_items(system_items, _int_probe_inventory(requester, "chest"))
        _add_items(
            system_items,
            _probe_held_stack(
                cast(Mapping[str, object], final_row.probes[f"input_inserter_final_{index}"])
            ),
        )
        _add_items(
            system_items,
            _probe_held_stack(
                cast(Mapping[str, object], final_row.probes[f"output_inserter_final_{index}"])
            ),
        )
    if "reader_final" in final_row.probes:
        reader = cast(Mapping[str, object], final_row.probes["reader_final"])
        _add_items(system_items, _int_probe_inventory(reader, "crafter_input"))
        _add_items(system_items, _int_probe_inventory(reader, "crafter_output"))
    system_items = {item: count for item, count in system_items.items() if count}
    expected = _expected_system_items(blueprint.metadata.recipes, initial_stock, actual_crafts)
    for item, count in (external_stock or {}).items():
        amount = int(count)
        if amount:
            expected[item] = expected.get(item, 0) + amount
    expected = {item: count for item, count in expected.items() if count}
    reconciliation = {
        item: system_items.get(item, 0) - expected.get(item, 0)
        for item in sorted(set(system_items) | set(expected))
        if system_items.get(item, 0) != expected.get(item, 0)
    }
    robots_signals = _port_map(final_row, ports["robots"])
    robots_available = int(robots_signals.get("virtual:signal-A:normal", 0))
    robots_total = int(robots_signals.get("virtual:signal-B:normal", 0))
    final_target = _port_items(final_row, ports["target"])
    missing_target = {
        item: count - final_public_stock.get(item, 0)
        for item, count in sorted(final_target.items())
        if count - final_public_stock.get(item, 0) > 0
    }
    requester_trash: list[object] = []
    for index in range(worker_count):
        requester = cast(Mapping[str, object], final_row.probes[f"requester_final_{index}"])
        fields = cast(Mapping[str, object], requester.get("fields", {}))
        requester_trash.append(fields.get("logistic_sections_meta"))
    return ClosedLoopAnalysis(
        offers=offers,
        offer_records=offer_records,
        assignments=tuple(records),
        accepted_crafts=accepted_crafts,
        actual_crafts=actual_crafts,
        excess_crafts=excess_crafts,
        shortage_crafts=shortage_crafts,
        final_public_stock=final_public_stock,
        final_system_items=system_items,
        expected_system_items=expected,
        reconciliation=reconciliation,
        peak_concurrent_workers=_peak_concurrent_workers(rows, records),
        elapsed_rows=len(rows),
        elapsed_ticks=int(final_row.tick) - int(rows[0].tick),
        final_machines=tuple(final_machines),
        final_requester_trash=tuple(requester_trash),
        robots_available=robots_available,
        robots_total=robots_total,
        final_target=final_target,
        missing_target=missing_target,
        final_settled=_port_scalar(final_row, ports["settled"]),
        final_blocked=_port_scalar(final_row, ports["blocked"]),
        final_fault=_port_scalar(final_row, ports["fault"]),
    )


# --------------------------------------------------------------------------- policy window audit


@dataclass(slots=True)
class PolicyWindow:
    snapshot_row: int
    snapshot_tick: int
    snapshot_stock: Mapping[str, int]
    snapshot_target: Mapping[str, int]
    expected: tuple[tuple[str, int], ...]
    matched: list[ClosedLoopOffer] = field(default_factory=list)


def _robots_idle(row: Any, robots_port: PortBinding) -> bool:
    signals = _port_map(row, robots_port)
    available = int(signals.get("virtual:signal-A:normal", 0))
    total = int(signals.get("virtual:signal-B:normal", 0))
    return total > 0 and available == total


def _settled_row(
    row: Any,
    ports: Mapping[str, PortBinding],
    worker_count: int,
) -> bool:
    if any(_port_scalar(row, ports[f"ready_{worker}"]) <= 0 for worker in range(worker_count)):
        return False
    if _port_scalar(row, ports["accepted"]) != 0:
        return False
    if any(_port_scalar(row, ports[f"accepted_{worker}"]) != 0 for worker in range(worker_count)):
        return False
    if not _robots_idle(row, ports["robots"]):
        return False
    return not ("finished_valid" in ports and _port_scalar(row, ports["finished_valid"]) != 0)


def _find_snapshot_row(
    rows: Sequence[Any],
    ports: Mapping[str, PortBinding],
    worker_count: int,
    *,
    before_row: int,
    stock: Mapping[str, int],
    finished: Mapping[str, int],
) -> int:
    for row_index in range(before_row - 1, -1, -1):
        row = rows[row_index]
        if not _settled_row(row, ports, worker_count):
            continue
        if _port_items(row, ports["stock"]) != dict(stock):
            continue
        if _port_recipes(row, ports["finished_total"]) != dict(finished):
            continue
        return row_index
    raise AssertionError(
        f"no settled observation before offer row {before_row} matched stock {dict(stock)}"
    )


_CONTROLLER_INPUT_TO_TRACE: dict[str, str] = {
    "target": "target",
    "enable": "enable",
    "stock": "controller_stock",
    "finished_total": "controller_finished_total",
    "ingredients": "controller_ingredients",
    "accepted": "controller_accepted",
    "available": "controller_available",
    "robots": "controller_robots",
}


def controller_replay_schedule(
    rows: Sequence[Any],
    blueprint: ClosedLoopBlueprint,
) -> list[dict[str, object]]:
    """Build per-tick controller input rows for a fresh standalone controller replay.

    The fixture drive-before-observe convention records schedule row ``k`` at trace row ``k + 1``;
    the shift therefore applies closed-loop row ``r``'s observed controller inputs to replay row
    ``r`` for every ``r >= 1``.
    """

    ports = {port.name: port for port in closed_loop_trace_ports(blueprint)}
    schedule: list[dict[str, object]] = []
    for row in rows[1:]:
        entry: dict[str, object] = {}
        for controller_name, trace_name in _CONTROLLER_INPUT_TO_TRACE.items():
            port = ports[trace_name]
            observed = _port_map(row, port)
            if port.signal is not None:
                entry[controller_name] = int(scalar_value(observed, port))
            else:
                entry[controller_name] = {key: int(count) for key, count in observed.items()}
        schedule.append(entry)
    return schedule


def build_controller_replay_fixture(
    *,
    blueprint: ClosedLoopBlueprint,
    controller_module: Any,
    engine_version: str,
    run_id: str,
    schedule: Sequence[Mapping[str, object]],
    record_rows: int,
    case: str = "controller_replay",
) -> tuple[Fixture, dict[str, PortBinding], list[str]]:
    from factorio_circuit.devices._blueprint import encode_blueprint

    from .assembly import BlueprintBuilder
    from .pool import _add_power_infrastructure

    builder = BlueprintBuilder()
    builder.add_module(controller_module, (0.0, 0.0))
    ports = tuple(builder.port("controller", name).ref() for name in controller_module.ports)
    by_name = {port.name: port for port in ports}
    input_names = [port.name for port in ports if port.direction == "input"]
    _add_power_infrastructure(builder)
    fixture = make_fixture(
        case=case,
        run_id=run_id,
        engine_version=engine_version,
        blueprint=encode_blueprint(builder.blueprint("Mall controller replay")),
        ports=ports,
        driven_ports=input_names,
        schedule=schedule,
        record_rows=record_rows,
        deadline_ticks=record_rows + 300,
        power=False,
    )
    validate_fixture(fixture)
    return fixture, by_name, input_names


def controller_output_snapshots(
    rows: Sequence[Any],
    ports: Mapping[str, PortBinding],
    output_names: Sequence[str],
) -> list[dict[str, object]]:
    snapshots: list[dict[str, object]] = []
    for row in rows:
        snapshots.append(
            {name: _port_map(row, ports[name]) for name in output_names if name in ports}
        )
    return snapshots


def compare_controller_outputs(
    reference_rows: Sequence[Any],
    reference_ports: Mapping[str, PortBinding],
    replay_rows: Sequence[Any],
    replay_ports: Mapping[str, PortBinding],
    *,
    output_names: Sequence[str] = _CONTROLLER_OUTPUT_PORTS,
) -> None:
    """Fail with the first differing tick/port/phase and neighbouring observations."""

    from tools.factorio_test.compare import compare_snapshots

    reference_snapshots = controller_output_snapshots(reference_rows, reference_ports, output_names)
    replay_snapshots = controller_output_snapshots(replay_rows, replay_ports, output_names)
    ticks = [int(row.tick) for row in reference_rows]
    mismatch = compare_snapshots(reference_snapshots, replay_snapshots, ticks=ticks)
    if mismatch is None:
        return
    expected_phase = (
        reference_snapshots[mismatch.index].get("phase")
        if mismatch.index < len(reference_snapshots)
        else None
    )
    actual_phase = (
        replay_snapshots[mismatch.index].get("phase")
        if mismatch.index < len(replay_snapshots)
        else None
    )
    raise AssertionError(
        f"{mismatch.describe()}; phase expected={expected_phase} actual={actual_phase}"
    )


def audit_closed_loop_policy(
    analysis: ClosedLoopAnalysis,
    rows: Sequence[Any],
    blueprint: ClosedLoopBlueprint,
    *,
    ports: Mapping[str, PortBinding] | None = None,
) -> tuple[PolicyWindow, ...]:
    """Compare every dispatched offer with the reference forward-rank window policy."""

    if ports is None:
        ports = {port.name: port for port in closed_loop_trace_ports(blueprint)}
    windows: list[PolicyWindow] = []
    current: PolicyWindow | None = None
    for record in analysis.offer_records:
        pair = (record.recipe, record.crafts)
        if current is not None and len(current.matched) < len(current.expected):
            expected = current.expected[len(current.matched)]
            if pair != expected:
                raise AssertionError(
                    f"offer {record.index} at tick {record.receipt_tick} does not match the "
                    f"next policy offer {expected} in window {current.snapshot_tick}: "
                    f"observed {pair}"
                )
            current.matched.append(record)
            continue
        start_row = record.transaction_row
        stock = _port_items(rows[start_row], ports["stock"])
        finished = _port_recipes(rows[start_row], ports["finished_total"])
        snapshot_row = _find_snapshot_row(
            rows,
            ports,
            blueprint.worker_count,
            before_row=start_row,
            stock=stock,
            finished=finished,
        )
        snapshot_target = _port_items(rows[snapshot_row], ports["target"])
        expected_offers = reference_dispatch_offers(
            blueprint.metadata,
            snapshot_target,
            stock,
            max_batch_crafts=blueprint.max_batch_crafts,
        )
        if not expected_offers or expected_offers[0] != pair:
            raise AssertionError(
                f"offer {record.index} at tick {record.receipt_tick} does not match the "
                f"first policy offer {expected_offers[:1]} from snapshot row {snapshot_row} "
                f"stock={stock} target={snapshot_target}: observed {pair}"
            )
        current = PolicyWindow(
            snapshot_row=snapshot_row,
            snapshot_tick=int(rows[snapshot_row].tick),
            snapshot_stock=stock,
            snapshot_target=snapshot_target,
            expected=expected_offers,
            matched=[record],
        )
        windows.append(current)
    if current is not None and len(current.matched) < len(current.expected):
        remaining = current.expected[len(current.matched) :]
        raise AssertionError(
            f"window from tick {current.snapshot_tick} did not dispatch all fundable offers: "
            f"remaining={remaining} stock={dict(current.snapshot_stock)} "
            f"target={dict(current.snapshot_target)}"
        )
    return tuple(windows)


__all__ = [
    "ClosedLoopAnalysis",
    "ClosedLoopOffer",
    "PolicyWindow",
    "analyze_closed_loop",
    "audit_closed_loop_policy",
    "build_controller_replay_fixture",
    "compare_controller_outputs",
    "controller_replay_schedule",
    "build_closed_loop_fixture",
    "closed_loop_actions",
    "closed_loop_audit_ports",
    "closed_loop_probes",
    "closed_loop_trace_ports",
    "derive_closed_loop_offers",
]
