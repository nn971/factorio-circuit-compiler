"""Integration coverage for vector totals, vector-vector multiply, and runtime vector filters."""

import operator
from typing import Any

import pytest

from factorio_circuit import SignalId, compile_circuit
from factorio_circuit.frontend import Circuit
from factorio_circuit.ir.abstract_physical import (
    ArithmeticCombinator as AbstractArithmeticCombinator,
)
from factorio_circuit.ir.abstract_physical import (
    DeciderCombinator as AbstractDeciderCombinator,
)
from factorio_circuit.ir.physical import (
    ArithmeticCombinator,
    DeciderCombinator,
    WireColor,
)
from factorio_circuit.simulate.physical import PhysicalSimulator

IRON = SignalId("item", "iron-plate")
COPPER = SignalId("item", "copper-plate")
COAL = SignalId("item", "coal")
STONE = SignalId("item", "stone")
EACH = SignalId("virtual", "signal-each")


def _port_index(result: Any, name: str) -> int:
    return next(
        index for index, port in enumerate(result.physical_circuit.outputs) if port.name == name
    )


def _value_at(
    observations: list[tuple[object, ...]],
    result: Any,
    logical_tick: int,
    name: str,
) -> object:
    index = _port_index(result, name)
    phase = result.physical_circuit.outputs[index].phase
    return observations[logical_tick + phase][index]


def _simulate_physical(result: Any, stream: list[dict[str, object]]) -> list[tuple[object, ...]]:
    simulator = PhysicalSimulator(result.physical_circuit)
    flush = max(result.physical_circuit.output_phases, default=0)
    rows = [*stream, *({} for _ in range(flush))]
    return [simulator.step(row) for row in rows]


def test_vector_total_lowers_to_one_each_plus_zero_fixed_output() -> None:
    circuit = Circuit("vector_total_lowering")
    values = circuit.signals("values")
    circuit.output("total", values.total())

    result = compile_circuit(circuit)

    abstract_arith = [
        entity
        for entity in result.abstract_physical.entities
        if isinstance(entity, AbstractArithmeticCombinator)
    ]
    assert len(abstract_arith) == 1
    abstract_total = abstract_arith[0]
    assert abstract_total.operation == "+"
    assert abstract_total.left.each
    assert abstract_total.left.nets
    assert abstract_total.right.constant == 0
    assert not abstract_total.right.each
    assert abstract_total.output_each is False
    assert abstract_total.output_signal is not None
    assert result.abstract_physical.combinator_count == 1

    physical_arith = [
        entity
        for entity in result.physical_circuit.entities
        if isinstance(entity, ArithmeticCombinator)
    ]
    assert len(physical_arith) == 1
    total = physical_arith[0]
    assert total.operation == "+"
    assert total.left.each
    assert total.left.networks is not None
    assert total.right.constant == 0
    assert total.right.signal is None
    assert not total.right.each
    assert total.output_each is False
    assert total.output_signal is not None
    assert total.output_signal != EACH
    assert result.physical_circuit.outputs[0].phase == 1


@pytest.mark.parametrize("optimize", [False, True])
def test_vector_total_simulates_empty_single_multi_negative_and_cancelling(
    optimize: bool,
) -> None:
    circuit = Circuit("vector_total_stream")
    values = circuit.signals("values")
    circuit.output("total", values.total())

    result = compile_circuit(circuit, optimize=optimize)
    stream: list[dict[str, object]] = [
        {"values": {}},
        {"values": {IRON: 5}},
        {"values": {IRON: 5, COPPER: 3}},
        {"values": {IRON: -5, COPPER: 3}},
        {"values": {IRON: 5, COPPER: -5}},
        {"values": {IRON: 7, COPPER: -3, COAL: 4}},
    ]
    observations = _simulate_physical(result, stream)

    assert [_value_at(observations, result, tick, "total") for tick in range(len(stream))] == [
        0,
        5,
        8,
        -2,
        0,
        8,
    ]


@pytest.mark.parametrize("optimize", [False, True])
def test_vector_multiply_is_lane_wise_and_the_total_shares_the_product(
    optimize: bool,
) -> None:
    circuit = Circuit("vector_multiply_total")
    left = circuit.signals("left")
    right = circuit.signals("right")
    product = left * right
    circuit.output("product", product)
    circuit.output("total", product.total())

    result = compile_circuit(circuit, optimize=optimize)
    stream: list[dict[str, object]] = [
        {"left": {}, "right": {}},
        {"left": {IRON: 2}, "right": {IRON: 4}},
        {
            "left": {IRON: 2, COPPER: 3},
            "right": {IRON: 4, COPPER: -1, COAL: 7},
        },
        {
            "left": {IRON: -4, COPPER: 3},
            "right": {IRON: 2, COPPER: 2},
        },
        {
            "left": {IRON: 5, COPPER: -5},
            "right": {IRON: 1, COPPER: 1},
        },
    ]
    observations = _simulate_physical(result, stream)

    products = [_value_at(observations, result, tick, "product") for tick in range(len(stream))]
    totals = [_value_at(observations, result, tick, "total") for tick in range(len(stream))]
    assert products == [
        {},
        {IRON: 8},
        {IRON: 8, COPPER: -3},
        {IRON: -8, COPPER: 6},
        {IRON: 5, COPPER: -5},
    ]
    assert totals == [0, 8, 5, -2, 0]

    arithmetic = [
        entity
        for entity in result.physical_circuit.entities
        if isinstance(entity, ArithmeticCombinator)
    ]
    multiplies = [entity for entity in arithmetic if entity.operation == "*" and entity.output_each]
    assert len(multiplies) == 1
    assert multiplies[0].left.each
    assert multiplies[0].right.each
    totals_entities = [
        entity
        for entity in arithmetic
        if entity.operation == "+"
        and entity.left.each
        and entity.right.constant == 0
        and not entity.output_each
    ]
    assert len(totals_entities) == 1
    assert result.physical_circuit.outputs[0].phase == 1
    assert result.physical_circuit.outputs[1].phase == 2


