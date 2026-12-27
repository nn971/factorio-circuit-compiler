"""Feedback tests using a one-tick controller and an external device."""

from factorio_circuit.ir.physical import (
    ArithmeticCombinator,
    Connector,
    ConstantCombinator,
    InputPort,
    Operand,
    OutputPort,
    PhysicalCircuit,
    SignalId,
    WireConnection,
    WireEndpoint,
)
from factorio_circuit.simulate.physical import PhysicalSimulator, simulate_stream

VALUE = SignalId("virtual", "signal-A")


def _controller() -> PhysicalCircuit:
    # Output the difference between a target of 3 and the observed device position.
    return PhysicalCircuit(
        name="position_controller",
        entities=[
            ConstantCombinator(1, annotation_only=True),
            ArithmeticCombinator(2, "-", Operand(constant=3), Operand(signal=VALUE), False, VALUE),
            ConstantCombinator(3, annotation_only=True),
        ],
        connections=[
            WireConnection(WireEndpoint(1, Connector.SINGLE), WireEndpoint(2, Connector.INPUT)),
            WireConnection(WireEndpoint(2, Connector.OUTPUT), WireEndpoint(3, Connector.SINGLE)),
        ],
        inputs=[InputPort("position", 1, VALUE)],
        outputs=[OutputPort("error", 3, VALUE, 1)],
    )


def test_delayed_feedback_causes_one_unit_of_overshoot() -> None:
    circuit = _controller()
    simulator = PhysicalSimulator(circuit)
    position = 0
    rows: list[dict[str, object]] = []
    trace = []
    for _ in range(6):
        rows.append({"position": position})
        (error,) = simulator.step(rows[-1])
        assert isinstance(error, int)
        trace.append((position, error))
        if error > 0:
            position += 1

    assert trace == [(0, 0), (0, 3), (1, 3), (2, 2), (3, 1), (4, 0)]
    assert simulate_stream(circuit, rows, flush_ticks=0) == [(e,) for _, e in trace]
    assert simulate_stream(circuit, rows)[-1] == (-1,)


def test_interleaved_runs_have_independent_pending_outputs() -> None:
    circuit = _controller()
    left = PhysicalSimulator(circuit)
    right = PhysicalSimulator(circuit)
    assert left.step({"position": 1}) == (0,)
    assert right.step({"position": 6}) == (0,)
    assert left.step({}) == (2,)
    assert right.step({}) == (-3,)
    assert left.step({}) == (3,)


def test_vector_pulse_is_latched_even_if_device_reuses_its_buffer() -> None:
    circuit = _controller()
    circuit.entities[1] = ArithmeticCombinator(
        2, "+", Operand(each=True), Operand(constant=0), True
    )
    circuit.inputs = [InputPort("pulse", 1, None)]
    circuit.outputs = [OutputPort("echo", 3, None, 1)]
    simulator = PhysicalSimulator(circuit)
    buffer = {VALUE: 7}
    assert simulator.step({"pulse": buffer}) == ({},)
    buffer.clear()
    assert simulator.step({"pulse": buffer}) == ({VALUE: 7},)
    assert simulator.step({}) == ({},)
