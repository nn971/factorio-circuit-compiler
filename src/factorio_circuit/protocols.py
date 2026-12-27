"""Reusable Level protocols built from ordinary circuit expressions and state."""

from collections.abc import Sequence

from factorio_circuit.frontend import Circuit, CircuitBuildError
from factorio_circuit.frontend.symbolic import Expr
from factorio_circuit.ir.physical import SignalId

_GRANT = SignalId("virtual", "signal-G")


def first_ready(ready: Sequence[Expr]) -> Expr:
    """Return the first nonzero input's one-based index, or zero if all are busy."""
    if not ready:
        raise ValueError("first_ready requires at least one input")
    choice = ready[-1].select(len(ready), 0)
    for index in reversed(range(len(ready) - 1)):
        choice = ready[index].select(index + 1, choice)
    return choice


def hold_grant(
    circuit: Circuit, request: Expr, candidate: Expr, *, name: str | None = None
) -> Expr:
    """Latch one nonzero candidate per four-phase Level request.

    Hold request until a nonzero grant is observed. Then hold request low until
    the grant returns to zero. The grant identifies the recipient for the whole
    transaction, even when candidate changes. A zero candidate leaves it pending.
    """
    if request.circuit is not circuit or candidate.circuit is not circuit:
        raise CircuitBuildError("request and candidate must belong to the supplied circuit")
    state = circuit.freeze(name)
    owner = state.sample().signal(_GRANT)
    packet = circuit.constant_signals({_GRANT: 1}) * request.select(candidate, 0)
    state.set(packet, when=(owner == 0) | (request == 0))
    return owner
