"""Closed-loop simulation of deterministic controllers at their physical ports."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass

from factorio_circuit.ir.physical import PhysicalCircuit
from factorio_circuit.simulate.physical import PhysicalSimulator

PortRow = Mapping[str, object]
Device = Callable[[int, PortRow | None], PortRow]


@dataclass(frozen=True, slots=True)
class DeviceTick:
    """Snapshots of one physical tick, in external port names."""

    inputs: PortRow
    outputs: PortRow


def _snapshot(row: PortRow) -> dict[str, object]:
    # Physical values are integers or flat SignalId -> int maps.
    return {name: value.copy() if isinstance(value, dict) else value for name, value in row.items()}


def _steps(circuit: PhysicalCircuit, device: Device, ticks: int) -> Iterator[DeviceTick]:
    if ticks < 0:
        raise ValueError("ticks must be nonnegative")
    inputs = {port.name for port in circuit.inputs}
    outputs = tuple(port.name for port in circuit.outputs)
    if len(inputs) != len(circuit.inputs) or len(set(outputs)) != len(outputs):
        raise ValueError("port names must be unique within each direction")

    simulator = PhysicalSimulator(circuit)
    previous: PortRow | None = None
    for tick in range(ticks):
        row = _snapshot(device(tick, previous))
        unknown = row.keys() - inputs
        if unknown:
            raise ValueError(f"unknown input ports at tick {tick}: {sorted(unknown)}")
        previous = dict(zip(outputs, simulator.step(row), strict=True))
        yield DeviceTick(row, _snapshot(previous))


def simulate_closed_loop(
    circuit: PhysicalCircuit, device: Device, *, ticks: int
) -> list[DeviceTick]:
    """Call device(t, outputs_at_t_minus_one) once before each physical tick.

    Tick zero receives None. Omitted inputs are zero or empty for that tick.
    Pass Event payload and __valid separately. No alignment or flushing is added.
    """
    return list(_steps(circuit, device, ticks))


def replay_trace(circuit: PhysicalCircuit, trace: Sequence[DeviceTick]) -> None:
    """Replay recorded inputs on a fresh controller and check every named output."""
    replay = _steps(circuit, lambda t, _: trace[t].inputs, len(trace))
    for tick, (expected, actual) in enumerate(zip(trace, replay, strict=True)):
        if expected.outputs != actual.outputs:
            raise ValueError(
                f"output mismatch at tick {tick}: expected {expected.outputs}, got {actual.outputs}"
            )
