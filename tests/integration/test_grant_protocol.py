"""Protocol tests independent of any recipient or payload type."""

from itertools import product

import pytest

from factorio_circuit import Circuit, CircuitBuildError, compile_circuit
from factorio_circuit.protocols import first_ready, hold_grant
from factorio_circuit.simulate.devices import PortRow, replay_trace, simulate_closed_loop
from factorio_circuit.simulate.semantic import simulate_stream


def _arbiter() -> Circuit:
    circuit = Circuit("dispatch")
    request = circuit.input("request")
    choice = first_ready([circuit.input("left"), circuit.input("right")])
    circuit.output("grant", hold_grant(circuit, request, choice))
    return circuit


def test_priority_and_signed_inputs() -> None:
    circuit = Circuit("priority")
    names = ("a", "b", "c")
    circuit.output("choice", first_ready([circuit.input(name) for name in names]))
    rows = [dict(zip(names, values, strict=True)) for values in product((0, -2, 1), repeat=3)]
    expected = [(next((i for i, name in enumerate(names, 1) if row[name]), 0),) for row in rows]
    assert simulate_stream(circuit.build(), rows) == expected


def test_all_three_reaction_histories() -> None:
    # A separate idle reaction after each history returns the register to zero.
    rows = []
    expected = []
    for history in product(range(8), repeat=3):
        owner = 0
        for mask in (*history, 0):
            request, left, right = mask & 1, mask & 2, mask & 4
            rows.append({"request": request, "left": left, "right": right})
            expected.append((owner,))
            if not request:
                owner = 0
            elif not owner:
                owner = 1 if left else 2 if right else 0
    rows.append({})
    expected.append((0,))
    assert simulate_stream(_arbiter().build(), rows) == expected


def test_independent_grants_and_custom_selection() -> None:
    circuit = Circuit("custom")
    candidate = circuit.input("candidate")
    for name in ("a", "b"):
        grant = hold_grant(circuit, circuit.input(name), candidate)
        circuit.output(f"grant_{name}", grant)
    rows = [
        {"a": 1, "candidate": 42},
        {"a": 1, "b": 1, "candidate": 7},
        {"b": 1, "candidate": 5},
        {},
        {},
    ]
    assert simulate_stream(circuit.build(), rows) == [(0, 0), (42, 0), (42, 7), (0, 7), (0, 0)]


def test_compiled_grant_waits_holds_and_rearms() -> None:
    circuit = compile_circuit(_arbiter()).physical_circuit
    first_seen = None
    released = None

    def sender(tick: int, previous: PortRow | None) -> PortRow:
        nonlocal first_seen, released
        grant = previous["grant"] if previous else 0
        if tick < 30:
            assert grant == 0
            return {"request": 1}
        if first_seen is None:
            if grant == 0:
                return {"request": 1, "right": 1}
            assert grant == 2
            first_seen = tick
        if tick < first_seen + 40:
            # The winner went busy and the higher-priority recipient is ready.
            assert grant == 2
            return {"request": 1, "left": 1}
        if released is None:
            if grant != 0:
                assert grant == 2
                return {"left": 1}
            released = tick
        return {"request": 1, "left": 1, "right": 1}

    trace = simulate_closed_loop(circuit, sender, ticks=200)
    assert first_seen is not None and released is not None
    assert trace[-1].outputs["grant"] == 1
    grants = [row.outputs["grant"] for row in trace]
    changes = [value for i, value in enumerate(grants) if i == 0 or value != grants[i - 1]]
    assert changes == [0, 2, 0, 1]
    replay_trace(circuit, trace)


def test_bad_arbiter_inputs() -> None:
    with pytest.raises(ValueError, match="at least one"):
        first_ready([])
    left = Circuit("left")
    right = Circuit("right")
    with pytest.raises(CircuitBuildError, match="supplied circuit"):
        hold_grant(left, left.input("request"), right.input("candidate"))
