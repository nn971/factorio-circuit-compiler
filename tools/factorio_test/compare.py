"""Trace extraction, physical-simulator comparison, and repeatability checks."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from factorio_circuit.ir.physical import PhysicalCircuit, SignalId
from factorio_circuit.simulate.physical import PhysicalSimulator
from tools.factorio_test.fixture import PortBinding, signal_key
from tools.factorio_test.records import RunTrace, TraceRow


@dataclass(frozen=True, slots=True)
class Mismatch:
    """First difference between expected and actual trace rows."""

    index: int
    tick: int | None
    port: str
    expected: object
    actual: object
    expected_neighbors: tuple[object, ...]
    actual_neighbors: tuple[object, ...]

    def describe(self) -> str:
        tick = "?" if self.tick is None else str(self.tick)
        return (
            f"first mismatch at index {self.index} tick {tick} port {self.port!r}: "
            f"expected {self.expected!r}, actual {self.actual!r}; "
            f"neighbours expected={self.expected_neighbors!r} actual={self.actual_neighbors!r}"
        )


def observation_signals(observation: Mapping[str, object]) -> dict[str, int]:
    """Normalize one serialized port observation into a canonical signal map."""

    raw = observation.get("signals", ())
    if isinstance(raw, Mapping):
        items: Sequence[object] = [
            {"key": key, **(cast(Mapping[str, object], value))} for key, value in raw.items()
        ]
    elif isinstance(raw, Sequence) and not isinstance(raw, str):
        items = cast(Sequence[object], raw)
    else:
        raise ValueError(f"invalid observation signals: {raw!r}")
    result: dict[str, int] = {}
    for item in items:
        entry = cast(Mapping[str, object], item)
        if "key" in entry:
            key = str(entry["key"])
        else:
            key = signal_key(
                str(entry["type"]),
                str(entry["name"]),
                str(entry.get("quality", "normal")),
            )
        count = int(cast(int, entry["count"]))
        if count != 0:
            result[key] = count
    return dict(sorted(result.items()))


def observed_port_map(row: TraceRow, direction: str, port: PortBinding) -> dict[str, int]:
    container = row.inputs if direction == "input" else row.outputs
    observation = cast(Mapping[str, object], container[port.name])
    if observation.get("connected") is not True:
        raise ValueError(
            f"port {port.name!r} ({direction}) has no physical connector at tick {row.tick}"
        )
    return observation_signals(observation)


def scalar_value(signals: Mapping[str, int], port: PortBinding) -> int:
    if port.signal is None:
        raise ValueError(f"port {port.name!r} is not a scalar port")
    return int(signals.get(port.signal.key, 0))


def expected_scalar_map(port: PortBinding, value: int) -> dict[str, int]:
    if port.signal is None:
        raise ValueError(f"port {port.name!r} is not a scalar port")
    return {} if value == 0 else {port.signal.key: value}


def _scalar_from_signal_map(signals: Mapping[str, int], signal: SignalId | None) -> int:
    if signal is None:
        raise ValueError("expected a scalar physical signal")
    return int(signals.get(signal_key(signal.kind, signal.name), 0))


def _vector_from_signal_map(signals: Mapping[str, int]) -> dict[SignalId, int]:
    result: dict[SignalId, int] = {}
    for key, count in signals.items():
        kind, name, quality = key.split(":")
        if quality != "normal":
            raise ValueError(f"unsupported simulated signal quality {quality!r}")
        result[SignalId(kind, name)] = count
    return result


def simulator_input_row(
    row: TraceRow,
    circuit: PhysicalCircuit,
    bindings: Mapping[str, PortBinding],
) -> dict[str, object]:
    """Build one PhysicalSimulator input row from the observed physical ports."""

    injected: dict[str, object] = {}
    for port in circuit.inputs:
        binding = bindings.get(port.name)
        if binding is None:
            injected[port.name] = 0 if port.signal is not None else {}
            continue
        signals = observed_port_map(row, "input", binding)
        if port.signal is not None:
            injected[port.name] = _scalar_from_signal_map(signals, port.signal)
        else:
            injected[port.name] = _vector_from_signal_map(signals)
    return injected


def simulator_output_snapshot(
    values: Sequence[object],
    circuit: PhysicalCircuit,
) -> dict[str, dict[str, int]]:
    expected: dict[str, dict[str, int]] = {}
    for port, value in zip(circuit.outputs, values, strict=True):
        if port.signal is not None:
            numeric = int(cast(int, value))
            expected[port.name] = (
                {} if numeric == 0 else {signal_key(port.signal.kind, port.signal.name): numeric}
            )
        else:
            mapping = cast(Mapping[SignalId, int], value)
            expected[port.name] = dict(
                sorted(
                    (signal_key(signal.kind, signal.name), count)
                    for signal, count in mapping.items()
                    if count != 0
                )
            )
    return expected


def compare_trace_to_simulator(
    trace: RunTrace,
    circuit: PhysicalCircuit,
    bindings: Mapping[str, PortBinding],
) -> Mismatch | None:
    """Compare every defined physical output tick-by-tick with a fresh simulator.

    Row snapshots are keyed directly by physical output port name so a first mismatch reports the
    actual output port rather than a container label.
    """

    simulator = PhysicalSimulator(circuit)
    expected_rows: list[dict[str, object]] = []
    actual_rows: list[dict[str, object]] = []
    for row in trace.rows:
        injected = simulator_input_row(row, circuit, bindings)
        observed = simulator.step(injected)
        expected_outputs = simulator_output_snapshot(observed, circuit)
        actual_outputs: dict[str, object] = {
            port.name: observed_port_map(row, "output", bindings[port.name])
            for port in circuit.outputs
            if port.name in bindings
        }
        expected_rows.append(dict(expected_outputs))
        actual_rows.append(actual_outputs)
    return compare_snapshots(expected_rows, actual_rows, ticks=[row.tick for row in trace.rows])


def write_mismatch_artifact(path: object, mismatch: Mismatch) -> None:
    """Persist the first differing tick/port/neighbours for a failed comparison."""

    from pathlib import Path

    target = Path(path)
    payload = {
        "index": mismatch.index,
        "tick": mismatch.tick,
        "port": mismatch.port,
        "expected": mismatch.expected,
        "actual": mismatch.actual,
        "expected_neighbors": mismatch.expected_neighbors,
        "actual_neighbors": mismatch.actual_neighbors,
        "description": mismatch.describe(),
    }
    target.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def compare_snapshots(
    expected: Sequence[Mapping[str, object]],
    actual: Sequence[Mapping[str, object]],
    *,
    ticks: Sequence[int] | None = None,
) -> Mismatch | None:
    """Return the first row/port difference, including neighbouring rows."""

    length = max(len(expected), len(actual))
    for index in range(length):
        if index >= len(expected):
            return Mismatch(
                index=index,
                tick=None if ticks is None else ticks[index],
                port="<row>",
                expected="<no row>",
                actual=actual[index],
                expected_neighbors=tuple(expected[max(0, index - 1) : index]),
                actual_neighbors=tuple(actual[max(0, index - 1) : index + 1]),
            )
        if index >= len(actual):
            return Mismatch(
                index=index,
                tick=None if ticks is None else ticks[index],
                port="<row>",
                expected=expected[index],
                actual="<no row>",
                expected_neighbors=tuple(expected[max(0, index - 1) : index + 1]),
                actual_neighbors=tuple(actual[max(0, index - 1) : index]),
            )
        expected_row = expected[index]
        actual_row = actual[index]
        for port in sorted(set(expected_row) | set(actual_row)):
            if (
                port not in expected_row
                or port not in actual_row
                or (expected_row[port] != actual_row[port])
            ):
                return Mismatch(
                    index=index,
                    tick=None if ticks is None else ticks[index],
                    port=port,
                    expected=expected_row.get(port, "<missing>"),
                    actual=actual_row.get(port, "<missing>"),
                    expected_neighbors=tuple(
                        expected[max(0, index - 1) : min(len(expected), index + 2)]
                    ),
                    actual_neighbors=tuple(actual[max(0, index - 1) : min(len(actual), index + 2)]),
                )
    return None


def canonical_port_observation(row: TraceRow, direction: str) -> dict[str, object]:
    container = row.inputs if direction == "input" else row.outputs
    result: dict[str, object] = {}
    for name in sorted(container):
        observation = cast(Mapping[str, object], container[name])
        result[name] = {
            "connected": bool(observation.get("connected", False)),
            "signals": observation_signals(observation),
        }
    return result


def normalized_trace(trace: RunTrace) -> list[dict[str, object]]:
    """Return repeatability-normalized rows without run IDs, absolute ticks or wall clock."""

    rows: list[dict[str, object]] = []
    for row in trace.rows:
        rows.append(
            {
                "index": row.index,
                "inputs": canonical_port_observation(row, "input"),
                "outputs": canonical_port_observation(row, "output"),
                "probes": _canonical_value(row.probes),
                "applied": _canonical_value(row.applied),
            }
        )
    return rows


def _canonical_value(value: object) -> object:
    if isinstance(value, Mapping):
        mapping = cast(Mapping[str, object], value)
        return {str(key): _canonical_value(mapping[key]) for key in sorted(mapping, key=str)}
    if isinstance(value, Sequence) and not isinstance(value, str):
        return [_canonical_value(item) for item in cast(Sequence[object], value)]
    return value
