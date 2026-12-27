"""Reusable Level protocols built from ordinary circuit expressions and state."""

from collections.abc import Sequence
from dataclasses import dataclass

from factorio_circuit.frontend import Circuit, CircuitBuildError, SignalsExpr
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


@dataclass(frozen=True, slots=True)
class PacketCapture:
    """Stored fields and the four-phase acknowledgement for this recipient."""

    fields: tuple[SignalsExpr, ...]
    acknowledged: Expr


def capture_packet(
    circuit: Circuit,
    selected: Expr,
    fields: Sequence[tuple[SignalsExpr, Expr]],
) -> PacketCapture:
    """Capture one packet when selected and all (data, valid) pairs are ready.

    Each valid Level must follow its stable data. Hold all fields and selection
    through acknowledgement, then clear all controls until acknowledgement falls.
    Stored data persists through release. Validity is independent of vector contents.
    """
    if not fields:
        raise ValueError("capture_packet requires at least one field")
    if selected.circuit is not circuit or any(
        data.circuit is not circuit or valid.circuit is not circuit for data, valid in fields
    ):
        raise CircuitBuildError("packet inputs must belong to the supplied circuit")

    complete = selected != 0
    idle = selected == 0
    for _, valid in fields:
        complete = complete & (valid != 0)
        idle = idle & (valid == 0)

    receipt = circuit.freeze()
    acknowledged = receipt.sample().signal(_GRANT)
    take = complete & (acknowledged == 0)
    stored = []
    for data, _ in fields:
        slot = circuit.freeze()
        stored.append(slot.sample())
        slot.set(data, when=take)

    receipt.set(circuit.constant_signals({_GRANT: 1}) * take, when=take | idle)
    return PacketCapture(tuple(stored), acknowledged)
