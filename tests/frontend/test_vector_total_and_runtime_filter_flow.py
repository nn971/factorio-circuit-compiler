"""Frontend/flow coverage for vector totals and runtime vector filters."""

import operator
from typing import Any

import pytest

from factorio_circuit import Circuit, SignalId
from factorio_circuit.frontend import Expr, SignalsExpr
from factorio_circuit.ir.semantic import (
    InputSample,
    PayloadShape,
    VectorBinaryOp,
    VectorFilter,
    VectorInputSample,
    VectorScalarFilter,
    VectorScalarOp,
    VectorTotal,
    is_vector_expression,
    is_vector_value,
)
from factorio_circuit.lowering.frontend_to_ir import normalize_module

IRON = SignalId("item", "iron-plate")


def test_total_returns_scalar_flow_and_multiply_returns_vector_flow() -> None:
    circuit = Circuit("vector_total_multiply_flow")
    left = circuit.signals("left")
    right = circuit.signals("right")
    threshold = circuit.input("threshold")

    product = left * right
    total = product.total()
    filtered = product.filter_gt(threshold)
    circuit.output("product", product)
    circuit.output("total", total)
    circuit.output("filtered", filtered)

    assert isinstance(product, SignalsExpr)
    assert isinstance(product.ir, VectorBinaryOp)
    assert isinstance(total, Expr)
    assert isinstance(total.ir, VectorTotal)
    assert isinstance(filtered.ir, VectorScalarFilter)
    assert is_vector_expression(product.ir)
    assert not is_vector_expression(total.ir)
    assert is_vector_value(product.ir)
    assert not is_vector_value(total.ir)

    normalized = normalize_module(circuit.build())
    product_flow = normalized.output.values[0].flow
    total_flow = normalized.output.values[1].flow
    filtered_flow = normalized.output.values[2].flow
    assert product_flow.payload_shape is PayloadShape.VECTOR
    assert total_flow.payload_shape is PayloadShape.SCALAR
    assert filtered_flow.payload_shape is PayloadShape.VECTOR
    assert isinstance(normalized.output.values[1], VectorTotal)
    assert isinstance(normalized.output.values[2], VectorScalarFilter)


@pytest.mark.parametrize(
    ("method", "operation"),
    [
        ("filter_eq", "=="),
        ("filter_ne", "!="),
        ("filter_lt", "<"),
        ("filter_le", "<="),
        ("filter_gt", ">"),
        ("filter_ge", ">="),
    ],
)
def test_filter_methods_accept_a_runtime_scalar(method: str, operation: str) -> None:
    circuit = Circuit(f"runtime_filter_{operation}")
    values = circuit.signals("values")
    threshold = circuit.input("threshold")

    selected = getattr(values, method)(threshold)

    assert isinstance(selected.ir, VectorScalarFilter)
    assert selected.ir.op == operation
    assert selected.ir.vector is values.ir
    assert selected.ir.scalar is threshold.ir


@pytest.mark.parametrize(
    ("divide", "operation"),
    [
        (operator.truediv, "/"),
        (operator.floordiv, "//"),
    ],
)
def test_vector_division_builds_vector_binary_and_scalar_nodes(
    divide: Any,
    operation: str,
) -> None:
    circuit = Circuit(f"vector_division_flow_{operation}")
    numerator = circuit.signals("numerator")
    denominator = circuit.signals("denominator")
    scale = circuit.input("scale")

    vector_quotient = divide(numerator, denominator)
    scalar_quotient = divide(numerator, scale)

    assert isinstance(vector_quotient.ir, VectorBinaryOp)
    assert vector_quotient.ir.op == operation
    assert vector_quotient.ir.left is numerator.ir
    assert vector_quotient.ir.right is denominator.ir
    assert isinstance(scalar_quotient.ir, VectorScalarOp)
    assert scalar_quotient.ir.op == operation
    assert scalar_quotient.ir.vector is numerator.ir
    assert scalar_quotient.ir.scalar is scale.ir


def test_constant_int_filters_remain_constant_vector_filters() -> None:
    circuit = Circuit("constant_filter_unchanged")
    values = circuit.signals("values")

    selected = values.filter_eq(3)

    assert isinstance(selected.ir, VectorFilter)
    assert not isinstance(selected.ir, VectorScalarFilter)
    assert selected.ir.op == "=="
    assert selected.ir.right == 3


def test_total_and_runtime_filter_are_reindexable() -> None:
    circuit = Circuit("vector_total_filter_step")
    values = circuit.signals("values")
    threshold = circuit.input("threshold")

    later_total = values.total().step(2)
    later_filter = values.filter_gt(threshold).step(2)

    assert isinstance(later_total.ir, VectorTotal)
    assert isinstance(later_total.ir.vector, VectorInputSample)
    assert later_total.ir.vector.offset == 2
    assert isinstance(later_filter.ir, VectorScalarFilter)
    assert isinstance(later_filter.ir.vector, VectorInputSample)
    assert later_filter.ir.vector.offset == 2
    assert isinstance(later_filter.ir.scalar, InputSample)
    assert later_filter.ir.scalar.offset == 2


def test_vector_events_delegate_total() -> None:
    circuit = Circuit("vector_event_total")
    event = circuit.signal_event("event", guaranteed_min_separation=1)

    total = event.total()

    assert isinstance(total, Expr)
    assert isinstance(total.ir, VectorTotal)
