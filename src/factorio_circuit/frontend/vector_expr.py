"""Runtime-open whole-vector expressions."""

from __future__ import annotations

from typing import cast

from factorio_circuit.events import EventCrossingError
from factorio_circuit.ir.physical import SignalId
from factorio_circuit.ir.semantic import (
    Compare,
    Constant,
    PayloadShape,
    ScalarValue,
    VectorBinaryOp,
    VectorFilter,
    VectorScalarFilter,
    VectorScalarOp,
    VectorSelect,
    VectorSignal,
    VectorTotal,
    VectorValue,
)

from .reindex import FlowStepError, reindex_vector
from .symbolic import CircuitBuildError, Expr, SampleOnReference, VectorEvent
from .symbolic import SignalsExpr as _SignalsExpr

_VectorNode = VectorBinaryOp | VectorScalarOp | VectorScalarFilter | VectorFilter | VectorSelect


class SignalsExpr(_SignalsExpr):
    """A whole Factorio signal vector with lane-wise runtime-open operations."""

    def step(self, n: int = 1) -> SignalsExpr:
        """Refer to this Level flow ``n`` logical clock occurrences later.

        The operation is pure logical reindexing.  It does not advance the circuit-wide
        compatibility cursor and does not introduce state or physical delay.
        """

        try:
            value = reindex_vector(self._value, n)
        except FlowStepError as exc:
            raise CircuitBuildError(str(exc)) from exc
        if value is self._value:
            return self
        return SignalsExpr(self._circuit, value)

    def _wrap_vector(self, value: _VectorNode) -> SignalsExpr:
        annotated = self._circuit._annotate_event_flow(value)
        return SignalsExpr(self._circuit, cast(VectorValue, annotated))

    def _coerce_vector(self, other: object) -> VectorValue:
        if isinstance(other, SampleOnReference):
            if other.payload_shape is not PayloadShape.VECTOR:
                raise EventCrossingError("scalar SampleOn references cannot be used as vectors")
            other = other._as_value()
        elif isinstance(other, VectorEvent):
            other = other._as_signals()
        if not isinstance(other, _SignalsExpr):
            raise CircuitBuildError(
                f"expected whole-vector SignalsExpr, got {type(other).__name__}"
            )
        self._circuit._require_owned(other)
        return other.ir

    def __add__(self, other: object) -> SignalsExpr:
        return self._wrap_vector(VectorBinaryOp("+", self._value, self._coerce_vector(other)))

    def __sub__(self, other: object) -> SignalsExpr:
        if isinstance(other, (Expr, int, bool)):
            scalar = self._circuit._coerce_scalar(other)
            return self._wrap_vector(VectorScalarOp("-", self._value, scalar.ir))
        return self._wrap_vector(VectorBinaryOp("-", self._value, self._coerce_vector(other)))

    def __mul__(self, other: object) -> SignalsExpr:
        return self._binary_vector_or_scalar("*", other)

    def __truediv__(self, other: object) -> SignalsExpr:
        return self._binary_vector_or_scalar("/", other)

    def __floordiv__(self, other: object) -> SignalsExpr:
        return self._binary_vector_or_scalar("//", other)

    def _binary_vector_or_scalar(self, op: str, other: object) -> SignalsExpr:
        if isinstance(other, SampleOnReference):
            if other.payload_shape is PayloadShape.VECTOR:
                return self._wrap_vector(
                    VectorBinaryOp(op, self._value, self._coerce_vector(other))
                )
        elif isinstance(other, (VectorEvent, _SignalsExpr)):
            return self._wrap_vector(VectorBinaryOp(op, self._value, self._coerce_vector(other)))
        scalar = self._circuit._coerce_scalar(cast(Expr | int | bool, other))
        return self._wrap_vector(VectorScalarOp(op, self._value, scalar.ir))

    def __rmul__(self, other: object) -> SignalsExpr:
        return self * other

    def __neg__(self) -> SignalsExpr:
        return self * -1

    def _filter(self, op: str, right: int | Expr) -> SignalsExpr:
        if isinstance(right, int):
            return self._wrap_vector(VectorFilter(op, self._value, right))
        scalar = self._circuit._coerce_scalar(right)
        return self._wrap_vector(VectorScalarFilter(op, self._value, scalar.ir))

    def filter_eq(self, right: int | Expr) -> SignalsExpr:
        """Preserve lanes whose count equals ``right``, including their original count."""
        return self._filter("==", right)

    def filter_ne(self, right: int | Expr) -> SignalsExpr:
        """Preserve lanes whose count differs from ``right``."""
        return self._filter("!=", right)

    def filter_lt(self, right: int | Expr) -> SignalsExpr:
        """Preserve lanes whose count is less than ``right``."""
        return self._filter("<", right)

    def filter_le(self, right: int | Expr) -> SignalsExpr:
        """Preserve lanes whose count is at most ``right``."""
        return self._filter("<=", right)

    def filter_gt(self, right: int | Expr) -> SignalsExpr:
        """Preserve lanes whose count is greater than ``right``."""
        return self._filter(">", right)

    def filter_ge(self, right: int | Expr) -> SignalsExpr:
        """Preserve lanes whose count is at least ``right``."""
        return self._filter(">=", right)

    def positive(self) -> SignalsExpr:
        """Preserve every lane whose count is positive, including its original count."""
        return self.filter_gt(0)

    def select(self, index: int = 0, *, descending: bool = True) -> SignalsExpr:
        """Select one nonzero lane by Factorio selector ordering.

        ``index`` is zero-based. Descending order selects greatest counts first; ascending order
        selects smallest nonzero counts first.
        """

        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise CircuitBuildError("selector index must be a non-negative integer")
        if not isinstance(descending, bool):
            raise CircuitBuildError("selector descending flag must be a bool")
        return self._wrap_vector(
            VectorSelect(
                "select",
                self._value,
                0,
                select_max=descending,
                index=index,
            )
        )

    def max(self) -> SignalsExpr:
        """Select the nonzero lane with the greatest count, preserving that count."""
        return self.select()

    def min(self) -> SignalsExpr:
        """Select the nonzero lane with the smallest count, preserving that count."""
        return self.select(descending=False)

    def any(self) -> Expr:
        """Return 1 exactly when at least one vector lane is nonzero."""
        anything = VectorSignal(self._value, SignalId("virtual", "signal-anything"))
        return self._circuit._derived(Compare("!=", anything, Constant(0)))

    def total(self) -> Expr:
        """Return the sum of every numeric lane as one scalar expression."""

        value = self._circuit._annotate_event_flow(VectorTotal(self._value))
        from .vector_circuit import Expr as RuntimeExpr

        return RuntimeExpr(self._circuit, cast(ScalarValue, value))

    def gate(self, condition: Expr | int | bool) -> SignalsExpr:
        """Pass the vector when ``condition`` is nonzero, otherwise produce the empty vector."""
        scalar = self._circuit._coerce_scalar(condition)
        active = scalar
        if not isinstance(scalar.ir, Compare):
            active = self._circuit._derived(Compare("!=", scalar.ir, Constant(0)))
        return self * active