@pytest.mark.parametrize(
    ("divide", "operation"),
    [
        (operator.truediv, "/"),
        (operator.floordiv, "//"),
    ],
)
def test_vector_division_is_lane_wise_and_lowers_to_one_each_each_arithmetic(
    divide: Any,
    operation: str,
) -> None:
    circuit = Circuit(f"vector_division_{operation}")
    numerator = circuit.signals("numerator")
    denominator = circuit.signals("denominator")
    circuit.output("quotient", divide(numerator, denominator))

    result = compile_circuit(circuit)
    stream: list[dict[str, object]] = [
        {"numerator": {}, "denominator": {}},
        {"numerator": {IRON: 7}, "denominator": {IRON: 2}},
        {
            "numerator": {IRON: 7, COPPER: 5},
            "denominator": {IRON: 2, COPPER: 0},
        },
        {
            "numerator": {IRON: -7, COPPER: 5, COAL: 10},
            "denominator": {IRON: 2, COPPER: 2, COAL: 4},
        },
        {"numerator": {IRON: 7}, "denominator": {COPPER: 2}},
    ]
    observations = _simulate_physical(result, stream)

    assert [_value_at(observations, result, tick, "quotient") for tick in range(len(stream))] == [
        {},
        {IRON: 3},
        {IRON: 3},
        {IRON: -3, COPPER: 2, COAL: 2},
        {},
    ]
    arithmetic = [
        entity
        for entity in result.physical_circuit.entities
        if isinstance(entity, ArithmeticCombinator)
    ]
    assert len(arithmetic) == 1
    quotient = arithmetic[0]
    assert quotient.operation == operation
    assert quotient.left.each
    assert quotient.right.each
    assert quotient.output_each is True
    assert quotient.output_signal is None
    assert result.physical_circuit.outputs[0].phase == 1


@pytest.mark.parametrize("optimize", [False, True])
def test_runtime_vector_filter_lowers_to_one_each_signal_decider(optimize: bool) -> None:
    circuit = Circuit("runtime_vector_filter_lowering")
    values = circuit.signals("values")
    threshold = circuit.input("threshold")
    circuit.output("equal", values.filter_eq(threshold))
    circuit.output("greater", values.filter_gt(threshold))

    result = compile_circuit(circuit, optimize=optimize)

    abstract_deciders = [
        entity
        for entity in result.abstract_physical.entities
        if isinstance(entity, AbstractDeciderCombinator)
    ]
    assert len(abstract_deciders) == 2
    for decider in abstract_deciders:
        assert decider.left.each
        assert decider.left.nets
        assert decider.right.signal is not None
        assert decider.right.nets
        assert decider.left.nets != decider.right.nets
        assert decider.output_copy_count_from_input is True
        assert decider.copy_count_nets == decider.left.nets
    conflict_pairs = {
        frozenset((conflict.left, conflict.right))
        for conflict in result.abstract_physical.net_conflicts
    }
    for decider in abstract_deciders:
        assert frozenset((decider.left.nets[0], decider.right.nets[0])) in conflict_pairs

    physical_deciders = [
        entity
        for entity in result.physical_circuit.entities
        if isinstance(entity, DeciderCombinator)
    ]
    assert len(physical_deciders) == 2
    for decider in physical_deciders:
        assert decider.left.each
        assert decider.right.signal is not None
        assert decider.left.networks is not None
        assert decider.right.networks is not None
        assert decider.left.networks != decider.right.networks
        assert {decider.left.networks, decider.right.networks} == {
            (WireColor.RED,),
            (WireColor.GREEN,),
        }
        assert decider.output_signal == EACH
        assert decider.output_copy_count_from_input is True
    assert not any(
        isinstance(entity, ArithmeticCombinator) for entity in result.physical_circuit.entities
    )


@pytest.mark.parametrize("optimize", [False, True])
def test_runtime_vector_filter_selects_lanes_by_runtime_scalar(optimize: bool) -> None:
    circuit = Circuit("runtime_vector_filter_stream")
    values = circuit.signals("values")
    threshold = circuit.input("threshold")
    circuit.output("equal", values.filter_eq(threshold))
    circuit.output("greater", values.filter_gt(threshold))

    result = compile_circuit(circuit, optimize=optimize)
    stream: list[dict[str, object]] = [
        {
            "values": {IRON: 3, COPPER: 5, COAL: 3},
            "threshold": 3,
        },
        {
            "values": {IRON: 3, COPPER: 5, COAL: 3},
            "threshold": 5,
        },
        {
            "values": {IRON: 3, COPPER: 5, COAL: 3},
            "threshold": 99,
        },
        {
            "values": {IRON: 3, COPPER: 5, COAL: 3},
            "threshold": -2,
        },
        {
            "values": {IRON: 3, COPPER: -2, COAL: 3, STONE: -2},
            "threshold": -2,
        },
    ]
    observations = _simulate_physical(result, stream)

    assert [_value_at(observations, result, tick, "equal") for tick in range(len(stream))] == [
        {IRON: 3, COAL: 3},
        {COPPER: 5},
        {},
        {},
        {COPPER: -2, STONE: -2},
    ]
    assert [_value_at(observations, result, tick, "greater") for tick in range(len(stream))] == [
        {COPPER: 5},
        {},
        {},
        {IRON: 3, COPPER: 5, COAL: 3},
        {IRON: 3, COAL: 3},
    ]
    assert result.physical_circuit.outputs[0].phase == 1
    assert result.physical_circuit.outputs[1].phase == 1
