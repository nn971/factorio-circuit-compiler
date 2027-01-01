"""Independent completion, receipt and offer-boundary audit tests."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from benchmarks.autonomous_mall.production import (
    analyze_production,
    build_production_fixture,
    validate_production_rounds,
)
from tools.factorio_test.fixture import PortBinding, SignalRef
from tools.factorio_test.records import TraceRow

GEAR = "iron-gear-wheel"
CABLE = "copper-cable"
GEAR_KEY = f"recipe:{GEAR}:normal"
CABLE_KEY = f"recipe:{CABLE}:normal"


def _port(name: str, direction: str, signal: str | None) -> PortBinding:
    return PortBinding(
        name,
        direction,
        1,
        1,
        "red",
        None if signal is None else SignalRef("virtual", signal),
    )


def _ports() -> tuple[PortBinding, ...]:
    ports = [
        _port("request", "input", "signal-A"),
        _port("offer", "input", None),
        _port("valid", "input", "signal-A"),
        _port("accepted", "output", "signal-B"),
        _port("available", "output", "signal-A"),
        _port("finished", "output", None),
        _port("finished_valid", "output", "signal-A"),
        _port("finished_total", "output", None),
        _port("stock", "output", None),
        _port("robots", "output", None),
        _port("owner", "output", "signal-G"),
    ]
    for worker in range(2):
        ports.extend(
            [
                _port(f"ready_{worker}", "output", "signal-A"),
                _port(f"accepted_{worker}", "output", "signal-G"),
                _port(f"recipe_{worker}", "output", None),
                _port(f"remaining_work_{worker}", "output", None),
                _port(f"completed_{worker}", "output", None),
                _port(f"enable_{worker}", "output", "signal-A"),
                _port(f"working_{worker}", "output", "signal-A"),
            ]
        )
    return tuple(ports)


def _fake_pool():
    return SimpleNamespace(machine_entities=(0, 1), all_ports=_ports())


def _observation(values: dict[str, int]):
    return {
        "connected": True,
        "signals": [{"key": key, "count": value} for key, value in values.items() if value],
    }


def _scalar(value: int, signal: str = "signal-A") -> dict[str, int]:
    return {f"virtual:{signal}:normal": value} if value else {}


def _vector(**values: int) -> dict[str, int]:
    mapping = {
        "gear": GEAR_KEY,
        "cable": CABLE_KEY,
        "iron": "item:iron-plate:normal",
        "copper": "item:copper-plate:normal",
        "gear_item": "item:iron-gear-wheel:normal",
        "cable_item": "item:copper-cable:normal",
    }
    return {mapping[key]: value for key, value in values.items() if value}


def _row(
    index: int,
    *,
    accepted: list[int],
    ready: list[int],
    owner: int,
    finished: dict[str, int],
    finished_valid: int,
    completed: list[dict[str, int]],
    total: dict[str, int],
    stock: dict[str, int] | None,
    products: list[int],
    recipes: list[str],
    recipe_ports: list[dict[str, int]],
    remaining: list[dict[str, int]],
    request: int,
    offer: dict[str, int],
    valid: int,
    enable: list[int] | None = None,
    working: list[int] | None = None,
    round_complete: bool = False,
) -> TraceRow:
    outputs = {
        "request": _observation(_scalar(request)),
        "offer": _observation(offer),
        "valid": _observation(_scalar(valid)),
        "accepted": _observation(_scalar(max(accepted), "signal-B")),
        "available": _observation(_scalar(2 if all(ready) else 0)),
        "finished": _observation(finished),
        "finished_valid": _observation(_scalar(finished_valid)),
        "finished_total": _observation(total),
        "stock": _observation(stock or {}),
        "robots": _observation({"virtual:signal-A:normal": 10, "virtual:signal-B:normal": 10}),
        "owner": _observation(_scalar(owner, "signal-G")),
    }
    probes: dict[str, object] = {}
    for worker in range(2):
        outputs[f"ready_{worker}"] = _observation(_scalar(ready[worker]))
        outputs[f"accepted_{worker}"] = _observation(_scalar(accepted[worker], "signal-G"))
        outputs[f"recipe_{worker}"] = _observation(recipe_ports[worker])
        outputs[f"remaining_work_{worker}"] = _observation(remaining[worker])
        outputs[f"completed_{worker}"] = _observation(completed[worker])
        outputs[f"enable_{worker}"] = _observation(_scalar((enable or [0, 0])[worker]))
        outputs[f"working_{worker}"] = _observation(_scalar((working or [0, 0])[worker]))
        probes[f"machine_{worker}"] = {
            "fields": {
                "recipe": recipes[worker],
                "products_finished": products[worker],
                "crafting_progress": 0,
            },
            "inventories": {"crafter_input": [], "crafter_output": []},
        }
        probes[f"requester_{worker}"] = {
            "fields": {"logistic_sections_meta": {"trash_not_requested": True}},
            "inventories": {"chest": []},
        }
        probes[f"input_inserter_{worker}"] = {"fields": {"held_stack": {}}}
        probes[f"output_inserter_{worker}"] = {"fields": {"held_stack": {}}}
    return TraceRow(
        index,
        1000 + index,
        {
            "inputs": {
                "request": _observation(_scalar(request)),
                "offer": _observation(offer),
                "valid": _observation(_scalar(valid)),
            },
            "outputs": outputs,
            "probes": probes,
            "sequence": {
                "round": 1,
                "offer": 1 if index < 5 else 2,
                "phase": "round_wait" if round_complete else "offer_accept",
                "round_complete": round_complete,
            },
        },
    )


def _known_good_trace() -> SimpleNamespace:
    rows: list[TraceRow] = []
    for index in range(45):
        if index < 2:
            accepted, owner, request, offer, valid = [0, 0], 0, 0, {}, 0
        elif index < 4:
            accepted, owner, request, offer, valid = [1, 0], 1, 1 if index == 2 else 0, {}, 0
            if index == 2:
                offer, valid = {"recipe:iron-gear-wheel:normal": 1}, 1
        elif index < 5:
            accepted, owner, request, offer, valid = (
                [0, 0],
                0,
                0,
                {"recipe:copper-cable:normal": 1},
                0,
            )
        elif index < 8:
            accepted, owner, request, offer, valid = [0, 1], 2, 1 if index == 5 else 0, {}, 0
            if index == 5:
                offer, valid = {"recipe:copper-cable:normal": 1}, 1
        else:
            accepted, owner, request, offer, valid = [0, 0], 0, 0, {}, 0
        ready = [
            1 if index < 3 or index >= 40 else 0,
            1 if index < 6 or index >= 42 else 0,
        ]
        finished = _vector(gear=1) if index == 28 else _vector(cable=1) if index == 29 else {}
        finished_valid = 1 if index in (28, 29) else 0
        completed = [
            _vector(gear=1) if index >= 28 else {},
            _vector(cable=1) if index >= 29 else {},
        ]
        if index >= 31:
            total = _vector(gear=1, cable=1)
        elif index >= 30:
            total = _vector(gear=1)
        else:
            total = {}
        stock = _vector(gear_item=1, cable_item=2) if index == 44 else None
        products = [int(index >= 20), int(index >= 21)]
        recipes = [GEAR, CABLE]
        recipe_ports = [
            _vector(gear=1) if index >= 4 else {},
            _vector(cable=1) if index >= 7 else {},
        ]
        enable = [
            1 if 4 <= index < 40 else 0,
            1 if 7 <= index < 42 else 0,
        ]
        remaining = [
            _vector(gear=1) if 4 <= index < 28 else {},
            _vector(cable=1) if 7 <= index < 29 else {},
        ]
        rows.append(
            _row(
                index,
                accepted=accepted,
                ready=ready,
                owner=owner,
                finished=finished,
                finished_valid=finished_valid,
                completed=completed,
                total=total,
                stock=stock,
                products=products,
                recipes=recipes,
                recipe_ports=recipe_ports,
                remaining=remaining,
                request=request,
                offer=offer,
                valid=valid,
                enable=enable,
                round_complete=index == 44,
            )
        )
    return SimpleNamespace(trace=SimpleNamespace(rows=tuple(rows)))


def _analysis(trace, rounds=(({GEAR_KEY: 1}, {CABLE_KEY: 1}),)):
    return analyze_production(
        trace,
        rounds,
        initial_stock={"iron-plate": 2, "copper-plate": 1},
        pool=_fake_pool(),
    )


def _two_capture_trace() -> SimpleNamespace:
    """Native-backed trace with two sequential captures on worker 0."""

    rows: list[TraceRow] = []
    for index in range(100):
        receipt = index in (2, 50)
        accepted = [int(2 <= index < 10 or 50 <= index < 58), 0]
        owner = 1 if (2 <= index < 10 or 50 <= index < 58) else 0
        ready = [int(index < 3 or 40 <= index <= 50 or index >= 90), 1]
        finished = _vector(gear=1) if index in (28, 78) else {}
        finished_valid = 1 if index in (28, 78) else 0
        completed = [
            _vector(gear=2) if index >= 78 else _vector(gear=1) if index >= 28 else {},
            {},
        ]
        total = _vector(gear=2) if index >= 80 else _vector(gear=1) if index >= 30 else {}
        stock = (
            _vector(gear_item=2) if index == 99 else _vector(gear_item=1) if index == 45 else None
        )
        products = [int(index >= 20) + int(index >= 70), 0]
        recipe_ports = [_vector(gear=1) if index >= 4 else {}, {}]
        remaining = [
            _vector(gear=1) if (4 <= index < 20 or 52 <= index < 70) else {},
            {},
        ]
        enable = [int(4 <= index < 40 or 52 <= index < 90), 0]
        row = _row(
            index,
            accepted=accepted,
            ready=ready,
            owner=owner,
            finished=finished,
            finished_valid=finished_valid,
            completed=completed,
            total=total,
            stock=stock,
            products=products,
            recipes=[GEAR, CABLE],
            recipe_ports=recipe_ports,
            remaining=remaining,
            request=1 if receipt else 0,
            offer={GEAR_KEY: 1} if receipt else {},
            valid=1 if receipt else 0,
            enable=enable,
            round_complete=index in (45, 99),
        )
        row.raw["sequence"]["round"] = 1 if index < 50 else 2
        row.raw["sequence"]["offer"] = 1
        rows.append(row)
    return SimpleNamespace(trace=SimpleNamespace(rows=tuple(rows)))


def _two_capture_analysis(trace):
    return analyze_production(
        trace,
        (({GEAR_KEY: 1},), ({GEAR_KEY: 1},)),
        initial_stock={"iron-plate": 4},
        pool=_fake_pool(),
    )


def test_valid_synthetic_trace_passes_independent_completion_audit() -> None:
    analysis = _analysis(_known_good_trace())
    assert dict(analysis.actual_crafts) == {GEAR: 1, CABLE: 1}
    assert dict(analysis.accepted_crafts) == {GEAR: 1, CABLE: 1}
    assert [record.worker for record in analysis.assignments] == [0, 1]
    assert [record.recipe for record in analysis.assignments] == [GEAR, CABLE]
    assert [record.native_crafts for record in analysis.assignments] == [1, 1]
    assert all(not extra for extra in analysis.per_assignment_extra)
    assert dict(analysis.reconciliation) == {}


def test_valid_sequential_captures_release_and_rearm_between_jobs() -> None:
    analysis = _two_capture_analysis(_two_capture_trace())
    assert [record.worker for record in analysis.assignments] == [0, 0]
    assert [record.recipe for record in analysis.assignments] == [GEAR, GEAR]
    assert [record.accepted_tick for record in analysis.assignments] == [1002, 1050]
    assert [record.ready_tick for record in analysis.assignments] == [1040, 1090]
    assert [record.native_crafts for record in analysis.assignments] == [1, 1]
    assert dict(analysis.actual_crafts) == {GEAR: 2}
    assert all(not extra for extra in analysis.per_assignment_extra)
    assert dict(analysis.reconciliation) == {}


def _set_output(row: TraceRow, name: str, values: dict[str, int]) -> None:
    row.raw["outputs"][name] = _observation(values)


def test_audit_rejects_dropped_public_completion_event() -> None:
    trace = _known_good_trace()
    row = trace.trace.rows[28]
    _set_output(row, "finished_valid", {})
    _set_output(row, "finished", {})
    with pytest.raises(AssertionError, match="public completion Event mismatch at tick 1028"):
        _analysis(trace)


def test_audit_rejects_swapped_per_worker_completion_tags() -> None:
    trace = _known_good_trace()
    for row in trace.trace.rows[28:]:
        _set_output(row, "completed_0", _vector(cable=1))
    for row in trace.trace.rows[29:]:
        _set_output(row, "completed_1", _vector(gear=1))
    with pytest.raises(
        AssertionError,
        match="per-worker completion total mismatch at tick 1028 for worker 0",
    ):
        _analysis(trace)


def test_audit_rejects_altered_native_completion_count() -> None:
    trace = _known_good_trace()
    for row in trace.trace.rows[20:]:
        machine = row.raw["probes"]["machine_0"]
        machine["fields"]["products_finished"] = 2
    with pytest.raises(
        AssertionError,
        match=r"public completion Event mismatch at tick 1028: expected "
        r"\{'iron-gear-wheel': 2\}",
    ):
        _analysis(trace)


def test_audit_rejects_duplicate_receipt_edge() -> None:
    trace = _known_good_trace()
    row = trace.trace.rows[30]
    _set_output(row, "accepted_0", {"virtual:signal-G:normal": 1})
    _set_output(row, "ready_0", {"virtual:signal-A:normal": 1})
    _set_output(row, "owner", {"virtual:signal-G:normal": 1})
    with pytest.raises(AssertionError, match="unique receipt edges"):
        _analysis(trace)


def test_audit_rejects_suppressed_readiness_after_capture() -> None:
    trace = _known_good_trace()
    for row in trace.trace.rows:
        if row.index >= 3:
            _set_output(row, "ready_0", {})
    with pytest.raises(
        AssertionError,
        match=(
            "worker 0 missing readiness witness: final assignment from receipt tick 1002 "
            "is unresolved at the settlement boundary at tick 1044"
        ),
    ):
        _analysis(trace)


def test_audit_rejects_local_receipt_held_through_settlement() -> None:
    trace = _known_good_trace()
    for row in trace.trace.rows:
        if row.index >= 2:
            _set_output(row, "accepted_0", _scalar(1, "signal-G"))
    with pytest.raises(
        AssertionError,
        match=(
            "worker 0 missing release witness: local receipt from tick 1002 is still held "
            "at the settlement boundary at tick 1044"
        ),
    ):
        _analysis(trace)


def test_audit_rejects_stuck_local_receipt_combined_with_missing_readiness() -> None:
    trace = _known_good_trace()
    for row in trace.trace.rows:
        if row.index >= 2:
            _set_output(row, "accepted_0", _scalar(1, "signal-G"))
        if row.index >= 3:
            _set_output(row, "ready_0", {})
    with pytest.raises(
        AssertionError,
        match=(
            "worker 0 missing release witness: local receipt from tick 1002 is still held "
            "at the settlement boundary at tick 1044"
        ),
    ):
        _analysis(trace)


def test_audit_rejects_second_capture_before_release_rearm_interval() -> None:
    trace = _two_capture_trace()
    for row in trace.trace.rows:
        if 40 <= row.index < 50:
            _set_output(row, "ready_0", {})
    with pytest.raises(
        AssertionError,
        match=(
            "worker 0 missing readiness witness: no ready return after releasing the receipt "
            "from tick 1002 before the next receipt at tick 1050"
        ),
    ):
        _two_capture_analysis(trace)


def test_audit_rejects_stuck_aggregate_receipt() -> None:
    trace = _known_good_trace()
    for row in trace.trace.rows:
        if row.index >= 30:
            _set_output(row, "accepted", _scalar(1, "signal-B"))
    with pytest.raises(
        AssertionError,
        match=r"aggregate accepted receipt is stuck at 1 at tick 1030",
    ):
        _analysis(trace)


def test_audit_rejects_missing_evidence_of_going_busy() -> None:
    trace = _known_good_trace()
    for row in trace.trace.rows:
        _set_output(row, "enable_0", {})
        _set_output(row, "working_0", {})
    with pytest.raises(
        AssertionError,
        match=(
            "worker 0 has no evidence of going busy for round 1 offer 1 between capture at "
            "tick 1004 and readiness at tick 1040"
        ),
    ):
        _analysis(trace)


def test_audit_rejects_ready_return_before_receipt_release() -> None:
    trace = _known_good_trace()
    for row in trace.trace.rows:
        if 4 <= row.index < 10:
            _set_output(row, "accepted_0", _scalar(1, "signal-G"))
        if row.index == 8:
            _set_output(row, "ready_0", _scalar(1))
    with pytest.raises(
        AssertionError,
        match=(
            "worker 0 returned ready prematurely at tick 1008 before releasing the receipt "
            "from tick 1002"
        ),
    ):
        _analysis(trace)


def test_audit_rejects_readiness_before_sufficient_native_completions() -> None:
    trace = _known_good_trace()
    for row in trace.trace.rows:
        if 10 <= row.index < 40:
            _set_output(row, "ready_0", _scalar(1))
    with pytest.raises(
        AssertionError,
        match=(
            "worker 0 returned ready prematurely at tick 1010 before sufficient independent "
            "native completions"
        ),
    ):
        _analysis(trace)


def _same_recipe_trace() -> SimpleNamespace:
    trace = _known_good_trace()
    rows = trace.trace.rows
    for index, row in enumerate(rows):
        machine = row.raw["probes"]["machine_1"]
        machine["fields"]["recipe"] = GEAR
        machine["fields"]["products_finished"] = int(index >= 20)
        _set_output(row, "recipe_1", _vector(gear=1) if index >= 7 else {})
        _set_output(
            row,
            "remaining_work_1",
            _vector(gear=1) if 7 <= index < 28 else {},
        )
        _set_output(row, "completed_1", _vector(gear=1) if index >= 28 else {})
        _set_output(row, "finished", _vector(gear=2) if index == 28 else {})
        _set_output(row, "finished_valid", _scalar(1) if index == 28 else {})
        if index >= 30:
            _set_output(row, "finished_total", _vector(gear=2))
        else:
            _set_output(row, "finished_total", {})
        if index == 44:
            _set_output(row, "stock", _vector(gear_item=2))
    return trace


def test_audit_preserves_simultaneous_same_recipe_multiplicity() -> None:
    trace = _same_recipe_trace()
    analysis = analyze_production(
        trace,
        (({GEAR_KEY: 1}, {GEAR_KEY: 1}),),
        initial_stock={"iron-plate": 4},
        pool=_fake_pool(),
    )
    assert dict(analysis.actual_crafts) == {GEAR: 2}
    assert [record.worker for record in analysis.assignments] == [0, 1]
    assert [record.native_crafts for record in analysis.assignments] == [1, 1]
    assert all(not extra for extra in analysis.per_assignment_extra)
    assert dict(analysis.reconciliation) == {}

    trace = _same_recipe_trace()
    _set_output(trace.trace.rows[28], "finished", _vector(gear=1))
    with pytest.raises(
        AssertionError,
        match=r"public completion Event mismatch at tick 1028: expected "
        r"\{'iron-gear-wheel': 2\}",
    ):
        analyze_production(
            trace,
            (({GEAR_KEY: 1}, {GEAR_KEY: 1}),),
            initial_stock={"iron-plate": 4},
            pool=_fake_pool(),
        )


@pytest.mark.parametrize(
    ("rounds", "message"),
    [
        ((({GEAR_KEY: 1, CABLE_KEY: 1},),), "exactly one recipe lane"),
        ((({"item:iron-plate:normal": 1},),), "unsupported offer key"),
        ((({"recipe:iron-gear-wheel:uncommon": 1},),), "unsupported offer key"),
        ((({GEAR_KEY: 0},),), "positive integer"),
        ((({GEAR_KEY: -1},),), "positive integer"),
        ((({GEAR_KEY: True},),), "positive integer"),
        ((({"recipe:unknown:normal": 1},),), "unknown recipe"),
        ((({GEAR_KEY: 2**31},),), "signed 32-bit circuit range"),
        ((({GEAR_KEY: 2**30},),), "ingredient product"),
        ((({CABLE_KEY: 2**30},),), "product count"),
        (
            (
                ({GEAR_KEY: 1_000_000_000},),
                ({GEAR_KEY: 1_000_000_000},),
                ({GEAR_KEY: 1_000_000_000},),
            ),
            "cumulative crafts",
        ),
    ],
)
def test_production_boundary_rejects_invalid_offers(rounds, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        validate_production_rounds(rounds)


def test_valid_offers_pass_and_fixture_validation_happens_before_pool_use() -> None:
    validate_production_rounds((({GEAR_KEY: 1}, {CABLE_KEY: 2}),))
    with pytest.raises(ValueError, match="exactly one recipe lane"):
        build_production_fixture(
            None,  # type: ignore[arg-type]
            engine_version="2.1.28",
            run_id="invalid-offer",
            case="invalid-offer",
            rounds=(({GEAR_KEY: 1, CABLE_KEY: 1},),),
            initial_stock={},
        )
