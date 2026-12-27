"""Drive compiled circuits with stateful device models at their physical ports."""

from dataclasses import replace

import pytest

from factorio_circuit import Circuit, SignalId, compile_circuit
from factorio_circuit.ir.output import OutputMaterializationPolicy
from factorio_circuit.simulate.devices import PortRow, replay_trace, simulate_closed_loop

PART = SignalId("item", "iron-plate")


def test_delayed_completion_is_consumed_once_and_replays() -> None:
    source = Circuit("completion_monitor")
    request = source.input("request")
    done = source.signal_event("done", guaranteed_min_separation=8)
    total = source.accumulator("total")
    total.add(done.step(0))
    source.output("start", request * 2)
    source.output("receipt", done, policy=OutputMaterializationPolicy.VALID)
    source.output("count", total.sample())
    circuit = compile_circuit(source).physical_circuit

    # A one-shot actuator starts when it sees the command, then takes three ticks.
    due = None
    buffer: dict[SignalId, int] = {}

    def actuator(tick: int, previous: PortRow | None) -> PortRow:
        nonlocal due
        if previous is not None and previous["start"] == 2 and due is None:
            due = tick + 3
        buffer.clear()
        if tick == due:
            buffer[PART] = 4
        return {"request": 1, "done": buffer, "done__valid": int(tick == due)}

    trace = simulate_closed_loop(circuit, actuator, ticks=40)
    start = next(i for i, row in enumerate(trace) if row.outputs["start"] == 2)
    assert due == start + 1 + 3
    assert [i for i, row in enumerate(trace) if row.inputs["done__valid"]] == [due]
    assert trace[due].inputs["done"] == {PART: 4}
    assert not buffer
    receipts = [row.outputs["receipt"] for row in trace if row.outputs["receipt__valid"]]
    assert receipts == [{PART: 4}]
    assert trace[-1].outputs["count"] == {PART: 4}
    replay_trace(circuit, trace)


def test_sensor_feedback_and_replay_divergence() -> None:
    source = Circuit("sensor")
    position = source.input("position")
    source.output("error", position - 3)
    circuit = compile_circuit(source).physical_circuit
    phases = {port.name: port.phase for port in circuit.outputs}
    distance = 0

    def motor(tick: int, previous: PortRow | None) -> PortRow:
        nonlocal distance
        assert (previous is None) == (tick == 0)
        if previous is not None and previous["error"] == -3:
            distance += 1
        return {"position": distance}

    trace = simulate_closed_loop(circuit, motor, ticks=12)
    first_move = phases["error"] + 1
    assert trace[first_move - 1].inputs["position"] == 0
    assert trace[first_move].inputs["position"] == 1
    replay_trace(circuit, trace)
    trace[2] = replace(trace[2], outputs={"error": 999})
    with pytest.raises(ValueError, match="output mismatch at tick 2"):
        replay_trace(circuit, trace)


def test_unknown_input_and_tick_bounds() -> None:
    source = Circuit("bounds")
    source.output("result", source.input("value") + 1)
    circuit = compile_circuit(source).physical_circuit
    assert simulate_closed_loop(circuit, lambda *_: {}, ticks=0) == []
    with pytest.raises(ValueError, match="nonnegative"):
        simulate_closed_loop(circuit, lambda *_: {}, ticks=-1)
    with pytest.raises(ValueError, match="tick 0.*typo"):
        simulate_closed_loop(circuit, lambda *_: {"typo": 1}, ticks=1)
