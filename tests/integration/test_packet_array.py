"""Addressed broadcast and return wiring in a single compiled circuit."""

import pytest

from benchmarks.packet_array import QUICK_PLACEMENT, packet_array
from factorio_circuit import SignalId, compile_circuit
from factorio_circuit.blueprint.connectivity_verify import (
    BlueprintPortDirection,
    BlueprintPublicPortExpectation,
    verify_blueprint_connectivity,
)
from factorio_circuit.blueprint.verify import compiler_prototype_specs
from factorio_circuit.simulate.physical import PhysicalSimulator

A = SignalId("item", "iron-plate")
B = SignalId("virtual", "signal-G")


@pytest.mark.parametrize(
    "count",
    [
        1,
        2,
        pytest.param(4, marks=pytest.mark.benchmark),
        pytest.param(8, marks=pytest.mark.benchmark),
    ],
)
def test_connected_recipients(count):
    result = compile_circuit(packet_array(count), placement=QUICK_PLACEMENT if count >= 4 else None)
    physical = result.physical_circuit
    ports = [
        BlueprintPublicPortExpectation(port.name, direction)
        for direction, group in (
            (BlueprintPortDirection.INPUT, physical.inputs),
            (BlueprintPortDirection.OUTPUT, physical.outputs),
        )
        for port in group
    ]
    report = verify_blueprint_connectivity(
        result.blueprint_string,
        prototype_specs=compiler_prototype_specs(),
        expected_public_ports=ports,
    )
    assert all(port.connector_ids for port in report.public_ports)
    simulator = PhysicalSimulator(physical)
    names = [p.name for p in physical.outputs]
    period = result.state_timing.uniform_period
    saved = [({}, {}) for _ in range(count)]
    # Fill every slot while earlier consumers stay busy. Then all are busy
    # until slot zero finishes. Reuse it for an empty and two identical writes.
    repeated = ({B: 4}, {A: -1})
    packets = [({A: i + 1}, {B: -2}) for i in range(count)] + [({}, {}), repeated, repeated]
    for transaction, packet in enumerate(packets):
        winner = transaction if transaction < count else 0
        ready_at = 0 if transaction < count else 37
        captured = None
        cleared = None
        # Alternate the long field path. Once captured, drop request and
        # the two flags at different times while data returns to idle.
        x, y = (0, 17) if transaction % 2 else (19, 2)
        for age in range(250):
            elapsed = -1 if captured is None else age - captured
            row = {
                "request": int(elapsed < 19),
                "field_0": packet[0] if age >= x and elapsed < 19 else {B: 999},
                "field_1": packet[1] if age >= y and elapsed < 19 else {A: 999},
                "valid_0": int(age >= x + 2 and elapsed < 19),
                "valid_1": int(age >= y + 3 and elapsed < 32),
            }
            for i in range(count):
                available = i >= transaction if transaction < count else i == 0 and age >= ready_at
                row[f"ready_{i}"] = int(available and (i != winner or captured is None))
            out = dict(zip(names, simulator.step(row), strict=True))
            assert out["owner"] in (0, winner + 1)
            assert out["ack"] in (0, 1)
            for i in range(count):
                fields = (out[f"stored_{i}_0"], out[f"stored_{i}_1"])
                if i != winner:
                    assert not out[f"ack_{i}"]
                    assert fields == saved[i]
                elif out[f"ack_{i}"] or captured is not None:
                    assert fields == packet
            if out["ack"] and captured is None:
                assert age > max(x, y, ready_at)
                assert out["owner"] == winner + 1
                assert out[f"ack_{winner}"]
                captured = age
                saved[winner] = packet
            if captured is not None and not out["ack"]:
                assert elapsed >= 32
                if not out["owner"] and cleared is None:
                    cleared = age
            if cleared is not None:
                assert not out["owner"] and not out["ack"]
                # All peers see an entire low reaction on this shared bus.
                if age >= cleared + period:
                    break
        else:
            pytest.fail(f"transaction {transaction} failed to capture or rearm")
